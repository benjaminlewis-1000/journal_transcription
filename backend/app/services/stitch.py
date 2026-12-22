"""Stitching: joins pages into dated entries. Re-runnable — always
rebuilds from accepted `page_text` rows and each page's confirmed
`DateMarker`s, so fixing a page's text or a date marker and re-running
just updates the result. Never joins text across notebooks. Runs on the
reading screen's "Re-stitch" and `cli stitch`, after a reading-screen
edit, and in the background after any review-screen save that leaves a
page reviewed (`restitch_in_background`).

Only ever includes pages a human has actually reviewed (status
"reviewed") -- anything else (still "ready"/"submitted", merely machine-
"transcribed" but not yet reviewed, or stuck on a failed/empty run) is
skipped over, not blocking: the reading only ever shows verified text, in
page order, and a page that's never going to finish (a stuck batch run,
say) no longer silently holds back every later page in the notebook the
way an old contiguous-prefix design used to. Such a skipped page is a
*gap*, though: the entry before it ends there, and no date carries across
it (nothing says the text on either side belongs together).

Deferred pages (covers, doodles -- not journal content, see Page.deferred)
and blank pages are different: they're left out without being a gap, so
an entry carries on across them, date and all. A "full" export puts a
deferred page's image back in at its page position (see export.py).

Entry boundaries are line-level, not page-level: a page with no markers
just extends whatever entry was open, same as before `date_header` was
retired. A page with one or more `DateMarker`s splits at each marker's
`line_n` -- the marker's line is the first line of the new entry, so a
single page can close out one entry and open one or more others, as many
times as it has markers (the old "one date per page" assumption doesn't
hold once a date change can land mid-page or recur several times on it).

Where an entry runs onto the next page, the two are joined the same way
lines are within a page: by the paragraph mark on the next page's first
non-blank line (the mark the review screen shows and edits). "Continues"
joins with a space; "new paragraph" with a paragraph break (a blank line).
This used to follow the transcription's own `starts_mid_sentence` guess,
which a reviewer can't edit and which disagreed with the mark on about 1
page break in 10 (measured 2026-12-21): a line break inside a paragraph,
or two paragraphs glued into one. Blank lines are skipped everywhere.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import date

from sqlalchemy import select
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.orm import Session

from app.models import Entry, EntryPage, Notebook, Page, PagePicture, PageText
from app.services.notebook_pages import pages_with_seq_for_notebook
from app.services.pages_review import assemble_paragraph_text_with_ends, effective_lines, segment_lines

logger = logging.getLogger("journal.stitch")


@dataclass
class _OpenEntry:
    date_value: date | None
    date_source: str
    # Each tuple is one page's contribution: (page_id, start_line,
    # end_line, text, joined_without_break) -- start_line/end_line are
    # None for a page (or the part of one) this entry covers in full.
    # joined_without_break means this page's text carries on the previous
    # segment's paragraph (its first line isn't marked as starting a new
    # one), so it's glued on with a single space, not a paragraph break
    # -- every page still gets its own tuple/EntryPage row
    # and its own page_breaks entry regardless; only how the two texts
    # are visually joined differs. (Previously these got collapsed into
    # the *previous* segment's tuple, silently losing this page's own
    # identity -- confirmed on a real page where that left a reviewed
    # page with no EntryPage at all and no page-break marker even
    # though it was genuinely consecutive with its neighbor.)
    segments: list[tuple[str, float | None, float | None, str, bool]] = field(default_factory=list)
    # Boxed pictures in this entry: (index into segments, offset into that
    # segment's text, picture id, page id) -- see _picture_slots.
    pictures: list[tuple[int, int, str, str]] = field(default_factory=list)
    # True if this entry opened right after a gap (an unreviewed or stuck
    # page sat between it and whatever came before -- not a deferred one,
    # which is skipped without being a gap) --
    # forward-fill (below) must not inherit a date across that gap, same
    # reasoning as not merging their *text* together: there's no way to
    # know this entry's date is really the same as the last confirmed
    # one once something unverified sits in between.
    follows_gap: bool = False


READY_FOR_STITCH = {"reviewed"}


def stitch_notebook(db: Session, notebook: Notebook, dry_run: bool = False) -> list[Entry]:
    # Always rebuilds from scratch: drop this notebook's existing entries
    # before regenerating, so a fixed page, marker, or date just updates
    # the result. Deleting *first* also takes SQLite's write lock before
    # anything is read (a SELECT alone takes none, and a DELETE takes it
    # even when nothing matches). So two stitches of one notebook -- the
    # background re-stitch can run in any of the api's processes -- go one
    # after the other, and the later one reads what's committed by then.
    # Reading first would let a stitch that read older pages finish last
    # and leave stale entries.
    old_entry_ids = select(Entry.id).where(Entry.notebook_id == notebook.id)
    db.query(EntryPage).filter(EntryPage.entry_id.in_(old_entry_ids)).delete()
    db.query(Entry).filter(Entry.notebook_id == notebook.id).delete()

    # Includes pages pointed in from another project (see
    # app/services/notebook_pages.py), not just this notebook's own
    # primary pages -- `seq_by_id` carries each one's position *within
    # this notebook* (a pointer page's own Page.seq reflects its
    # primary notebook's ordering instead, and must never be read here).
    pages_with_seq = pages_with_seq_for_notebook(db, notebook.id)
    pages = [page for page, _ in pages_with_seq]
    seq_by_id = {page.id: seq for page, seq in pages_with_seq}

    # A deferred page is never stitched, even one that was transcribed or
    # reviewed before being deferred -- it isn't journal text.
    stitchable = [page for page in pages if page.status in READY_FOR_STITCH and not page.deferred]
    pages_by_id = {page.id: page for page in pages}
    # Left out without counting as a gap (see the module docstring).
    deferred_seqs = {seq_by_id[page.id] for page in pages if page.deferred}

    entries: list[Entry] = []
    open_entry: _OpenEntry | None = None

    def flush(entry: _OpenEntry) -> Entry:
        # Builds the joined text and assessment-only page-break offsets
        # (see Entry.page_breaks) together, since how a page is joined
        # (joined_without_break) changes both the same way: a page that
        # carries on the paragraph is glued on with a single space after
        # stripping the boundary whitespace; one that starts a new
        # paragraph gets a paragraph break, the same "\n\n" as between
        # paragraphs within a page. The break still lands exactly where
        # the new page's text begins either way.
        text_so_far = entry.segments[0][3] if entry.segments else ""
        page_breaks = []
        starts = [0]  # where each segment's text begins in text_so_far, for its pictures
        for page_id, _start, _end, seg_text, joined in entry.segments[1:]:
            page = pages_by_id.get(page_id)
            page_seq = seq_by_id.get(page_id) if page else None
            if not seg_text.strip():
                # A page with only a boxed picture on it: nothing to join.
                starts.append(len(text_so_far))
                page_breaks.append({"offset": len(text_so_far), "page_seq": page_seq})
                continue
            base = text_so_far.rstrip()
            sep = ("" if not base else " " if joined else "\n\n")
            addition = seg_text.lstrip()
            page_breaks.append({"offset": len(base) + len(sep), "page_seq": page_seq})
            starts.append(len(base) + len(sep))
            text_so_far = base + sep + addition
        pictures = [
            {
                "offset": min(starts[index] + offset, len(text_so_far)),
                "picture_id": picture_id,
                "page_id": page_id,
                "page_seq": seq_by_id.get(page_id),
            }
            for index, offset, picture_id, page_id in entry.pictures
        ]
        pictures.sort(key=lambda picture: picture["offset"])  # stable: same spot keeps reading order

        row = Entry(
            notebook_id=notebook.id,
            date=entry.date_value,
            date_source=entry.date_source,
            text=text_so_far,
            page_breaks=page_breaks,
            pictures=pictures,
        )
        db.add(row)
        db.flush()
        for order, (page_id, start_line, end_line, _text, _joined) in enumerate(entry.segments):
            db.add(EntryPage(entry_id=row.id, page_id=page_id, order=order, start_line=start_line, end_line=end_line))
        # Transient, not a mapped column -- read back by the forward-
        # fill pass below, never persisted.
        row._follows_gap = entry.follows_gap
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

    def merge_or_append(entry: _OpenEntry, page_id: str, start: float | None, end: float | None, text: str, continues: bool) -> None:
        # Always its own segment (and later its own EntryPage row/page-
        # break) -- `joined` (continues here) only changes how flush()
        # joins this page's text to the previous segment's, not whether
        # this page gets tracked at all.
        joined = bool(entry.segments and continues and start is None)
        entry.segments.append((page_id, start, end, text, joined))

    prev_seq: int | None = None
    gap_pending = False
    for page in stitchable:
        seq = seq_by_id[page.id]
        if prev_seq is not None and any(s not in deferred_seqs for s in range(prev_seq + 1, seq)):
            # At least one page between the last one actually stitched
            # and this one was skipped (not reviewed, or stuck -- see
            # `stitchable` above; deferred pages don't count) -- there's
            # no way to know this page's text (or date) genuinely
            # continues the previous one's, so don't silently merge them
            # into one entry across whatever's missing, and don't
            # forward-fill a date across it either (see
            # `gap_pending`/`follows_gap` below).
            if open_entry is not None:
                entries.append(flush(open_entry))
                open_entry = None
            gap_pending = True
        prev_seq = seq

        page_text: PageText | None = page.text
        if page_text is None:
            continue
        # A blank page (an inside cover, a skipped page) contributes
        # nothing: it doesn't open an entry of its own -- confirmed live,
        # Journal 1's blank inside cover became an empty, undated first
        # entry -- or add an empty segment to the open one. It isn't a gap
        # either (prev_seq is already updated above), so the entry before
        # it can carry on after it, date and all.
        if not page_text.text.strip() and not page.pictures:
            continue
        lines = effective_lines(page)
        markers = sorted(page.date_markers, key=lambda m: m.line_n)
        slots = _picture_slots(page, lines)

        if not markers:
            if open_entry is None:
                open_entry = open_new(None)
                open_entry.follows_gap = gap_pending
                gap_pending = False
            text, ends = assemble_paragraph_text_with_ends(lines)
            merge_or_append(open_entry, page.id, None, None, text, _continues_paragraph(lines))
            _attach_pictures(open_entry, page, lines, lines, ends, slots)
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
            seg_lines = segment_lines(lines, start, end)
            text, ends = assemble_paragraph_text_with_ends(seg_lines)
            is_last = i == len(markers)

            if i == 0:
                if open_entry is None and not text:
                    continue  # nothing to attach to a prior entry, and no entry open yet to start -- the first marker below starts the real first entry
                if open_entry is None:
                    open_entry = open_new(None)
                    open_entry.follows_gap = gap_pending
                    gap_pending = False
                if text:
                    merge_or_append(open_entry, page.id, start, end, text, _continues_paragraph(seg_lines))
                    _attach_pictures(open_entry, page, lines, seg_lines, ends, slots)
            else:
                marker = markers[i - 1]
                open_entry = open_new(marker.date.isoformat())
                open_entry.date_source = "manual"
                gap_pending = False  # has a real date of its own -- nothing left to withhold
                open_entry.segments.append((page.id, start, end, text, False))
                _attach_pictures(open_entry, page, lines, seg_lines, ends, slots)

            if not is_last:
                entries.append(flush(open_entry))
                open_entry = None

    if open_entry is not None:
        entries.append(flush(open_entry))

    # Forward-fill: an "inferred" entry (no marker of its own) picks up
    # the most recent manual-dated entry's date -- done here, as part of
    # the rebuild, since entries are rebuilt from scratch on every
    # stitch anyway, in the same page order they're flushed in.
    #
    # Stops cold at a gap (see `follows_gap`): confirmed on a real page
    # -- an entry that opened right after an unreviewed page got
    # forward-filled the previous entry's date anyway, even though its
    # own content (fireworks, "including 4th of July") made it obvious
    # that guess was wrong. Once a gap breaks the chain, nothing further
    # inherits a date until the next real marker -- there's no good date
    # for those entries, so they stay undated rather than guessing.
    running_date: date | None = None
    for entry in entries:
        if getattr(entry, "_follows_gap", False):
            running_date = None
        if entry.date_source == "manual":
            running_date = entry.date
        elif entry.date_source == "inferred" and running_date is not None:
            entry.date = running_date

    if dry_run:
        db.rollback()
    else:
        db.commit()
    return entries


def restitch_in_background(bind: Engine | Connection, notebook_ids: list[str]) -> None:
    """Re-stitches these notebooks in a session of its own, for running
    after a response has gone out (FastAPI `BackgroundTasks`), so a
    review-screen save doesn't wait about a quarter second for it. `bind`
    is the request session's (`db.get_bind()`), so tests stitch their own
    database. A failure is logged, not raised: the page's save already
    succeeded, the next save re-stitches again, and "Re-stitch" still
    works."""
    with Session(bind, autoflush=False) as db:
        for notebook_id in notebook_ids:
            try:
                notebook = db.get(Notebook, notebook_id)
                if notebook is not None:
                    stitch_notebook(db, notebook)
            except Exception:
                db.rollback()
                logger.exception("re-stitching notebook %s after a review failed", notebook_id)


def _picture_slots(page: Page, lines: list[dict]) -> list[tuple[float | None, PagePicture]]:
    """Each box drawn on the page (models.PagePicture) with the `n` of the
    line it goes right after: the last line the box takes in -- one whose
    middle is above the box's bottom edge, so a box that just clips the top
    of the next line doesn't pull the picture past that line. It's added
    alongside the lines, never instead of them.

    Worked out as "right before the first line known to be (mostly) below
    the box", which comes to the same thing when every line's position is
    known, and still lands in the right place, or close, when some aren't
    (see _line_tops). None: the box sits above every line, so it goes before
    the page's first line. No line known below it: after the last line."""
    if not page.pictures:
        return []
    nonblank = [line for line in lines if line["text"].strip()]
    tops = _line_tops(page, nonblank)
    gaps = sorted(b - a for a, b in zip(sorted(tops.values()), sorted(tops.values())[1:]) if b > a)
    half_line = gaps[len(gaps) // 2] / 2 if gaps else 0.0
    order = {line["n"]: i for i, line in enumerate(lines)}
    slots = []
    for picture in page.pictures:
        slot = nonblank[-1]["n"] if nonblank else None
        for i, line in enumerate(nonblank):
            top = tops.get(line["n"])
            if top is not None and top + half_line >= picture.y1:
                slot = nonblank[i - 1]["n"] if i > 0 else None
                break
        slots.append((slot, picture))
    slots.sort(key=lambda pair: (-1 if pair[0] is None else order[pair[0]], pair[1].y0))
    return slots


def _line_tops(page: Page, nonblank: list[dict]) -> dict[float, float]:
    """Where each line starts on the page picture (its top), by `n`, for the
    lines that can be placed. From the review cache's saved line positions,
    matched by number as a number ("11" and 11.0 are the same line -- they
    weren't, before 2026-12-21, which put every picture at the end of its
    page). A line with no saved position -- a reading-screen edit re-splits
    a page's lines -- is looked for by its first words among Vision OCR's."""
    run = next((r for r in page.runs if page.text is not None and r.id == page.text.run_id), None)
    saved = {float(k): y for k, y in ((run.line_anchors or {}) if run is not None else {}).items() if y is not None}
    tops = {line["n"]: saved[float(line["n"])] for line in nonblank if float(line["n"]) in saved}
    missing = [line for line in nonblank if line["n"] not in tops]
    if not missing:
        return tops
    from app.models import OcrRun
    from app.services.ocr_align import cluster_rows, locate_phrase
    from app.services.pages_review import _ocr_words

    ocr = next(iter(sorted(page.ocr_runs, key=lambda r: r.created_at, reverse=True)), None)
    words = _ocr_words(ocr) if isinstance(ocr, OcrRun) else []
    if not words:
        return tops
    rows = cluster_rows(words, expected_rows=len(saved) or None)
    words = [w for row in rows for w in row.words] or words
    for line in missing:
        first_words = " ".join(line["text"].split()[:6])
        candidates = locate_phrase("", first_words, "", words)
        if candidates:
            best = min(candidates, key=lambda c: c.normalized_cost)
            if best.bbox and "y0" in best.bbox:
                tops[line["n"]] = best.bbox["y0"]
    return tops


def _attach_pictures(entry: _OpenEntry, page: Page, page_lines: list[dict], seg_lines: list[dict], ends: dict, slots: list) -> None:
    """Records the pictures that go in the segment just added to `entry`
    (`seg_lines` of the page, whose text has line ends `ends`). A picture
    before the page's first line goes with the segment holding that line."""
    first = next((line["n"] for line in page_lines if line["text"].strip()), None)
    seg_ns = {line["n"] for line in seg_lines}
    index = len(entry.segments) - 1
    for slot, picture in slots:
        if slot is None:
            if first is None or first in seg_ns:  # a page with no text at all: its one segment
                entry.pictures.append((index, 0, picture.id, page.id))
        elif slot in seg_ns:
            entry.pictures.append((index, ends[slot], picture.id, page.id))


def _continues_paragraph(lines: list[dict]) -> bool:
    """Whether these lines carry on the paragraph before them: their first
    non-blank line isn't marked as starting a new paragraph (see the module
    docstring)."""
    first = next((line for line in lines if line["text"].strip()), None)
    return first is not None and not first.get("new_paragraph")
