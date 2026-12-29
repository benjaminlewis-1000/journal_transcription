"""Pulls finished Batch API results into `runs`/`page_text` -- shared by
the manual `/collect` route and the worker's auto-collect tick (see
worker.py's poll_batches), so a batch ending doesn't require someone to
remember to trigger collection by hand.
"""
from __future__ import annotations

import logging

from sqlalchemy import update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.models import Batch, Page, Project, Run
from app.services.batch_submit import record_transcription_failure
from app.services.pages_review import ensure_review_cache
from app.services.pricing import compute_cost
from app.services.transcribe import BatchEngine
from app.services.transcription_results import attach_transcription

log = logging.getLogger("journal.batch_collect")


def _awaiting(page: Page | None, run: Run) -> bool:
    """True only while `run` is still the page's open submission: the page
    is `submitted` and no newer run has been started for it. Anything else
    means this result was already applied (or the page has moved on to a
    later submission), and applying it again would overwrite whatever
    happened since -- a human's review included (audit 2026-12-15 #1)."""
    if page is None or page.status != "submitted":
        return False
    newest = db_newest_run(page)
    return newest is not None and newest.id == run.id


def db_newest_run(page: Page) -> Run | None:
    from sqlalchemy.orm import object_session

    return object_session(page).query(Run).filter_by(page_id=page.id).order_by(Run.created_at.desc()).first()


def _apply_result(db: Session, page: Page, run: Run, entry: dict, page_json: dict) -> None:
    run.raw_json = page_json
    run.tokens_in = entry["tokens_in"]
    run.tokens_out = entry["tokens_out"]
    run.tokens_cache_write = entry["tokens_cache_write"]
    run.tokens_cache_read = entry["tokens_cache_read"]
    run.cost = compute_cost(
        model=run.model,
        input_tokens=entry["tokens_in"] or 0,
        output_tokens=entry["tokens_out"] or 0,
        cache_write_tokens=entry["tokens_cache_write"] or 0,
        cache_read_tokens=entry["tokens_cache_read"] or 0,
        batch=True,
    )
    attach_transcription(db, page, run, page_json)


def collect_batch_results(db: Session, batch: Batch) -> dict:
    """Safe to call repeatedly -- a batch not yet `ended` is a no-op, an
    already-`collected` (or failed) batch is left alone entirely, and even
    within a batch a result is applied only to a page still waiting on
    exactly that run (see `_awaiting`). Re-applying used to overwrite the
    page's text, push a reviewed page back to `transcribed`, and add a
    second set of flags (audit 2026-12-15 #1).
    An individual request that came back `errored`/`expired` (not
    `succeeded`), or one that parsed to nothing, counts against that
    page's own retry limit (see record_transcription_failure) rather
    than being silently resubmitted forever -- not billed, so a retry is
    free, but a page that keeps failing the same way eventually needs a
    human to notice instead of cycling ready -> submitted -> ready.
    """
    if batch.status != "submitted":
        return {"status": batch.status, "collected": 0, "skipped": 0}
    project = db.get(Project, batch.project_id)
    engine = BatchEngine(project.credential_owner_id if project else None)
    status = engine.poll(batch.api_batch_id)
    if status != "ended":
        return {"status": status, "collected": 0, "skipped": 0}

    results = engine.collect(batch.api_batch_id)
    # Under the write lock, read as it is now: another collect -- the
    # worker's, or a click on Collect -- may have applied these results
    # while this one was downloading them (audit #26). Applying them twice
    # would add every flag twice.
    db.execute(update(Batch).where(Batch.id == batch.id).values(status=Batch.status).execution_options(synchronize_session=False))
    db.refresh(batch)
    if batch.status != "submitted":
        db.rollback()
        return {"status": batch.status, "collected": 0, "skipped": 0}
    collected = 0
    skipped = 0
    transcribed_pages = []
    for entry in results:
        page_id = entry["custom_id"]
        run = db.query(Run).filter_by(page_id=page_id, batch_id=batch.id).one_or_none()
        if run is None:
            continue
        page = db.get(Page, page_id, populate_existing=True)
        if not _awaiting(page, run):
            skipped += 1
            continue
        page_json = entry["transcription"]
        if entry["status"] != "succeeded" or page_json is None:
            reason = entry.get("error") or (
                "model response wasn't valid JSON" if entry["status"] == "succeeded" else f"batch request {entry['status']}"
            )
            record_transcription_failure(page, reason)
            continue

        # Each result in a savepoint of its own: one that is valid JSON but
        # the wrong shape (an "uncertain" item with no "text", say) makes
        # attach_transcription raise, and that must cost only its own page.
        # It used to fail the whole collect, and after a few tries every
        # page in the batch went back to be sent and paid for again,
        # results already applied included (audit #32).
        # A database error isn't this result's fault ("database is locked",
        # say): it fails the whole collect, as before, for the next tick to
        # try again with nothing applied, rather than resending a page whose
        # result was fine.
        try:
            with db.begin_nested():
                _apply_result(db, page, run, entry, page_json)
        except SQLAlchemyError:
            raise
        except Exception as exc:
            log.warning("batch %s: the result for page %s couldn't be applied: %r", batch.id, page_id, exc)
            record_transcription_failure(page, f"the transcription came back in a shape that couldn't be used ({type(exc).__name__}: {exc})")
            continue
        transcribed_pages.append(page)
        collected += 1

    # An ended batch has one result per request, so a page still waiting
    # here means the download came back short without an error. Keep what
    # did arrive, but leave the batch "submitted" so the next check
    # downloads it again -- the results already applied are skipped then
    # (see _awaiting), so only the missing pages get filled in. The worker
    # gives up after a few tries and sends whatever is still missing back
    # to be resubmitted (see worker.poll_batches).
    missing = sum(1 for run in batch.runs if _awaiting(db.get(Page, run.page_id), run))
    if not missing:
        batch.status = "collected"
    db.commit()
    # Only safe to resolve review positions once the transcription (and
    # its Spans/PageText) is actually committed -- see
    # app/services/pages_review.py's module docstring for why this runs
    # here rather than at page-view time. OCR might not exist yet for a
    # freshly-ingested page; ensure_review_cache no-ops until it does.
    for page in transcribed_pages:
        ensure_review_cache(db, page)
    return {
        "status": "incomplete" if missing else status,
        "collected": collected,
        "skipped": skipped,
        "missing": missing,
        "total_cost": sum(r.cost for r in batch.runs if r.cost),
    }
