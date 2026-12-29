"""Central "should we submit ready pages right now" logic -- the batches
router, the CLI's `submit` command, and the worker's auto-submit tick
all call these functions, so the gate (transcription_enabled), the
human_reviewed requirement, the size threshold (batch_min_pages), and
the time-based override live in exactly one place instead of being
duplicated three ways.

Two engines, two submit functions: `submit_ready_pages` (Batch API,
async -- submits a job and returns immediately, actual results land
later via poll_batches) and `submit_ready_pages_via_cli` (claude -p,
synchronous -- transcribes each page in the same call, one at a time).
They share the same gate/threshold logic (`_gather_submittable_pages`)
but can't share the submit loop itself: fundamentally different
execution models. Which one actually runs for a given project is the
admin's own `journal_default_engine` setting -- see callers (the
batches router and the worker's run_batch_auto_submit) for where that
gets read. A caller that wants to force one engine regardless of the
setting (the CLI command's own `--engine` flag) calls the matching
function directly instead.
"""
from __future__ import annotations

import json
import logging
import os
import time
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta

from sqlalchemy import case, or_, update
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models import Batch, CliCallLog, Notebook, Page, Project, Run, Scan
from app.services.cli_usage import check_cli_usage_caps, record_cli_call
from app.services.notebook_pages import notebook_membership_clause, project_membership_clause
from app.services.originals_check import mark_missing
from app.services.page_image import OriginalMissingError
from app.services.transcribe import (
    BatchEngine,
    CliCallError,
    CliEngine,
    CliUnreachableError,
    PageInput,
    UploadUnconfirmed,
    UsageLimitError,
    require_transcription_enabled,
    split_into_batches,
)
from app.services.batch_uploads import confirm_upload, forget_upload, note_unconfirmed, record_upload

# A page that fails this many times in a row is parked at
# status="errored" instead of being silently resubmitted forever --
# see record_transcription_failure.
MAX_TRANSCRIPTION_ATTEMPTS = 3


def record_transcription_failure(page: Page, reason: str) -> None:
    """Shared by every failure path (a bad per-request batch result, an
    unparseable response, a whole batch that never resolved, a CLI
    engine error) -- increments the page's own attempt counter and
    either sends it back to "ready" for the next submission to pick up,
    or, past MAX_TRANSCRIPTION_ATTEMPTS, parks it at "errored" so it
    stops being silently resubmitted forever and surfaces in the admin
    setup-status banner (see setup_check.py) instead.
    """
    page.transcription_attempts += 1
    page.last_transcription_error = reason
    if page.transcription_attempts >= MAX_TRANSCRIPTION_ATTEMPTS:
        page.status = "errored"
    else:
        page.status = "ready"

log = logging.getLogger("journal.batch_submit")

# A ready page waiting this long gets submitted regardless of
# batch_min_pages -- a small/slow project shouldn't hold its pages
# forever just because it never reaches the efficient-batch-size
# threshold on its own.
MAX_HOLD_HOURS = 24

# claude -p rides on the admin's own Pro/Max plan usage, a much smaller
# budget than real API rate limits -- auto-submitting everything eligible
# in one worker tick (the Batch API's "fire the whole thing off async"
# model doesn't apply here; this is synchronous, one real `claude -p`
# call per page) would blow through a usage window in minutes. A small,
# steady drip every tick instead, same reasoning as VISION_OCR_BATCH_SIZE
# in worker.py -- deliberately conservative; the CLI command itself
# doesn't use this limit at all (a human explicitly running `submit
# --engine cli` already means "process everything, I'll watch for the
# usage-limit stop").
CLI_AUTO_SUBMIT_MAX_PAGES_PER_TICK = 3

# The Batch API is the one that spends real API credit the instant it's
# submitted (claude -p rides on a Pro/Max plan's flat-rate usage instead,
# and is already throttled by CLI_AUTO_SUBMIT_MAX_PAGES_PER_TICK) -- so
# this is the engine the "accidental checkbox click" guard is for.
# run_batch_auto_submit waits this long after transcription_enabled's
# False->True edge (see Settings.batch_auto_submit_armed_at, set by the
# settings PUT route) before actually submitting anything, giving an
# admin a window to catch and undo an accidental enable before it costs
# anything. Doesn't apply to a human explicitly clicking "Submit batch"
# or running `submit` -- that's already a deliberate, one-off action.
BATCH_AUTO_SUBMIT_ARM_DELAY_SECONDS = 60

