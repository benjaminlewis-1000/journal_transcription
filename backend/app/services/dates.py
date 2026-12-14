"""Entry dating: `header` (read from the page), `inferred` (undated pages
inherit the date of the entry they continue), `manual` (set by a human,
never overwritten). Fixing a header date re-flows the inferred dates that
follow it, up to the next header or manual date.
"""
from __future__ import annotations

from datetime import date

from sqlalchemy.orm import Session

from app.models import Entry, EntryPage
from app.services.notebook_pages import pages_with_seq_for_notebook


def reflow_inferred_dates(db: Session, notebook_id: str) -> None:
    """Walks a notebook's entries in page order (by each entry's earliest
    page seq *within this notebook* -- see pages_with_seq_for_notebook,
    which also covers pages pointed in from another project) and
    re-propagates `inferred` dates forward from the most recent `header`
    or `manual` date. Call this after any header-date edit, per the rule
    that fixing a header date re-flows the inferred dates that follow it.
    """
    seq_by_page_id = {page.id: seq for page, seq in pages_with_seq_for_notebook(db, notebook_id)}
    entries = db.query(Entry).filter_by(notebook_id=notebook_id).all()
    entry_pages = db.query(EntryPage).filter(EntryPage.entry_id.in_([e.id for e in entries])).all()
    min_seq_by_entry: dict[str, float] = {}
    for ep in entry_pages:
        if ep.page_id not in seq_by_page_id:
            continue
        seq = seq_by_page_id[ep.page_id]
        if seq < min_seq_by_entry.get(ep.entry_id, float("inf")):
            min_seq_by_entry[ep.entry_id] = seq
    entries.sort(key=lambda e: min_seq_by_entry.get(e.id, float("inf")))

    running_date: date | None = None
    for entry in entries:
        if entry.date_source in ("header", "manual"):
            running_date = entry.date
            continue
        if entry.date_source == "inferred" and running_date is not None:
            entry.date = running_date
    db.commit()
