"""Background worker: checks originals, picks up new scans and scores their
splits, submits ready pages for transcription and collects the results,
and runs Vision OCR, all without blocking the UI. New scans are looked for
in a Drive folder once a day and in a local folder on every pass (see
run_auto_discovery).

A separate process from the API (same codebase), started by
`docker-compose.yml`'s `worker` service.
"""
from __future__ import annotations

import logging
import time
from datetime import datetime, timedelta

from sqlalchemy import or_

from app.timeutil import utcnow
from app.config import get_settings
from app.db import SessionLocal, rollback_quietly
from app.models import Batch, Notebook, NotebookPage, OcrRun, Page, Project, Scan
from app.routers.scans import score_pending_scans
from app.services.originals_check import mark_missing
from app.services.page_image import OriginalMissingError

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("journal.worker")

POLL_INTERVAL_SECONDS = 60
# How often a Drive folder is listed for new scans by the worker itself
# (audit #45; see run_auto_discovery), and how soon after a failed check.
DRIVE_CHECK_EVERY = timedelta(hours=24)
DRIVE_RETRY_AFTER_FAILURE = timedelta(hours=1)
VISION_OCR_BATCH_SIZE = 20  # per tick, so one slow/failing page can't stall the whole queue indefinitely
# How many waiting pages a tick reads, fewest tries first: enough for its
# VISION_OCR_BATCH_SIZE calls with pages skipped on the way, not all of
# them (audit #45).
VISION_LOOK_AHEAD = VISION_OCR_BATCH_SIZE * 4
# Past this many consecutive poll/collect exceptions (network error, an
# expired/inaccessible batch on Anthropic's side, ...), or this long
# since submission with no resolution either way, a batch is given up
# on rather than retried every tick forever with no visible signal.
MAX_BATCH_POLL_FAILURES = 5
BATCH_STALE_HOURS = 72
# claude -p's Pro/Max plan usage limit is a rolling ~5h window -- once
# hit, wait this long before trying again rather than retrying every
# POLL_INTERVAL_SECONDS tick for hours. See run_batch_auto_submit.
USAGE_LIMIT_PROBE_COOLDOWN_SECONDS = 5 * 60 * 60
# What run_originals_check last logged, so it logs a change, not every tick.
_last_original_problems: tuple[int, int] | None = None


def _rollback(db) -> None:
    rollback_quietly(db, log, "the worker's session")


def _fail_batch(db, batch: Batch, reason: str) -> None:
    from app.services.batch_submit import record_transcription_failure

    batch.status = "failed"
    batch.error = reason
    for run in batch.runs:
        page = db.get(Page, run.page_id)
        # Only the ones this batch never actually resolved -- a run
        # whose page already moved on (collected successfully, or
        # already re-submitted in a later batch) shouldn't be double-
        # counted against its retry limit just because this stale batch
        # is finally being cleaned up.
        if page is not None and page.status == "submitted":
            record_transcription_failure(page, reason)


def check_unconfirmed_uploads(db) -> None:
    """Batch uploads that never got an answer: asks Anthropic whether they
    arrived (app/services/batch_uploads.py). Before poll_batches, so an
    upload found to have arrived is collected in the same pass."""
    from app.services.batch_uploads import check_unconfirmed_uploads as check

    check(db)


