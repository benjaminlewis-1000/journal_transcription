"""Turns a transcription engine's parsed JSON into a reviewable page:
PageText (for stitching/export) + flagged Spans (for the review queue).
Shared by the batch-collection path (app/services/batch_collect.py) and
the CLI-engine submit command (cli/__init__.py's `submit --engine cli`)
so a page produced either way ends up equally complete -- previously
the CLI path only ever wrote the bare Run row and skipped this
entirely, so a CLI-transcribed page never actually showed up properly
in the review UI.
"""
from __future__ import annotations

from sqlalchemy.orm import Session

from app.models import Page, PageText, Run, Span
from app.services.flagging import collect_flags


def attach_transcription(db: Session, page: Page, run: Run, page_json: dict) -> None:
    text = "\n".join(line["text"] for line in page_json.get("lines", []))
    page_text = page.text or PageText(page_id=page.id, run_id=run.id, text="")
    page_text.run_id = run.id
    page_text.text = text
    db.add(page_text)

    for flag in collect_flags(page_json):
        db.add(Span(run_id=run.id, line=flag.line, text=flag.text, alts=flag.alts, reason=flag.reason, source=flag.source, kind=flag.kind, lang=flag.lang))

    page.status = "transcribed"
    # A real success -- clear any retry history from earlier failed
    # attempts (see batch_submit.record_transcription_failure) so a
    # page that eventually succeeds doesn't keep showing a stale error.
    page.transcription_attempts = 0
    page.last_transcription_error = None