# Also Batch-only, also only the worker's automatic tick (never a human
# explicitly clicking "Submit batch" or running `submit`, same carve-out
# as BATCH_AUTO_SUBMIT_ARM_DELAY_SECONDS above). While an admin is
# actively working through Split Review (Project.last_split_activity_at,
# bumped by app/routers/scans.py's approve-split/approve-single/
# approve-row/fix-split/fix-rotation), hold off even once above
# batch_min_pages -- otherwise an active review session gets sliced into
# several separately-submitted batches instead of one, each paying its
# own cache-write cost, right as more pages are about to become eligible
# anyway.
BATCH_AUTO_SUBMIT_SPLIT_ACTIVITY_COOLDOWN_SECONDS = 300


# One submission at a time per project (audit #26: two overlapping ones --
# a double-click, two tabs, a click during the worker's own tick -- each
# sent the same ready pages, so every page was paid for twice). The mark
# on the project is an expiry, pushed forward before each step by a bit
# more than that step can take, so nothing can hold it forever: a crash
# or a hang stops the pushing, and once it runs out the next submission
# takes over (and the admin banner says one was interrupted). Every step
# has a timeout shorter than its lease: claude -p 130 s; a Batch API upload
# 10 minutes, never retried (see BatchEngine.submit).
CLI_STEP_LEASE = timedelta(minutes=5)
BATCH_STEP_LEASE = timedelta(minutes=15)


class SubmitBusy(RuntimeError):
    """Another submission for this project holds its mark right now."""


def _busy_text(until: datetime | None) -> str:
    return (
        "A submission for this project is already running"
        + (f" (it frees up by {until:%H:%M} UTC at the latest if it has stopped)" if until else "")
        + " -- try again once it's done."
    )


class _SubmitLease:
    def __init__(self, db: Session, project_id: str):
        self.db = db
        self.project_id = project_id
        self.token = uuid.uuid4().hex  # this submission's ticket

    def acquire(self, step: timedelta) -> None:
        now = datetime.utcnow()
        result = self.db.execute(
            update(Project)
            .where(Project.id == self.project_id, or_(Project.submit_lease_until.is_(None), Project.submit_lease_until < now))
            .values(
                submit_lease_token=self.token,
                submit_lease_until=now + step,
                # Run out without being cleared: the one before stopped partway.
                submit_interrupted_at=case((Project.submit_lease_until.is_not(None), now), else_=Project.submit_interrupted_at),
            )
            .execution_options(synchronize_session=False)
        )
        if result.rowcount != 1:
            self.db.rollback()
            until = self.db.query(Project.submit_lease_until).filter(Project.id == self.project_id).scalar()
            raise SubmitBusy(_busy_text(until))
        self.db.commit()

    def renew(self, step: timedelta) -> bool:
        """Pushes the mark forward before the next step. False: it was
        taken over (this submission stalled past its lease), so stop rather
        than send pages the other one is sending."""
        result = self.db.execute(
            update(Project)
            .where(Project.id == self.project_id, Project.submit_lease_token == self.token)
            .values(submit_lease_until=datetime.utcnow() + step)
            .execution_options(synchronize_session=False)
        )
        if result.rowcount != 1:
            self.db.rollback()
            log.error("submission for project %s lost its lease (taken over after stalling) -- stopping", self.project_id)
            return False
        self.db.commit()
        return True

    def release(self) -> None:
        try:
            self.db.rollback()  # anything a failed step left half-done
            self.db.execute(
                update(Project)
                .where(Project.id == self.project_id, Project.submit_lease_token == self.token)
                .values(submit_lease_token=None, submit_lease_until=None)
                .execution_options(synchronize_session=False)
            )
            self.db.commit()
        except Exception:
            log.exception("couldn't clear the submit mark for project %s -- it runs out by itself", self.project_id)