def poll_batches(db) -> None:
    """Checks every still-`submitted` batch and collects it the moment
    it ends -- no separate manual step required (collect_batch_results
    itself is a no-op, cheaply, for a batch that's still in_progress).
    Retrieving results costs nothing beyond what the original run
    already billed, so polling/collecting eagerly here has no downside.

    A batch that can't be resolved at all -- repeated poll/collect
    exceptions, or just stuck "submitted" for days with no exception
    but also no "ended" -- is given up on via `_fail_batch` rather than
    looping here forever with nothing ever surfacing to an admin.
    """
    from app.services.batch_collect import collect_batch_results

    for batch in db.query(Batch).filter(Batch.status == "submitted").all():
        try:
            result = collect_batch_results(db, batch)
        except Exception:
            log.exception("failed to poll/collect batch %s", batch.id)
            # Throw away whatever the collect got through before it
            # raised: committing it (as this used to) left those pages
            # transcribed under a batch still marked "submitted", for the
            # next tick to apply all over again (audit 2026-12-15 #1).
            db.rollback()
            batch.poll_failures += 1
            if batch.poll_failures >= MAX_BATCH_POLL_FAILURES:
                _fail_batch(db, batch, "repeated poll/collect failures -- see worker logs")
            db.commit()
            continue
        if result["status"] == "ended":
            log.info("batch %s collected: %d page(s)", batch.id, result["collected"])
        elif result["status"] == "incomplete":
            # The batch finished but the download was missing some pages
            # (see collect_batch_results). Download it again next tick; if
            # pages are still missing after a few tries, give up and send
            # just those pages back to be resubmitted.
            batch.poll_failures += 1
            log.warning("batch %s: %d page(s) missing from the results (try %d)", batch.id, result["missing"], batch.poll_failures)
            if batch.poll_failures >= MAX_BATCH_POLL_FAILURES:
                _fail_batch(db, batch, f"results were still missing {result['missing']} page(s) after {batch.poll_failures} downloads")
            db.commit()
        elif batch.submitted_at and utcnow() - batch.submitted_at > timedelta(hours=BATCH_STALE_HOURS):
            _fail_batch(db, batch, f"still '{result['status']}' after {BATCH_STALE_HOURS}h")
            db.commit()


def run_auto_discovery(db) -> None:
    """Looks for new scans: a Drive folder once a day (audit #45), a local
    folder on every pass.

    Listing the Drive folder took about 6 s and 8 Drive calls (1,299 files
    in 8 folders, measured 2026-12-29), and new scans come rarely, so the
    user chose once a day; opening the projects page asks for a check too
    (trigger_ingest's `if_not_recent`), and the Ingest button checks at
    once. Each Drive check is an IngestRun, the same as the button's, so
    the next one is due DRIVE_CHECK_EVERY after the last finished check of
    any kind, or DRIVE_RETRY_AFTER_FAILURE after a failed one. A local
    folder costs only a look at file sizes and dates on this machine.
    """
    from app.services.ingest import ingest_project

    for project in db.query(Project).filter_by(archived=False).all():
        if project.source_type == "drive":
            try:
                _check_drive_if_due(db, project)
            except Exception as exc:
                db.rollback()  # first: reading project.id needs a usable session
                log.exception("auto-discovery failed for project %s", project.id)
                project.last_ingest_error = str(exc) or repr(exc)
                project.last_ingest_error_at = utcnow()
                db.commit()
            continue
        try:
            outcome = ingest_project(db, project)
            if outcome.new_scans:
                log.info("ingested %d new scans for project %s", len(outcome.new_scans), project.name)
            if outcome.changed_files:
                log.warning("%d file(s) changed since last ingest for project %s: %s", len(outcome.changed_files), project.name, outcome.changed_files)
            notebook_ids = {s.notebook_id for s in outcome.new_scans}
            for notebook_id in notebook_ids:
                score_pending_scans(db, notebook_id)
            # Clears whatever a previous tick recorded -- this run
            # reached the end cleanly, so whatever was wrong (if
            # anything) has healed on its own. See last_ingest_error's
            # own docstring on Project for why this is tracked at all.
            if project.last_ingest_error is not None:
                log.info("auto-discovery recovered for project %s", project.name)
                project.last_ingest_error = None
                project.last_ingest_error_at = None
                db.commit()
        except Exception as exc:
            db.rollback()  # first: reading project.id needs a usable session
            log.exception("auto-discovery failed for project %s", project.id)
            project.last_ingest_error = str(exc)
            project.last_ingest_error_at = utcnow()
            db.commit()


