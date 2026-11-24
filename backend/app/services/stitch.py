"""Stitching: joins pages into dated entries. Manual, re-runnable — always
rebuilds from accepted `page_text` rows, so fixing a page or date and
re-running just updates the result. Never joins text across notebooks.
Runs only over a contiguous range of finished pages: if an earlier page is
still pending, stitching stops before it and resumes once that page is done.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date

from sqlalchemy.orm import Session

from app.models import Entry, EntryPage, Notebook, Page, PageText


@dataclass
class _OpenEntry:
    date_value: date | None
    date_source: str
    page_ids: list[str] = field(default_factory=list)
    text_parts: list[str] = field(default_factory=list)


READY_FOR_STITCH = {"transcribed", "reviewed"}


def stitch_notebook(db: Session, notebook: Notebook, dry_run: bool = False) -> list[Entry]:
    pages = (
        db.query(Page)
        .filter_by(notebook_id=notebook.id)
        .order_by(Page.seq)
        .all()
    )

    contiguous: list[Page] = []
    for page in pages:
        if page.status not in READY_FOR_STITCH:
            break  # stop at the first unfinished page; resume once it's done
        contiguous.append(page)

    # Always rebuilds from scratch: drop this notebook's existing entries
    # before regenerating, so a fixed page or date just updates the result.
    for old_entry in db.query(Entry).filter_by(notebook_id=notebook.id).all():
        db.query(EntryPage).filter_by(entry_id=old_entry.id).delete()
        db.delete(old_entry)
    db.flush()

    entries: list[Entry] = []
    open_entry: _OpenEntry | None = None

    def flush(entry: _OpenEntry) -> Entry:
        row = Entry(
            notebook_id=notebook.id,
            date=entry.date_value,
            date_source=entry.date_source,
            text="\n".join(entry.text_parts),
        )
        db.add(row)
        db.flush()
        for order, page_id in enumerate(entry.page_ids):
            db.add(EntryPage(entry_id=row.id, page_id=page_id, order=order))
        return row

    for page in contiguous:
        page_text: PageText | None = page.text
        if page_text is None:
            continue
        page_json = _latest_page_json(page)
        header = page_json.get("date_header") or {}
        starts_new_entry = bool(header.get("iso") or header.get("raw")) or open_entry is None

        if starts_new_entry:
            if open_entry is not None:
                entries.append(flush(open_entry))
            iso = header.get("iso")
            open_entry = _OpenEntry(
                date_value=date.fromisoformat(iso) if iso else None,
                date_source="header" if iso else "inferred",
            )

        text = page_text.text
        if open_entry.text_parts and page_json.get("starts_mid_sentence"):
            # join without a line break: previous page's sentence continues here
            open_entry.text_parts[-1] = open_entry.text_parts[-1].rstrip() + " " + text.lstrip()
        else:
            open_entry.text_parts.append(text)
        open_entry.page_ids.append(page.id)

    if open_entry is not None:
        entries.append(flush(open_entry))

    if dry_run:
        db.rollback()
    else:
        db.commit()
    return entries


def _latest_page_json(page: Page) -> dict:
    """The run backing the accepted page_text, or {} if somehow missing."""
    if page.text is None:
        return {}
    for run in page.runs:
        if run.id == page.text.run_id:
            return run.raw_json
    return {}
