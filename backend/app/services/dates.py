"""Entry dating: `header` (read from the page), `inferred` (undated pages
inherit the date of the entry they continue), `manual` (set by a human,
never overwritten). Fixing a header date re-flows the inferred dates that
follow it, up to the next header or manual date.
"""
from __future__ import annotations

from datetime import date

from sqlalchemy import func
from sqlalchemy.orm import Session

from app.models import Entry, EntryPage, Page


def reflow_inferred_dates(db: Session, notebook_id: str) -> None:
    """Walks a notebook's entries in page order (by each entry's earliest
    page `seq`) and re-propagates `inferred` dates forward from the most
    recent `header` or `manual` date. Call this after any header-date edit,
    per the rule that fixing a header date re-flows the inferred dates
    that follow it.
    """
    entries = (
        db.query(Entry)
        .filter_by(notebook_id=notebook_id)
        .join(EntryPage, EntryPage.entry_id == Entry.id)
        .join(Page, Page.id == EntryPage.page_id)
        .group_by(Entry.id)
        .order_by(func.min(Page.seq))
        .all()
    )

    running_date: date | None = None
    for entry in entries:
        if entry.date_source in ("header", "manual"):
            running_date = entry.date
            continue
        if entry.date_source == "inferred" and running_date is not None:
            entry.date = running_date
    db.commit()