def _check_drive_if_due(db, project) -> None:
    """One Drive project's daily check, recorded as an IngestRun (see
    run_auto_discovery). run_ingest_tracked records its own outcome, the
    admin banner's error included; skipped while another check runs."""
    from app.services.ingest_run import last_finished_run, run_ingest_tracked, start_run

    last = last_finished_run(db, project.id)
    if last is not None:
        wait = DRIVE_CHECK_EVERY if last.status == "done" else DRIVE_RETRY_AFTER_FAILURE
        if utcnow() - last.finished_at < wait:
            return
    run, already_running = start_run(db, project.id)
    if already_running:
        return
    run_ingest_tracked(project.id, run.id)
    db.expire_all()  # what that run's own session wrote


def run_batch_auto_submit(db) -> None:
    """Automatic side of the holding/batching policy: submit_ready_pages
    (Batch API) or submit_ready_pages_via_cli (claude -p) itself decides
    whether to actually submit (size threshold or the 24h age override
    -- see app/services/batch_submit.py) or hold. Which one runs is each
    project's *own* admin's `journal_default_engine` setting -- read per
    project, not once globally, since different projects can have
    different credential_owner_id admins with different choices (see
    the multi-admin design in CLAUDE.md). Confirmed as a real bug before
    this: this tick used to call submit_ready_pages (Batch API)
    unconditionally, completely ignoring that setting -- an admin who'd
    chosen "claude -p" still got real Batch API spend the moment
    transcription_enabled went on, with no way to tell from the setting
    alone that it wasn't actually being honored.

    TranscriptionDisabledError is the common, expected case while an
    admin hasn't opted in yet, so it's skipped quietly rather than
    logged as a failure every tick.
    """
    from datetime import datetime

    from app.config import get_settings, write_overrides
    from app.services.batch_submit import (
        SubmitBusy,
        BATCH_AUTO_SUBMIT_ARM_DELAY_SECONDS,
        BATCH_AUTO_SUBMIT_SPLIT_ACTIVITY_COOLDOWN_SECONDS,
        CLI_AUTO_SUBMIT_MAX_PAGES_PER_TICK,
        submit_ready_pages,
        submit_ready_pages_via_cli,
    )
    from app.services.transcribe import TranscriptionDisabledError

    for project in db.query(Project).filter_by(archived=False).all():
        try:
            settings = get_settings(project.credential_owner_id)
            if settings.journal_default_engine == "cli":
                if settings.cli_credential_error:
                    # Already known broken as of the last real attempt or
                    # the heartbeat phase (see run_cli_credential_heartbeat,
                    # which retries it cheaply on its own schedule and
                    # will clear this the moment it's fixed) -- no point
                    # retrying it against real pages every 60s in the
                    # meantime. Deliberately does NOT fall back to the
                    # Batch API: that engine spends real per-token API
                    # credit, and this project's standing rule is that a
                    # Batch API call only ever happens when an admin has
                    # explicitly chosen it (journal_default_engine=="batch",
                    # or an explicit `cli submit --engine batch`/web
                    # submit) -- never automatically on another engine's
                    # behalf. Ready pages just wait for the credential to
                    # be fixed.
                    log.warning(
                        "claude -p credential inactive for project %s -- auto-submit is paused until it's fixed "
                        "(no automatic fallback to the Batch API): %s",
                        project.name,
                        settings.cli_credential_error,
                    )
                    continue

                # claude -p's own Pro/Max 5-hour usage limit is a
                # different problem than a broken credential: it's
                # certain to clear on its own, with no admin action
                # needed, but we have no visibility into exactly when
                # (see UsageLimitError -- just a stderr substring match,
                # no reset timestamp from Anthropic). Hammering a real
                # `claude -p` call every 60s tick for the ~5h it takes to
                # reset wastes calls and spams the logs for no benefit,
                # so once hit, wait out the same 5h before trying again
                # -- but DO try again then, with a single probe page
                # rather than silently staying paused forever the way a
                # real credential error does.
                usage_limit_hit_at = settings.cli_usage_limit_hit_at
                probing = False
                if usage_limit_hit_at is not None:
                    elapsed = (utcnow() - datetime.fromisoformat(usage_limit_hit_at)).total_seconds()
                    if elapsed < USAGE_LIMIT_PROBE_COOLDOWN_SECONDS:
                        continue
                    if settings.cli_max_calls_per_5h is not None and settings.cli_max_calls_per_5h < 1:
                        # Admin has explicitly capped this project's own
                        # 5h window at zero calls -- respect that,
                        # never probe on its behalf.
                        continue
                    probing = True

                # A slow, steady drip, not "process the whole backlog" --
                # claude -p rides on the admin's own Pro/Max plan usage,
                # a much smaller budget than the Batch API's real rate
                # limits, and this is a synchronous call per page (unlike
                # the Batch API's "fire off an async job" below), so an
                # unbounded run here could blow through a usage window in
                # one tick and then block this same tick from reaching
                # any other project. A probe after a cooldown only risks
                # one page, not the full per-tick budget, in case the
                # limit hasn't actually cleared yet.
                max_pages = 1 if probing else CLI_AUTO_SUBMIT_MAX_PAGES_PER_TICK
                result = submit_ready_pages_via_cli(db, project, max_pages=max_pages)

                if result.get("usage_limit_hit"):
                    log.info(
                        "claude -p usage limit hit for project %s -- waiting %dh before trying again",
                        project.name,
                        USAGE_LIMIT_PROBE_COOLDOWN_SECONDS // 3600,
                    )
                    write_overrides({"cli_usage_limit_hit_at": utcnow().isoformat()}, project.credential_owner_id)
                elif probing and result["done"] >= 1:
                    # The probe actually went through -- the real
                    # Pro/Max limit has reset, not just our own
                    # tracking of it. Clear the cooldown and keep going
                    # this same tick with whatever's left of the normal
                    # per-tick budget instead of waiting another 60s to
                    # resume at full speed.
                    log.info("claude -p usage limit probe succeeded for project %s -- resuming", project.name)
                    write_overrides({"cli_usage_limit_hit_at": None}, project.credential_owner_id)
                    remaining = CLI_AUTO_SUBMIT_MAX_PAGES_PER_TICK - result["done"]
                    if remaining > 0:
                        rest = submit_ready_pages_via_cli(db, project, max_pages=remaining)
                        result = {**rest, "done": result["done"] + rest["done"], "skipped": result["skipped"] + rest["skipped"]}

                if result.get("done"):
                    _submitted_cleanly(db, project)
                    log.info(
                        "auto-submitted %d page(s) via claude -p for project %s (%d skipped, usage_limit_hit=%s)",
                        result["done"],
                        project.name,
                        result["skipped"],
                        result["usage_limit_hit"],
                    )
                if result.get("unreachable"):
                    # Nothing was sent, so it cost nothing: just try again next tick.
                    log.warning("claude_cli unreachable for project %s, trying again next tick: %s", project.name, result["unreachable"])
                if result.get("credential_error"):
                    # Several claude -p calls failed in a row (see
                    # batch_submit.MAX_CLI_FAILURES_IN_A_ROW): a broken
                    # credential, or something else every page is hitting.
                    # Pause until the heartbeat or "Check it works" says
                    # claude -p works, rather than spend a call on every
                    # page; the admin banner shows the reason.
                    log.warning(
                        "pausing claude -p auto-submit for project %s until a check succeeds: %s",
                        project.name,
                        result["credential_error"],
                    )
                    write_overrides(
                        {"cli_credential_error": result["credential_error"], "cli_usage_limit_hit_at": None},
                        project.credential_owner_id,
                    )
                if result.get("cap_hit"):
                    log.info("claude -p call cap reached for project %s: %s", project.name, result["cap_hit"])
            else:
                # The Batch API is the engine that actually spends money
                # the instant a submit fires -- give an admin a window to
                # catch and undo an accidental enable before anything's
                # billed. armed_at is None for a project that was already
                # enabled before this field existed, or has never been
                # toggled since -- treated as already armed, not blocked
                # forever.
                armed_at = settings.batch_auto_submit_armed_at
                if armed_at is not None:
                    seconds_armed = (utcnow() - datetime.fromisoformat(armed_at)).total_seconds()
                    if seconds_armed < BATCH_AUTO_SUBMIT_ARM_DELAY_SECONDS:
                        continue
                # Also hold off while a human is actively working through
                # Split Review for this project -- see
                # BATCH_AUTO_SUBMIT_SPLIT_ACTIVITY_COOLDOWN_SECONDS.
                if project.last_split_activity_at is not None:
                    seconds_idle = (utcnow() - project.last_split_activity_at).total_seconds()
                    if seconds_idle < BATCH_AUTO_SUBMIT_SPLIT_ACTIVITY_COOLDOWN_SECONDS:
                        continue
                result = submit_ready_pages(db, project)
                if result["pages"] and not result.get("held"):
                    if result.get("batches"):
                        _submitted_cleanly(db, project)
                    log.info("auto-submitted %d pages for project %s (batches=%s)", result["pages"], project.name, result["batches"])
        except TranscriptionDisabledError:
            continue
        except SubmitBusy:
            # Someone clicked Submit, or a submission is still running: it
            # has the project; this tries again next tick (audit #26).
            _rollback(db)
            log.info("a submission for project %s is already running -- trying again next tick", project.name)
            continue
        except Exception as exc:
            # Without this, a database error leaves the session unusable
            # and every project after this one fails too (audit #12). It
            # comes first: even reading project.id for the log needs a
            # usable session.
            _rollback(db)
            log.exception("auto-submit failed for project %s", project.id)
            # On the admin banner too, not only in this log (audit #26).
            try:
                project.last_submit_error = (str(exc) or repr(exc))[:1000]
                project.last_submit_error_at = utcnow()
                db.commit()
            except Exception:
                _rollback(db)
                log.exception("couldn't record the submit error for project %s", project.id)


