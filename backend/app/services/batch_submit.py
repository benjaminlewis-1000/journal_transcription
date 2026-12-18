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
from datetime import datetime, timedelta

from sqlalchemy.orm import Session

from app.config import get_settings
from app.models import Batch, Notebook, Page, Project, Run, Scan
from app.services.cli_usage import check_cli_usage_caps, record_cli_call
from app.services.notebook_pages import notebook_membership_clause, project_membership_clause
from app.services.originals_check import mark_missing
from app.services.page_image import OriginalMissingError
from app.services.transcribe import (
    BatchEngine,
    CliEngine,
    PageInput,
    UsageLimitError,
    require_transcription_enabled,
    split_into_batches,
)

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
    pages = query.order_by(Page.created_at.asc()).all()
    missing_scan_ids = sorted(set(scan_ids) - {p.scan_id for p in pages}) if scan_ids else []
    if not pages:
        return [], {"pages": 0}, missing_scan_ids

    oldest_age = datetime.utcnow() - pages[0].created_at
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

    pages, held, _ = _gather_submittable_pages(db, project, settings, notebook_id=notebook_id, force=force)
    if held is not None:
        return {"batches": [], **held}

    oldest_age = datetime.utcnow() - pages[0].created_at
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
        api_batch_id = engine.submit(chunk, model)
        batch = Batch(
            project_id=project.id, api_batch_id=api_batch_id, model=model, status="submitted", submitted_at=datetime.utcnow()
        )
        db.add(batch)
        db.flush()
        for page_input in chunk:
            page = db.get(Page, page_input.page_id)
            page.status = "submitted"
            db.add(Run(page_id=page.id, batch_id=batch.id, engine="batch", model=model, raw_json={}))
        created.append(batch.id)
        # Committed per batch, not once at the end: pictures are made
        # between batches, and one that fails after a batch is already
        # with Anthropic must not lose the record of that batch (its
        # results would never be collected and its pages sent again).
        db.commit()

    return {
        "batches": created,
        "pages": len(pages),
        "auto_aged": aged_past_hold and below_threshold and not force,
    }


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

    Stops early (without error) on the first UsageLimitError -- every
    page up to that point is already committed, and whatever's left over
    stays `ready` for the next call (or the next tick) to pick up, same
    resume-cleanly behavior the CLI command has always had. A page whose
    response fails to parse is skipped rather than aborting the rest of
    the run, counting against its own retry limit the same as any
    other transcription failure (see record_transcription_failure) --
    `ready` again if it's still got attempts left, `errored` once it
    doesn't.

    `check_enabled=False` skips the transcription_enabled gate entirely
    -- only the CLI command's own `--ignore-enabled-gate` (one explicit,
    human-typed `--engine cli` invocation) ever passes this; the web
    route and the worker's auto-submit tick always leave it enforced.
    """
    settings = get_settings(project.credential_owner_id)
    if check_enabled:
        require_transcription_enabled(project.credential_owner_id)
    model = model or settings.journal_default_model

    pages, held, missing_scan_ids = _gather_submittable_pages(
        db, project, settings, notebook_id=notebook_id, scan_ids=scan_ids, force=force, enforce_min_pages=False
    )
    if held is not None:
        return {"done": 0, "skipped": 0, "missing_scan_ids": missing_scan_ids, **held}

    truncated = max_pages is not None and len(pages) > max_pages
    if max_pages is not None:
        pages = pages[:max_pages]

    cli_engine = CliEngine(project.credential_owner_id)
    done = 0
    skipped = 0
    usage_limit_hit = False
    credential_error = None
    cap_hit = None
    for page in pages:
        cap_hit = check_cli_usage_caps(db, project.credential_owner_id, settings)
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
        try:
            result = cli_engine.transcribe_one(page_input, model=model)
        except UsageLimitError:
            usage_limit_hit = True
            break
        except RuntimeError as exc:
            # Confirmed live: a stale/missing credential (claude -p's
            # "Not logged in" response) used to propagate straight out of
            # this loop and crash the whole call -- for the worker's
            # auto-submit tick, an uncaught exception here meant it never
            # even reached its own except block cleanly, retrying the
            # exact same first page every tick, forever, while the other
            # 15+ ready pages behind it never got a chance. Since this
            # error means every subsequent page will fail the same way
            # (same credential, same owner), stop here rather than
            # looping through the rest one at a time.
            credential_error = str(exc)
            break
        except (json.JSONDecodeError, KeyError) as exc:
            record_transcription_failure(page, f"claude -p response wasn't valid JSON: {exc}")
            skipped += 1
            continue
        finally:
            # Every attempt counts against the caps below, success or
            # not -- a failed/skipped call still used a real turn
            # against the admin's Pro/Max plan. Runs even on the break/
            # continue above (finally always does), just not on the
            # cap_hit check itself, which never called out at all.
            record_cli_call(db, project.credential_owner_id)

        # Imported here, not at module level: both pull in app.models
        # (Span, PageText, ...) and app.services.pages_review pulls in
        # app.models.OcrRun -- fine as ordinary top-level imports from
        # most callers, but batch_submit is itself imported very early
        # (the batches router, the worker, the CLI), so keeping these
        # two lazy avoids having to reason about exact import order.
        from app.services.pages_review import ensure_review_cache
        from app.services.transcription_results import attach_transcription

        run = Run(page_id=page.id, engine="cli", model=model or "default", raw_json=result)
        db.add(run)
        db.flush()
        attach_transcription(db, page, run, result)
        done += 1
        db.commit()
        # Only safe once the transcription is actually committed -- see
        # app/services/pages_review.py's module docstring.
        ensure_review_cache(db, page)

    return {
        "pages": len(pages),
        "done": done,
        "skipped": skipped,
        "usage_limit_hit": usage_limit_hit,
        "credential_error": credential_error,
        "cap_hit": cap_hit,
        "truncated": truncated,
        "missing_scan_ids": missing_scan_ids,
    }
