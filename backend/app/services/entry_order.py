"""A notebook's entries in reading order -- the one ordering the reading
screen (`GET .../entries`) and every export use, so they can't disagree
(audit 2026-12-15 #13: the exports sorted by date and put every undated
entry at the end).

Reading order is physical order: each entry sits at its first page's
`seq` in this notebook, and two entries starting on the same page go by
the line each starts on. Never by date -- an undated entry (nothing before
it to infer a date from, or a gap stitch deliberately leaves undated)
belongs exactly where it was written, and `ORDER BY date` puts NULLs last.
"""
from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy.orm import Session

from app.models import Entry, EntryPage, Page
from app.services.notebook_pages import pages_with_seq_for_notebook

NO_PAGES = float("inf")  # an entry whose pages are all gone sorts last


@dataclass
class OrderedEntry:
    entry: Entry
    entry_pages: list[EntryPage]  # by EntryPage.order
    anchor_seq: float  # its first page's seq in this notebook, or NO_PAGES


@dataclass
class NotebookEntries:
    entries: list[OrderedEntry]  # in reading order
    # Every page visible to the notebook, pointed-in pages included (see
    # pages_with_seq_for_notebook). Use `seq_by_id` for a page's position
    # here, never `page.seq`: a pointer page's own seq is its primary
    # notebook's.
    pages_by_id: dict[str, Page]
    seq_by_id: dict[str, int]


def notebook_entries(db: Session, notebook_id: str) -> NotebookEntries:
    pages_with_seq = pages_with_seq_for_notebook(db, notebook_id)
    pages_by_id = {page.id: page for page, _ in pages_with_seq}
    seq_by_id = {page.id: seq for page, seq in pages_with_seq}

    entries = db.query(Entry).filter_by(notebook_id=notebook_id).all()
    pages_of: dict[str, list[EntryPage]] = {entry.id: [] for entry in entries}
    for ep in (
        db.query(EntryPage)
        .join(Entry, Entry.id == EntryPage.entry_id)
        .filter(Entry.notebook_id == notebook_id)
        .order_by(EntryPage.order)
    ):
        pages_of[ep.entry_id].append(ep)

    ordered = []
    keys = {}
    for entry in entries:
        entry_pages = pages_of[entry.id]
        on_pages = [ep for ep in entry_pages if ep.page_id in seq_by_id]
        if on_pages:
            first = min(on_pages, key=lambda ep: seq_by_id[ep.page_id])
            anchor_seq = seq_by_id[first.page_id]
            # None: the entry starts at the top of that page.
            start_line = float("-inf") if first.start_line is None else first.start_line
        else:
            anchor_seq, start_line = NO_PAGES, float("-inf")
        ordered.append(OrderedEntry(entry=entry, entry_pages=entry_pages, anchor_seq=anchor_seq))
        keys[entry.id] = (anchor_seq, start_line)

    ordered.sort(key=lambda oe: keys[oe.entry.id])
    return NotebookEntries(entries=ordered, pages_by_id=pages_by_id, seq_by_id=seq_by_id)