def _submitted_cleanly(db, project) -> None:
    """A submission went through: clear an earlier one's error off the banner."""
    if project.last_submit_error is not None:
        project.last_submit_error = None
        project.last_submit_error_at = None
        db.commit()


def run_cli_credential_heartbeat(db) -> None:
    """One cheap "reply with one word" claude -p call per admin, on
    settings.cli_heartbeat_interval_hours, regardless of whether that
    admin's projects actually have any ready pages or even use the cli
    engine as their default -- a credential that only ever gets
    exercised by sporadic real transcription traffic can otherwise go a
    long time between uses. Reuses claude_cli's own /verify endpoint
    (the same cheap check the Settings page's manual "Check credential"
    button runs) rather than adding a new one.

    Also doubles as the recovery check for cli_credential_error (see
    config.py): a failed heartbeat records the same error a real
    transcribe attempt would, and a successful one clears it -- so
    run_batch_auto_submit's cli-vs-Batch-fallback decision for the next
    tick reflects whatever this phase just found, without waiting for
    another real page to be attempted.
    """
    import os
    from datetime import datetime

    import httpx

    from app.config import get_settings, write_overrides
    from app.services.transcribe import record_cli_check

    owner_ids = {
        p.credential_owner_id for p in db.query(Project).filter_by(archived=False).all() if p.credential_owner_id
    }
    for owner_id in owner_ids:
        settings = get_settings(owner_id)
        interval = settings.cli_heartbeat_interval_hours
        if not interval or not os.path.exists(settings.claude_credentials_file):
            continue
        last = settings.cli_last_heartbeat_at
        if last is not None:
            hours_since = (utcnow() - datetime.fromisoformat(last)).total_seconds() / 3600
            if hours_since < interval:
                continue

        try:
            resp = httpx.post(f"{settings.claude_cli_base_url}/verify", json={"owner_id": owner_id}, timeout=30)
            resp.raise_for_status()
            result = resp.json()
        except Exception as exc:
            log.exception("claude -p heartbeat failed to reach claude_cli for owner %s", owner_id)
            write_overrides({"cli_credential_error": f"Couldn't reach claude_cli: {exc}"}, owner_id)
            continue

        write_overrides({"cli_last_heartbeat_at": utcnow().isoformat()}, owner_id)
        # A heartbeat landing in a Pro/Max usage window must not be filed
        # as a broken credential -- that pauses cli auto-submit until
        # someone clicks "Check it works" (audit #8). record_cli_check
        # sends it to the cooldown/probe path instead.
        outcome = record_cli_check(owner_id, result)
        if outcome["ok"]:
            if settings.cli_credential_error:
                log.info("claude -p heartbeat succeeded for owner %s -- clearing previously recorded credential error", owner_id)
        elif outcome["usage_limit"]:
            log.info("claude -p heartbeat for owner %s hit the usage limit, not a credential problem: %s", owner_id, outcome["detail"])
        else:
            log.warning("claude -p heartbeat for owner %s came back not-ok: %s", owner_id, outcome["detail"])