@contextmanager
def submit_lease(db: Session, project: Project, step: timedelta):
    """Holds the project's submit mark for the `with` block (see above).
    Raises SubmitBusy if another submission holds it."""
    lease = _SubmitLease(db, project.id)
    lease.acquire(step)
    try:
        yield lease
    finally:
        lease.release()


def cancel_in_flight_batches(db: Session, user_id: str) -> list[str]:
    """Called when an admin unchecks "transcription enabled" -- without
    this, a Batch API job already submitted keeps running (and being
    billed for whatever it still processes) with no way to tell from the
    toggle alone that anything is still in flight. Scoped to this admin's
    own projects (Project.credential_owner_id) and to batches this app
    hasn't already collected locally.

    Only *asks* Anthropic to stop each one -- doesn't touch Batch.status
    itself. Whatever had already completed by the moment of cancellation
    is still billed and still gets collected normally by the worker's
    existing poll/collect loop once the batch's processing_status
    reaches "ended" (see collect_batch_results); skipping that step here
    would leave those pages' Runs stuck unresolved. A batch that's
    already ended/expired on Anthropic's side just 400s on cancel, which
    this treats the same as success -- nothing left to stop.
    """
    project_ids = [p.id for p in db.query(Project).filter_by(credential_owner_id=user_id).all()]
    if not project_ids:
        return []
    batches = db.query(Batch).filter(Batch.project_id.in_(project_ids), Batch.status == "submitted").all()
    if not batches:
        return []

    engine = BatchEngine(user_id)
    canceled = []
    for batch in batches:
        if not batch.api_batch_id:
            continue
        try:
            engine.cancel(batch.api_batch_id)
            canceled.append(batch.id)
        except Exception:
            log.exception("failed to cancel in-flight batch %s", batch.id)
    return canceled


def _gather_submittable_pages(
    db: Session,
    project: Project,
    settings,
    notebook_id: str | None = None,
    scan_ids: list[str] | None = None,
    force: bool = False,
    enforce_min_pages: bool = True,
) -> tuple[list[Page], dict | None, list[str]]:
    """The shared gate: every `ready` page whose scan a human has
    actually reviewed (never skipped, `force` included -- see the
    module docstring on why that's a separate question from whether the
    API gets used at all), then the batch_min_pages/24h-hold threshold.
    Returns `(pages, held, missing_scan_ids)`: `held` is `None` when
    submission should proceed, otherwise a dict a caller hands back
    as-is (merged with whatever else it adds) -- "no pages at all" and
    "held below threshold" both look the same shape to every caller.
    `missing_scan_ids` (only meaningful when `scan_ids` was passed) is
    computed regardless of whether the gate held, same as it always was
    when this lived inline in the CLI command.

    `enforce_min_pages=False` (submit_ready_pages_via_cli's own default
    -- see that function) skips the threshold/24h-hold logic entirely,
    always proceeding with whatever's ready. batch_min_pages exists to
    avoid an inefficiently small *Batch API* job -- there's no such
    concept for claude -p, which already submits one page at a time
    synchronously regardless of how many are ready. Confirmed live
    (2026-11-27): a fresh admin with 16 ready+reviewed pages and the
    default batch_min_pages=20 saw the CLI engine never fire at all,
    even with a valid credential and transcription_enabled on, because
    this same hold was wrongly gating it too.
    """
    query = (
        db.query(Page)
        .join(Scan, Page.scan_id == Scan.id)
        .join(Notebook, Page.notebook_id == Notebook.id)
        .filter(
            project_membership_clause(db, project.id),
            Page.status == "ready",
            Page.deferred.is_(False),
            Scan.human_reviewed.is_(True),
            # A missing or changed original (app/services/originals_check.py)
            # holds its pages back until it's restored.
            Scan.original_problem.is_(None),
        )
    )
    if notebook_id:
        query = query.filter(notebook_membership_clause(db, notebook_id))
    if scan_ids:
        query = query.filter(Scan.id.in_(scan_ids))
    # A page that has already failed goes to the back of the line, so it
    # can't hold up every page behind it while it uses up its attempts
    # (audit #9). Transcription order means nothing else: every result
    # attaches back to its page by id.
    pages = query.order_by(Page.transcription_attempts.asc(), Page.created_at.asc()).all()
    missing_scan_ids = sorted(set(scan_ids) - {p.scan_id for p in pages}) if scan_ids else []
    if not pages:
        return [], {"pages": 0}, missing_scan_ids

    oldest_age = datetime.utcnow() - min(p.created_at for p in pages)
    aged_past_hold = oldest_age >= timedelta(hours=MAX_HOLD_HOURS)
    below_threshold = enforce_min_pages and len(pages) < settings.batch_min_pages

    if below_threshold and not force and not aged_past_hold:
        return [], {"pages": len(pages), "held": True, "min_pages": settings.batch_min_pages}, missing_scan_ids

    return pages, None, missing_scan_ids


