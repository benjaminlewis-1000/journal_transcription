"""Pulls finished Batch API results into `runs`/`page_text` -- shared by
the manual `/collect` route and the worker's auto-collect tick (see
worker.py's poll_batches), so a batch ending doesn't require someone to
remember to trigger collection by hand.
"""
from __future__ import annotations

from sqlalchemy.orm import Session

from app.models import Batch, Page, PageText, Project, Run, Span
from app.services.flagging import collect_flags
from app.services.transcribe import BatchEngine


def collect_batch_results(db: Session, batch: Batch) -> dict:
    """Safe to call repeatedly -- a batch not yet `ended` is a no-op, and
    an already-`collected` batch has no `submitted` pages left to touch.
    An individual request that came back `errored`/`expired` (not
    `succeeded`) resets its page to "ready" rather than leaving it
    stuck -- not billed, so it's picked up by the next batch submission
    automatically, no separate retry logic needed.
    """
    project = db.get(Project, batch.project_id)
    engine = BatchEngine(project.credential_owner_id if project else None)
    status = engine.poll(batch.api_batch_id)
    if status != "ended":
        return {"status": status, "collected": 0}

    results = engine.collect(batch.api_batch_id)
    collected = 0
    for entry in results:
        page_id = entry["custom_id"]
        run = db.query(Run).filter_by(page_id=page_id, batch_id=batch.id).one_or_none()
        if run is None:
            continue
        result = entry["result"]
        if result.get("type") != "succeeded":
            page = db.get(Page, page_id)
            page.status = "ready"  # errored/expired, not billed -> retry
            continue

        page_json = result["message"]["content"]  # parsed JSON per the transcription prompt
        run.raw_json = page_json
        run.tokens_in = result["message"].get("usage", {}).get("input_tokens")
        run.tokens_out = result["message"].get("usage", {}).get("output_tokens")

        page = db.get(Page, page_id)
        page_text = page.text or PageText(page_id=page.id, run_id=run.id, text="")
        page_text.run_id = run.id
        page_text.text = "\n".join(line["text"] for line in page_json.get("lines", []))
        db.add(page_text)

        for flag in collect_flags(page_json):
            db.add(Span(run_id=run.id, line=flag.line, text=flag.text, alts=flag.alts, reason=flag.reason, source=flag.source))

        page.status = "transcribed"
        collected += 1

    batch.status = "collected"
    db.commit()
    return {"status": status, "collected": collected}