def run_vision_ocr_pending(db) -> None:
    """Runs right after a split is approved, in effect: any page that
    exists (status beyond `split_pending`) and has no `OcrRun` yet is
    "pending," so a newly-split page picks this up on the next tick
    without any extra signaling.

    Vision's enabled flag is per-admin now, not global, so it can't be
    checked once up front the way it used to be -- each page's own
    project owner might have it on or off independently. Settings are
    still only fetched once per distinct owner per tick, not once per
    page.
    """
    from app.services import vision_ocr

    # A page whose original is missing or changed waits until it's
    # restored (see app/services/originals_check.py) instead of failing
    # here every tick. One that has failed MAX_VISION_ATTEMPTS times is
    # left alone until someone retries it from Failed Pages (audit #10).
    # Each admin's Vision state, once, before anything is loaded: only the
    # pages of admins with Vision on and not paused are read at all. Every
    # page without OCR used to be loaded every tick, and only then checked
    # for whose it was (audit #45).
    now = utcnow()
    owners: dict[str | None, _VisionOwner] = {
        owner_id: _VisionOwner(owner_id, get_settings(owner_id), now) for (owner_id,) in db.query(Project.credential_owner_id).distinct()
    }
    able = [owner_id for owner_id, owner in owners.items() if owner.enabled and not owner.paused]
    if not able:
        return
    named = [owner_id for owner_id in able if owner_id is not None]
    owner_clause = Project.credential_owner_id.in_(named)
    if None in able:  # a project from before credential owners
        owner_clause = or_(owner_clause, Project.credential_owner_id.is_(None))
    base_filter = (
        OcrRun.id.is_(None),
        Page.status != "split_pending",
        Page.deferred.is_(False),
        Scan.original_problem.is_(None),
        Page.ocr_attempts < vision_ocr.MAX_VISION_ATTEMPTS,
        owner_clause,
    )
    # A page pointed into another project (see
    # app/services/notebook_pages.py) needs OCR run exactly once, but
    # whichever project has Vision enabled should be able to pay for
    # it -- not just the page's own primary-owning project -- so this
    # unions the primary-owner pairing with every pointer pairing
    # rather than only joining through Page.notebook_id.
    primary_pages = (
        db.query(Page, Project)
        .join(Scan, Scan.id == Page.scan_id)
        .join(Notebook, Notebook.id == Page.notebook_id)
        .join(Project, Project.id == Notebook.project_id)
        .outerjoin(OcrRun, OcrRun.page_id == Page.id)
        .filter(*base_filter)
        .order_by(Page.ocr_attempts)
        .limit(VISION_LOOK_AHEAD)
    )
    pointer_pages = (
        db.query(Page, Project)
        .join(Scan, Scan.id == Page.scan_id)
        .join(NotebookPage, NotebookPage.page_id == Page.id)
        .join(Notebook, Notebook.id == NotebookPage.notebook_id)
        .join(Project, Project.id == Notebook.project_id)
        .outerjoin(OcrRun, OcrRun.page_id == Page.id)
        .filter(*base_filter)
        .order_by(Page.ocr_attempts)
        .limit(VISION_LOOK_AHEAD)
    )
    # A page that has failed before goes to the back of the line, so it
    # can't hold up the pages behind it while it uses up its tries.
    pages = sorted(primary_pages.all() + pointer_pages.all(), key=lambda pair: pair[0].ocr_attempts)

    # Every call counts toward VISION_OCR_BATCH_SIZE, failed or not:
    # counting only successes let a broken credential try every pending
    # page every tick (audit #10).
    calls = 0
    # A page visible to two projects appears twice above -- attempted
    # at most once per tick regardless of how many projects could pay
    # for it, so a shared page never gets OCR'd (and billed) twice back
    # to back just because a second project's pairing came up right
    # after the first succeeded or failed.
    attempted_page_ids: set[str] = set()
    for page, project in pages:
        if calls >= VISION_OCR_BATCH_SIZE:
            break
        if page.id in attempted_page_ids:
            continue
        owner_id = project.credential_owner_id
        if owner_id not in owners:
            owners[owner_id] = _VisionOwner(owner_id, get_settings(owner_id), now)
        owner = owners[owner_id]
        if not owner.enabled or owner.paused:
            continue
        attempted_page_ids.add(page.id)
        page_id = page.id
        try:
            vision_ocr.run_vision_ocr(db, page, owner_id)
        except OriginalMissingError as exc:
            # Nothing was sent: the picture couldn't be made. Held back
            # like any other missing original.
            _rollback(db)
            log.error("page %s held back from Vision OCR: %s", page_id, exc)
            _commit_or_log(db, lambda: mark_missing(page.scan), f"marking page {page_id}'s original missing")
            continue
        except Exception as exc:
            _rollback(db)
            calls += 1
            reason = str(exc) or repr(exc)
            account = isinstance(exc, vision_ocr.VisionAccountError)
            log.warning("Vision OCR failed for page %s (%s): %s", page_id, "account problem" if account else "page's failure", reason, exc_info=not account)
            owner.failed(reason)
            if not account:

                def strike(page=page, reason=reason):
                    page.ocr_attempts += 1
                    page.last_ocr_error = reason

                _commit_or_log(db, strike, f"recording page {page_id}'s failed Vision OCR")
            continue
        calls += 1
        owner.worked()