def _without_missing_originals(db: Session, pages: list[Page]) -> list[Page]:
    """Drops (and marks) any page whose original has gone since the
    originals check last looked -- so a missing file can't fail a
    submission halfway through."""
    kept = []
    for page in pages:
        if os.path.isfile(page.scan.source_ref):
            kept.append(page)
        else:
            log.error("page %s held back: its original %s is missing", page.id, page.scan.source_ref)
            mark_missing(page.scan)
    if len(kept) != len(pages):
        db.commit()
    return kept


def submit_ready_pages(
    db: Session,
    project: Project,
    notebook_id: str | None = None,
    model: str | None = None,
    force: bool = False,
) -> dict:
    """Raises TranscriptionDisabledError (see require_transcription_enabled)
    if the admin hasn't opted in yet -- callers translate that into
    whatever's appropriate for their surface (HTTP 403, a CLI error
    message, or the worker tick just logging and moving on).

    Submits every eligible page at once via the Batch API (see
    `_gather_submittable_pages` for the gate/threshold) -- an async job,
    not a synchronous transcription, so there's no per-call page limit
    the way `submit_ready_pages_via_cli` needs.
    """
    settings = get_settings(project.credential_owner_id)
    require_transcription_enabled(project.credential_owner_id)
    model = model or settings.journal_default_model

    # A look first, reading only, so an idle tick writes nothing.
    _pages, held, _ = _gather_submittable_pages(db, project, settings, notebook_id=notebook_id, force=force)
    if held is not None:
        return {"batches": [], **held}
    with submit_lease(db, project, BATCH_STEP_LEASE) as lease:
        # Again under the mark: another submission may have sent some meanwhile.
        pages, held, _ = _gather_submittable_pages(db, project, settings, notebook_id=notebook_id, force=force)
        if held is not None:
            return {"batches": [], **held}
        return _submit_batches(db, project, settings, pages, model, force, lease)


def _submit_batches(db: Session, project: Project, settings, pages: list[Page], model: str, force: bool, lease: _SubmitLease) -> dict:
    oldest_age = datetime.utcnow() - min(p.created_at for p in pages)
    aged_past_hold = oldest_age >= timedelta(hours=MAX_HOLD_HOURS)
    below_threshold = len(pages) < settings.batch_min_pages

    pages = _without_missing_originals(db, pages)
    if not pages:
        return {"batches": [], "pages": 0}

    # Lazy: each picture is rendered as split_into_batches reaches it, so
    # only one batch's pictures are in memory at a time.
    page_inputs = (PageInput.for_page(p, project.languages) for p in pages)

    engine = BatchEngine(project.credential_owner_id)
    created = []
    for chunk in split_into_batches(page_inputs, model):
        if not lease.renew(BATCH_STEP_LEASE):
            break  # taken over after stalling: the other submission carries on
        # Written down, with its pages held, before it's sent: whatever
        # happens to the upload -- no answer, a crash -- nothing sends
        # these pages again until it's known whether they arrived
        # (app/services/batch_uploads.py).
        batch = record_upload(db, project, chunk, model)
        try:
            api_batch_id = engine.submit(chunk, model)
        except UploadUnconfirmed as exc:
            note_unconfirmed(db, batch, f"No answer to the upload: {exc}")
            raise UploadUnconfirmed(
                f"Anthropic didn't answer the upload of {len(chunk)} page(s) ({exc}). They're held, not sent again, "
                "while the app checks whether they arrived -- about 30 minutes."
            ) from exc
        except Exception:
            # Anthropic said no, or it was never sent: nothing to pay for.
            forget_upload(db, batch, "Not sent: the upload failed before Anthropic accepted it.")
            raise
        confirm_upload(db, batch, api_batch_id)
        created.append(batch.id)

    return {
        "batches": created,
        "pages": len(pages),
        "auto_aged": aged_past_hold and below_threshold and not force,
    }


