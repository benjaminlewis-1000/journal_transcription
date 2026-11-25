"""Central "should we submit ready pages right now" logic -- the batches
router, the CLI's `submit` command, and the worker's auto-submit tick
all call this one function, so the gate (transcription_enabled), the
size threshold (batch_min_pages), and the time-based override live in
exactly one place instead of being duplicated three ways.
"""
from __future__ import annotations

from datetime import datetime, timedelta

from sqlalchemy.orm import Session

from app.config import get_settings
from app.models import Batch, Page, Project, Run, Scan
from app.services.transcribe import (
    BatchEngine,
    PageInput,
    require_transcription_enabled,
    split_into_batches,
)

# A ready page waiting this long gets submitted regardless of
# batch_min_pages -- a small/slow project shouldn't hold its pages
# forever just because it never reaches the efficient-batch-size
# threshold on its own.
MAX_HOLD_HOURS = 24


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

    Submits immediately if: `force` is set, there are at least
    `batch_min_pages` ready pages, or the oldest ready page has been
    waiting more than MAX_HOLD_HOURS. Otherwise holds (returns without
    submitting) and says so in the response.

    A `ready` page whose scan hasn't been human_reviewed is never
    included here, `force` included -- transcription_enabled gates
    whether the API is used at all, not which specific pages are
    trustworthy enough to spend it on; those are two different
    questions and only a human reviewing the actual scan answers the
    second one. See Scan.human_reviewed.
    """
    settings = get_settings(project.credential_owner_id)
    require_transcription_enabled(project.credential_owner_id)
    model = model or settings.journal_default_model

    query = (
        db.query(Page)
        .join(Scan, Page.scan_id == Scan.id)
        .filter(Page.notebook.has(project_id=project.id), Page.status == "ready", Scan.human_reviewed.is_(True))
    )
    if notebook_id:
        query = query.filter(Page.notebook_id == notebook_id)
    pages = query.order_by(Page.created_at.asc()).all()
    if not pages:
        return {"batches": [], "pages": 0}

    oldest_age = datetime.utcnow() - pages[0].created_at
    aged_past_hold = oldest_age >= timedelta(hours=MAX_HOLD_HOURS)
    below_threshold = len(pages) < settings.batch_min_pages

    if below_threshold and not force and not aged_past_hold:
        return {"batches": [], "pages": len(pages), "held": True, "min_pages": settings.batch_min_pages}

    page_inputs = [PageInput(page_id=p.id, image_path=p.image_path, languages=project.languages) for p in pages]
    chunks = split_into_batches(page_inputs, model)

    engine = BatchEngine(project.credential_owner_id)
    created = []
    for chunk in chunks:
        api_batch_id = engine.submit(chunk, model)
        batch = Batch(project_id=project.id, api_batch_id=api_batch_id, model=model, status="submitted")
        db.add(batch)
        db.flush()
        for page_input in chunk:
            page = db.get(Page, page_input.page_id)
            page.status = "submitted"
            db.add(Run(page_id=page.id, batch_id=batch.id, engine="batch", model=model, raw_json={}))
        created.append(batch.id)

    db.commit()
    return {
        "batches": created,
        "pages": len(pages),
        "auto_aged": aged_past_hold and below_threshold and not force,
    }