class _VisionOwner:
    """One admin's Vision state for one tick: whether it's on and paused,
    and the failures-in-a-row count, written back to their settings file
    as it changes (see Settings.google_vision_failures_in_a_row)."""

    def __init__(self, owner_id, settings, now: datetime):
        from app.services.vision_ocr import MAX_VISION_FAILURES_IN_A_ROW, VISION_PAUSE_HOURS

        self.owner_id = owner_id
        self.enabled = settings.google_vision_enabled
        self.now = now
        self.max_in_a_row = MAX_VISION_FAILURES_IN_A_ROW
        self.pause = timedelta(hours=VISION_PAUSE_HOURS)
        until = settings.google_vision_paused_until
        self.paused = bool(until) and now < datetime.fromisoformat(until)
        self.in_a_row = settings.google_vision_failures_in_a_row or 0
        self.needs_clearing = bool(self.in_a_row or until or settings.google_vision_pause_reason)

    def failed(self, reason: str) -> None:
        self.in_a_row += 1
        updates = {"google_vision_failures_in_a_row": self.in_a_row}
        if self.in_a_row >= self.max_in_a_row:
            # After a pause runs out the count is still at the limit, so a
            # single further failure pauses again: one call per pause.
            self.paused = True
            updates["google_vision_paused_until"] = (self.now + self.pause).isoformat()
            updates["google_vision_pause_reason"] = reason
            log.warning(
                "pausing Vision OCR for owner %s for %s after %d failures in a row: %s", self.owner_id, self.pause, self.in_a_row, reason
            )
        self.needs_clearing = True
        self._write(updates)

    def worked(self) -> None:
        if self.needs_clearing:
            if self.in_a_row:
                log.info("Vision OCR worked again for owner %s", self.owner_id)
            self.in_a_row = 0
            self.needs_clearing = False
            self._write({"google_vision_failures_in_a_row": 0, "google_vision_paused_until": None, "google_vision_pause_reason": None})

    def _write(self, updates: dict) -> None:
        if not self.owner_id:  # a legacy project with no owner has nowhere to keep it
            return
        from app.config import write_overrides

        try:
            write_overrides(updates, self.owner_id)
        except Exception:
            log.exception("couldn't store Vision OCR's failure count for %s", self.owner_id)