def preview_cli_submission(db: Session, project: Project, notebook_id: str | None = None, force: bool = False) -> dict:
    """What "Submit batch" with the cli engine is about to send, checked
    as submit_ready_pages_via_cli checks it (transcription on, the pages
    gathered the same way, the submit lease free) but sending nothing, so
    the button can answer at once and leave the sending to
    `send_via_cli_in_background` (audit #39). Raises
    TranscriptionDisabledError or SubmitBusy like the real thing."""
    settings = get_settings(project.credential_owner_id)
    require_transcription_enabled(project.credential_owner_id)
    pages, held, missing_scan_ids = _gather_submittable_pages(db, project, settings, notebook_id=notebook_id, force=force, enforce_min_pages=False)
    if held is not None:
        return {"done": 0, "skipped": 0, "missing_scan_ids": missing_scan_ids, **held}
    until = db.query(Project.submit_lease_until).filter(Project.id == project.id).scalar()
    if until is not None and until > datetime.utcnow():
        raise SubmitBusy(_busy_text(until))
    return {"sending": len(pages), "engine": "cli", "missing_scan_ids": missing_scan_ids}


def send_via_cli_in_background(bind, project_id: str, notebook_id: str | None, model: str | None, force: bool) -> None:
    """The sending behind a "Submit batch" click with the cli engine, after
    the click has had its answer (FastAPI BackgroundTasks), in a session
    of its own (`bind` is the request session's, so tests use their own
    database). One page at a time under the submit lease, as the worker's
    tick sends them, and stopping the same ways (usage limit, failures in
    a row). It used to run inside the request, past nginx's 60 s, so the
    button showed an error while the sending carried on (audit #39). A
    restart of the api stops it partway; the rest stay ready, for the
    worker or another click."""
    with Session(bind, autoflush=False) as db:
        project = db.get(Project, project_id)
        if project is None:
            return
        try:
            result = submit_ready_pages_via_cli(db, project, notebook_id=notebook_id, model=model, force=force)
            log.info("Submit batch for project %s via claude -p: %s", project_id, {k: result.get(k) for k in ("done", "skipped", "usage_limit_hit", "cap_hit")})
        except SubmitBusy:
            log.info("Submit batch for project %s: another submission started first, which sends them instead", project_id)
        except Exception:
            log.exception("Submit batch for project %s via claude -p stopped", project_id)


def submit_ready_pages_via_cli(
    db: Session,
    project: Project,
    notebook_id: str | None = None,
    model: str | None = None,
    force: bool = False,
    scan_ids: list[str] | None = None,
    max_pages: int | None = None,
    check_enabled: bool = True,
) -> dict:
    """claude -p twin of submit_ready_pages -- same human_reviewed gate,
    but *not* the same batch_min_pages/24h-hold threshold (see
    _gather_submittable_pages's enforce_min_pages param) -- that exists
    only to avoid an inefficiently small Batch API job, which doesn't
    apply here. Processes pages synchronously, one real `claude -p`
    call at a time, instead of submitting an async Batch API job.
    `max_pages` bounds how many pages
    one call actually processes: the worker's auto-submit tick passes
    `CLI_AUTO_SUBMIT_MAX_PAGES_PER_TICK` so a large backlog can't blow
    through a Pro-plan usage window in one tick, or block the worker's
    periodic loop for however long the whole backlog would take; the CLI
    command passes None (process everything until done, or a
    usage-limit error -- a human explicitly running `submit --engine
    cli` already means "go until you can't").

    How it stops (audit #9), so that no failure can use calls over and
    over:
    - a usage limit: stops, and the worker waits it out;
    - claude_cli unreachable (`unreachable`): nothing was sent, so the
      page isn't charged an attempt; stops, and the next tick tries again;
    - any other failure means a call went out, or may have, and failed.
      The page gets an attempt counted (record_transcription_failure:
      back of the line, `errored` after MAX_TRANSCRIPTION_ATTEMPTS) and
      the run moves on, until MAX_CLI_FAILURES_IN_A_ROW in a row, which
      stops it with `credential_error` set, for the worker to pause on.
    Every page done before a stop is already committed; the rest stay
    `ready`.

    `check_enabled=False` skips the transcription_enabled gate entirely
    -- only the CLI command's own `--ignore-enabled-gate` (one explicit,
    human-typed `--engine cli` invocation) ever passes this; the web
    route and the worker's auto-submit tick always leave it enforced.
    """
    settings = get_settings(project.credential_owner_id)
    if check_enabled:
        require_transcription_enabled(project.credential_owner_id)
    model = model or settings.journal_default_model

    def gather():
        return _gather_submittable_pages(db, project, settings, notebook_id=notebook_id, scan_ids=scan_ids, force=force, enforce_min_pages=False)

    # A look first, reading only, so an idle tick writes nothing.
    _pages, held, missing_scan_ids = gather()
    if held is not None:
        return {"done": 0, "skipped": 0, "missing_scan_ids": missing_scan_ids, **held}
    with submit_lease(db, project, CLI_STEP_LEASE) as lease:
        # Again under the mark: another submission may have done some meanwhile.
        pages, held, missing_scan_ids = gather()
        if held is not None:
            return {"done": 0, "skipped": 0, "missing_scan_ids": missing_scan_ids, **held}
        return _transcribe_via_cli(db, project, settings, pages, model, max_pages, missing_scan_ids, lease)


