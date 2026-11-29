"""Stitching: joins pages into dated entries. Manual, re-runnable — always
rebuilds from accepted `page_text` rows and each page's confirmed
`DateMarker`s, so fixing a page's text or a date marker and re-running
just updates the result. Never joins text across notebooks.

Only ever includes pages a human has actually reviewed (status
"reviewed") -- anything else (still "ready"/"submitted", merely machine-
"transcribed" but not yet reviewed, deferred, or stuck on a failed/empty
run) is skipped over, not blocking: the reading only ever shows verified
text, in page order, and a page that's never going to finish (a stuck
batch run, say) no longer silently holds back every later page in the
notebook the way an old contiguous-prefix design used to.

Entry boundaries are line-level, not page-level: a page with no markers
just extends whatever entry was open, same as before `date_header` was
retired. A page with one or more `DateMarker`s splits at each marker's
`line_n` -- the marker's line is the first line of the new entry, so a
single page can close out one entry and open one or more others, as many
times as it has markers (the old "one date per page" assumption doesn't
hold once a date change can land mid-page or recur several times on it).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date

from sqlalchemy.orm import Session

from app.models import Entry, EntryPage, Notebook, Page, PageText
from app.services.pages_review import assemble_paragraph_text, effective_lines


@dataclass
class _OpenEntry:
    date_value: date | None
    date_source: str
    # Each tuple is one page's contribution: (page_id, start_line,
    # end_line, text) -- start_line/end_line are None for a page (or the
    # part of one) this entry covers in full.
    segments: list[tuple[str, float | None, float | None, str]] = field(default_factory=list)


READY_FOR_STITCH = {"reviewed"}


def stitch_notebook(db: Session, notebook: Notebook, dry_run: bool = False) -> list[Entry]:
    pages = (
        db.query(Page)
        .filter_by(notebook_id=notebook.id)
        .order_by(Page.seq)
        .all()
    )

    stitchable = [page for page in pages if page.status in READY_FOR_STITCH]
    pages_by_id = {page.id: page for page in pages}

    # Always rebuilds from scratch: drop this notebook's existing entries
    # before regenerating, so a fixed page, marker, or date just updates
    # the result.
    for old_entry in db.query(Entry).filter_by(notebook_id=notebook.id).all():
        db.query(EntryPage).filter_by(entry_id=old_entry.id).delete()
        db.delete(old_entry)
    db.flush()

    entries: list[Entry] = []
    open_entry: _OpenEntry | None = None

    def flush(entry: _OpenEntry) -> Entry:
        # Assessment-only page-break offsets -- see Entry.page_breaks.
        # One "\n" joins each pair of segments (mirroring the join
        # below), so each break's offset is the running length so far
        # plus that separator; a segment merged mid-sentence into the
        # previous one (see merge_or_append) never shows up as its own
        # tuple here, so it has no recoverable break point either.
        page_breaks = []
        offset = 0
        for i, (page_id, _start, _end, text) in enumerate(entry.segments):
            if i > 0:
                offset += 1
                page = pages_by_id.get(page_id)
                page_breaks.append({"offset": offset, "page_seq": page.seq if page else None})
            offset += len(text)
        row = Entry(
            notebook_id=notebook.id,
            date=entry.date_value,
            date_source=entry.date_source,
            text="\n".join(seg[3] for seg in entry.segments),
            page_breaks=page_breaks,
        )
        db.add(row)
        db.flush()
        for order, (page_id, start_line, end_line, _text) in enumerate(entry.segments):
            db.add(EntryPage(entry_id=row.id, page_id=page_id, order=order, start_line=start_line, end_line=end_line))
        return row

    def open_new(iso: str | None) -> _OpenEntry:
        # date_source always starts "inferred" -- "header" is retired
        # along with page-level date_header; a marker-dated entry is
        # bumped to "manual" by its caller right after this, since every
        # DateMarker is a human-confirmed date by construction.
        return _OpenEntry(
            date_value=date.fromisoformat(iso) if iso else None,
            date_source="inferred",
        )

    def merge_or_append(entry: _OpenEntry, page_id: str, start: float | None, end: float | None, text: str, mid_sentence: bool) -> None:
        if entry.segments and mid_sentence and start is None:
            # Top of this page continues the previous page's unfinished
            # sentence -- joined without a line break, same as before
            # line-level markers existed.
            prev_page_id, prev_start, prev_end, prev_text = entry.segments[-1]
            entry.segments[-1] = (prev_page_id, prev_start, prev_end, prev_text.rstrip() + " " + text.lstrip())
        else:
            entry.segments.append((page_id, start, end, text))

    prev_seq: int | None = None
    for page in stitchable:
        if prev_seq is not None and page.seq != prev_seq + 1 and open_entry is not None:
            # At least one page between the last one actually stitched
            # and this one was skipped (not reviewed, deferred, or stuck
            # -- see `stitchable` above) -- there's no way to know this
            # page's text genuinely continues the previous one's, so
            # don't silently merge them into one entry across whatever's
            # missing. Forces a real entry boundary here instead, even
            # though both sides might still end up sharing the same
            # forward-filled inferred date.
            entries.append(flush(open_entry))
            open_entry = None
        prev_seq = page.seq

        page_text: PageText | None = page.text
        if page_text is None:
            continue
        lines = effective_lines(page)
        markers = sorted(page.date_markers, key=lambda m: m.line_n)
        page_json = _latest_page_json(page)

        if not markers:
            if open_entry is None:
                open_entry = open_new(None)
            merge_or_append(open_entry, page.id, None, None, page_text.text, bool(page_json.get("starts_mid_sentence")))
            continue

        # One or more markers on this page: slice the page's lines at
        # each marker's line_n. Segment 0 (before the first marker)
        # continues whatever entry was already open; each marker after
        # that opens a brand-new entry, closed by the next marker (or
        # left open, for the last one, to possibly continue onto the
        # next page).
        bounds = [None] + [m.line_n for m in markers] + [None]
        for i in range(len(markers) + 1):
            start, end = bounds[i], bounds[i + 1]
            seg_lines = [l for l in lines if (start is None or l["n"] >= start) and (end is None or l["n"] < end)]
            text = assemble_paragraph_text(seg_lines)
            is_last = i == len(markers)

            if i == 0:
                if open_entry is None and not text:
                    continue  # nothing to attach to a prior entry, and no entry open yet to start -- the first marker below starts the real first entry
                if open_entry is None:
                    open_entry = open_new(None)
                if text:
                    merge_or_append(open_entry, page.id, start, end, text, bool(page_json.get("starts_mid_sentence")))
            else:
                marker = markers[i - 1]
                open_entry = open_new(marker.date.isoformat())
                open_entry.date_source = "manual"
                open_entry.segments.append((page.id, start, end, text))

            if not is_last:
                entries.append(flush(open_entry))
                open_entry = None

    if open_entry is not None:
        entries.append(flush(open_entry))

    # Forward-fill: an "inferred" entry (no marker of its own) picks up
    # the most recent manual-dated entry's date, same propagation
    # dates.py's reflow_inferred_dates used to do from the outside --
    # done here instead since entries are rebuilt from scratch on every
    # stitch anyway, in the same page order they're flushed in.
    running_date: date | None = None
    for entry in entries:
        if entry.date_source == "manual":
            running_date = entry.date
        elif entry.date_source == "inferred" and running_date is not None:
            entry.date = running_date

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
