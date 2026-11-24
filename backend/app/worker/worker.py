"""Background worker: polls batches, runs splits, OCR (phase 2) and
stitching without blocking the UI. Also runs the auto-discovery watcher
for projects configured with it, picking up new scans as they land —
e.g. while Grandpa's journals are being scanned.

A separate process from the API (same codebase), started by
`docker-compose.yml`'s `worker` service.
"""
from __future__ import annotations

import logging
import time

from app.config import get_settings
from app.db import SessionLocal
from app.models import Batch, Notebook, OcrRun, Page, Project, Scan
from app.routers.scans import score_pending_scans

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("journal.worker")

POLL_INTERVAL_SECONDS = 60
VISION_OCR_BATCH_SIZE = 20  # per tick, so one slow/failing page can't stall the whole queue indefinitely


def poll_batches(db) -> None:
    """Checks every still-`submitted` batch and collects it the moment
    it ends -- no separate manual step required (collect_batch_results
    itself is a no-op, cheaply, for a batch that's still in_progress).
    Retrieving results costs nothing beyond what the original run
    already billed, so polling/collecting eagerly here has no downside.
    """
    from app.services.batch_collect import collect_batch_results

    for batch in db.query(Batch).filter(Batch.status == "submitted").all():
        try:
            result = collect_batch_results(db, batch)
        except Exception:
            log.exception("failed to poll/collect batch %s", batch.id)
            continue
        if result["status"] == "ended":
            log.info("batch %s collected: %d page(s)", batch.id, result["collected"])


def run_auto_discovery(db) -> None:
    from app.services.ingest import ingest_project

    for project in db.query(Project).filter_by(archived=False).all():
        try:
            outcome = ingest_project(db, project)
            if outcome.new_scans:
                log.info("ingested %d new scans for project %s", len(outcome.new_scans), project.name)
            if outcome.changed_files:
                log.warning("%d file(s) changed since last ingest for project %s: %s", len(outcome.changed_files), project.name, outcome.changed_files)
            notebook_ids = {s.notebook_id for s in outcome.new_scans}
            for notebook_id in notebook_ids:
                score_pending_scans(db, notebook_id)
        except Exception:
            log.exception("auto-discovery failed for project %s", project.id)


def run_batch_auto_submit(db) -> None:
    """Automatic side of the holding/batching policy: submit_ready_pages
    itself decides whether to actually submit (size threshold or the
    24h age override -- see app/services/batch_submit.py) or hold.
    TranscriptionDisabledError is the common, expected case while an
    admin hasn't opted in yet, so it's skipped quietly rather than
    logged as a failure every tick.
    """
    from app.services.batch_submit import submit_ready_pages
    from app.services.transcribe import TranscriptionDisabledError

    for project in db.query(Project).filter_by(archived=False).all():
        try:
            result = submit_ready_pages(db, project)
            if result["pages"] and not result.get("held"):
                log.info("auto-submitted %d pages for project %s (batches=%s)", result["pages"], project.name, result["batches"])
        except TranscriptionDisabledError:
            continue
        except Exception:
            log.exception("auto-submit failed for project %s", project.id)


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
    from app.services.vision_ocr import run_vision_ocr

    pages = (
        db.query(Page)
        .join(Notebook, Notebook.id == Page.notebook_id)
        .join(Project, Project.id == Notebook.project_id)
        .outerjoin(OcrRun, OcrRun.page_id == Page.id)
        .filter(OcrRun.id.is_(None), Page.status != "split_pending")
        .add_entity(Project)
        .all()
    )

    settings_by_owner: dict[str | None, "object"] = {}
    processed = 0
    for page, project in pages:
        if processed >= VISION_OCR_BATCH_SIZE:
            break
        owner_id = project.credential_owner_id
        if owner_id not in settings_by_owner:
            settings_by_owner[owner_id] = get_settings(owner_id)
        if not settings_by_owner[owner_id].google_vision_enabled:
            continue
        try:
            run_vision_ocr(db, page, owner_id)
            processed += 1
        except Exception:
            log.exception("vision OCR failed for page %s", page.id)


def tick() -> None:
    db = SessionLocal()
    try:
        run_auto_discovery(db)
        poll_batches(db)
        run_batch_auto_submit(db)
        run_vision_ocr_pending(db)
    finally:
        db.close()


def main() -> None:
    log.info("journal worker starting, polling every %ds", POLL_INTERVAL_SECONDS)
    while True:
        tick()
        time.sleep(POLL_INTERVAL_SECONDS)


if __name__ == "__main__":
    main()