def _transcribe_via_cli(
    db: Session, project: Project, settings, pages: list[Page], model: str | None, max_pages: int | None, missing_scan_ids: list[str], lease: _SubmitLease
) -> dict:
    truncated = max_pages is not None and len(pages) > max_pages
    if max_pages is not None:
        pages = pages[:max_pages]

    owner_id = project.credential_owner_id
    cli_engine = CliEngine(owner_id)
    failures_in_a_row = settings.cli_failures_in_a_row or 0
    done = 0
    skipped = 0
    usage_limit_hit = False
    credential_error = None
    unreachable = None
    last_failure = None
    cap_hit = None
    taken_over = False
    for page in pages:
        if not lease.renew(CLI_STEP_LEASE):
            taken_over = True  # stalled past its lease; the other submission carries on
            break
        cap_hit = check_cli_usage_caps(db, owner_id, settings)
        if cap_hit:
            break
        # The picture is made first, outside the call below: a missing
        # original isn't a claude -p call (so it isn't counted as one),
        # and it's this page's problem alone -- skipped, so it can't
        # stall every page behind it the way it once could.
        try:
            page_input = PageInput.for_page(page, project.languages)
        except OriginalMissingError as exc:
            log.error("page %s held back: %s", page.id, exc)
            mark_missing(page.scan)
            db.commit()
            skipped += 1
            continue
        # Every call that went out counts against the admin's own caps
        # (cli_usage.py), whether it worked or not: a failed call still
        # used a turn. One that never left (CliUnreachableError) doesn't.
        failure = None
        try:
            result = cli_engine.transcribe_one(page_input, model=model)
        except CliUnreachableError as exc:
            # Nothing was sent, so nothing was used and it isn't this
            # page's fault. Stop; the next tick tries again.
            unreachable = str(exc)
            break
        except UsageLimitError:
            record_cli_call(db, owner_id)
            usage_limit_hit = True
            break
        except Exception as exc:
            # A call went out, or may have, and failed: claude's own
            # error, a timeout, claude_cli breaking mid-call, or an answer
            # that isn't the JSON asked for. Before audit #9 anything but
            # claude's own error escaped from here, and the same page was
            # sent again every tick, forever.
            failure = _cli_failure_reason(exc)
        else:
            try:
                _save_cli_transcription(db, page, owner_id, model, result)
            except Exception as exc:
                _rollback(db)
                failure = f"claude -p answered, but saving the answer failed: {exc!r}"

        if failure is not None:
            last_failure = failure
            failures_in_a_row = _cli_call_failed(db, page, owner_id, failures_in_a_row, failure)
            if failures_in_a_row >= MAX_CLI_FAILURES_IN_A_ROW:
                credential_error = (
                    f"claude -p failed {failures_in_a_row} times in a row, so it's paused until a check "
                    f"succeeds. Last error: {failure}"
                )
                break
            skipped += 1
            continue

        done += 1
        if failures_in_a_row:
            failures_in_a_row = 0
            _set_cli_failures_in_a_row(owner_id, 0)
        # Only safe once the transcription is actually committed -- see
        # app/services/pages_review.py's module docstring.
        from app.services.pages_review import ensure_review_cache

        ensure_review_cache(db, page)

    return {
        "pages": len(pages),
        "done": done,
        "skipped": skipped,
        "usage_limit_hit": usage_limit_hit,
        "credential_error": credential_error,
        "unreachable": unreachable,
        "last_failure": last_failure,
        "taken_over": taken_over,
        "cap_hit": cap_hit,
        "truncated": truncated,
        "missing_scan_ids": missing_scan_ids,
    }