def _commit_or_log(db, change, what: str) -> None:
    """Applies `change` and commits it; a failure (a busy database) is
    logged rather than raised, so the run carries on."""
    try:
        change()
        db.commit()
    except Exception:
        _rollback(db)
        log.exception("%s failed", what)


def run_originals_check(db) -> None:
    """Every original still there and unchanged -- see
    app/services/originals_check.py. First in the tick, so the phases
    after it already leave out pages whose original has a problem."""
    from app.services.originals_check import check_originals

    global _last_original_problems
    result = check_originals(db)
    if result.repaired:
        log.warning("re-downloaded %d original(s) from Drive: %s", len(result.repaired), ", ".join(result.repaired))
    problems = (result.missing, result.changed)
    if problems != _last_original_problems:  # each file is logged on its own when it goes wrong
        log.log(
            logging.ERROR if any(problems) else logging.INFO,
            "originals with problems: %d missing, %d changed%s",
            *problems,
            " -- their pages are held back (see the admin banner)" if any(problems) else "",
        )
        _last_original_problems = problems


def tick() -> None:
    """Each phase gets its own try/except -- a failure in one (even in
    its outer query, not just per-item work) must not take down the
    whole process. The container's entrypoint (watchfiles) only
    respawns on a file-change event, not on process crash, so an
    uncaught exception here used to mean automatic submission silently
    stayed dead until someone noticed and restarted the container by
    hand -- confirmed live: a transient schema-mismatch query error
    during a deploy's brief pre-migration window killed the process at
    startup and every tick after it silently never ran again.
    """
    db = SessionLocal()
    try:
        for phase in (
            run_originals_check,
            run_auto_discovery,
            check_unconfirmed_uploads,
            poll_batches,
            run_cli_credential_heartbeat,
            run_batch_auto_submit,
            run_vision_ocr_pending,
        ):
            try:
                phase(db)
            except Exception:
                log.exception("worker tick phase %s failed", phase.__name__)
                # A database error leaves the session unusable until it's
                # rolled back, so every later phase would fail too (audit #12).
                _rollback(db)
        _record_heartbeat()
    finally:
        db.close()


# A finished pass, for the admin banner (setup_check._check_worker): a
# worker that hangs or dies anywhere stops writing it, so it can't stall
# silently (audit #26). Written even when a phase failed -- the loop is alive.
HEARTBEAT_FILE = "worker_heartbeat.json"


def _record_heartbeat() -> None:
    import json
    from datetime import timezone
    from pathlib import Path

    from app.atomic_files import write_atomically

    try:
        path = Path(get_settings().journal_data_dir) / HEARTBEAT_FILE
        write_atomically(path, json.dumps({"finished_at": datetime.now(timezone.utc).isoformat()}))
    except Exception:
        log.exception("couldn't record the worker's heartbeat")


def main() -> None:
    log.info("journal worker starting, polling every %ds", POLL_INTERVAL_SECONDS)
    while True:
        tick()
        time.sleep(POLL_INTERVAL_SECONDS)


if __name__ == "__main__":
    main()