# claude -p calls that may each have used plan usage, failing one after
# another with no page working in between: past this many, auto-submit
# pauses (cli_credential_error) instead of trying page after page. A
# failed page also goes to the back of the line (_gather_submittable_pages),
# so one bad page alone doesn't trip this.
MAX_CLI_FAILURES_IN_A_ROW = 3
# A paid answer that fails to save (a busy database) gets this many tries,
# this far apart, before it counts as a failed call.
SAVE_ATTEMPTS = 2
SAVE_RETRY_SECONDS = 5


def _cli_failure_reason(exc: Exception) -> str:
    if isinstance(exc, CliCallError):
        return str(exc)
    if isinstance(exc, (json.JSONDecodeError, KeyError)):
        return f"claude -p response wasn't valid JSON: {exc}"
    return f"claude -p call failed: {exc!r}"


def _rollback(db: Session) -> None:
    try:
        db.rollback()
    except Exception:
        log.exception("rollback failed")


def _set_cli_failures_in_a_row(owner_id: str | None, count: int) -> None:
    if not owner_id:  # a legacy project with no owner has nowhere to keep it
        return
    from app.config import write_overrides

    try:
        write_overrides({"cli_failures_in_a_row": count}, owner_id)
    except Exception:
        log.exception("couldn't store the claude -p failures-in-a-row count for %s", owner_id)


def _save_cli_transcription(db: Session, page: Page, owner_id: str | None, model: str | None, result: dict) -> None:
    """Saves a claude -p answer and logs its call in one commit. The answer
    has been paid for, so a busy database gets another try after a pause
    rather than losing it and paying for the page again later."""
    # Lazy: batch_submit is imported very early (the batches router, the
    # worker, the CLI), and this pulls in more of app.models.
    from app.services.transcription_results import attach_transcription

    for attempt in range(1, SAVE_ATTEMPTS + 1):
        try:
            db.add(CliCallLog(owner_id=owner_id, called_at=datetime.utcnow()))
            run = Run(page_id=page.id, engine="cli", model=model or "default", raw_json=result)
            db.add(run)
            db.flush()
            attach_transcription(db, page, run, result)
            db.commit()
            return
        except OperationalError:
            db.rollback()
            if attempt == SAVE_ATTEMPTS:
                raise
            log.warning("saving page %s's transcription failed; trying again in %d s", page.id, SAVE_RETRY_SECONDS)
            time.sleep(SAVE_RETRY_SECONDS)


def _cli_call_failed(db: Session, page: Page, owner_id: str | None, failures_in_a_row: int, reason: str) -> int:
    """Counts a failed call: in a row first, in the settings file, so it
    still counts when the database is what's failing; then against the
    page, which parks it at "errored" after MAX_TRANSCRIPTION_ATTEMPTS."""
    failures_in_a_row += 1
    _set_cli_failures_in_a_row(owner_id, failures_in_a_row)
    log.warning("claude -p failed on page %s (%d in a row): %s", page.id, failures_in_a_row, reason)
    try:
        db.add(CliCallLog(owner_id=owner_id, called_at=datetime.utcnow()))
        record_transcription_failure(page, reason)
        db.commit()
    except Exception:
        _rollback(db)
        log.exception("couldn't record the failed claude -p call on page %s", page.id)
    return failures_in_a_row
