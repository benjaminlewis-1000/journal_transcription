"""The words just before and just after a page, for the review screen to
show as read-only context above its first line and below its last: is
the first line carrying on the previous page's sentence, or starting a
new paragraph? (Since 2026-12-21 that paragraph mark decides how stitch
joins the two pages.)

A neighbour is the nearest page in the same notebook that isn't deferred
or blank -- the pages stitch itself would join this one to. What's shown
is its last (or first) CONTEXT_WORDS words, across lines if need be (one
line can be a lone "When" or a page number): from its reviewed or
transcribed text when there is some, else a rough reading from Vision
OCR's words, else nothing ("not transcribed yet").
"""
from __future__ import annotations

import statistics

from sqlalchemy.orm import Session

from app.models import OcrRun, Page, PageText
from app.services.ocr_align import unpack_box
from app.services.pages_review import effective_lines

CONTEXT_WORDS = 10
# How many pages to look past (deferred or blank ones) for a neighbour.
_LOOK_AHEAD = 10


def page_neighbors(db: Session, page: Page) -> dict:
    siblings = db.query(Page).filter(Page.notebook_id == page.notebook_id, Page.deferred.is_(False))
    before = siblings.filter(Page.seq < page.seq).order_by(Page.seq.desc()).limit(_LOOK_AHEAD).all()
    after = siblings.filter(Page.seq > page.seq).order_by(Page.seq.asc()).limit(_LOOK_AHEAD).all()
    return {"previous": _first_neighbor(db, before, at_end=True), "next": _first_neighbor(db, after, at_end=False)}


def _first_neighbor(db: Session, candidates: list[Page], at_end: bool) -> dict | None:
    for candidate in candidates:
        found = _edge_words(db, candidate, at_end)
        if found is not None:
            return found
    return None


def _edge_words(db: Session, page: Page, at_end: bool) -> dict | None:
    """The page's last (or first) CONTEXT_WORDS words, or None for a blank
    page, which is skipped like stitch skips it. `cut` says there's more
    of the page beyond them."""
    if db.get(PageText, page.id) is not None:
        words = " ".join(line["text"] for line in effective_lines(page)).split()
        more_beyond = False
        source = "reviewed" if page.status == "reviewed" else "transcribed"
    else:
        ocr = db.query(OcrRun).filter_by(page_id=page.id).order_by(OcrRun.created_at.desc()).first()
        if ocr is None:
            return {"page_seq": page.seq, "text": None, "cut": False, "source": "none"}
        words, more_beyond = _ocr_words_near_edge(ocr.words or [], at_end)
        source = "ocr"
    if not words:
        return None
    shown = words[-CONTEXT_WORDS:] if at_end else words[:CONTEXT_WORDS]
    return {"page_seq": page.seq, "text": " ".join(shown), "cut": more_beyond or len(words) > len(shown), "source": source}


def _ocr_words_near_edge(words: list[dict], at_end: bool) -> tuple[list[str], bool]:
    """Vision's words from the bottom (or top) of the page in reading order,
    enough rows of them to make CONTEXT_WORDS. Rows are peeled off one at a
    time from the edge -- the words whose middle sits within about half a
    word's height of the lowest (highest) one left -- rather than grouping
    the whole page into rows, which can merge rows on a dense page. Rough,
    and labelled as such."""
    placed = []
    for word in words:
        text = (word.get("word") or "").strip()
        vertices = unpack_box(word.get("box") or []).get("vertices", [])
        if text and vertices:
            xs, ys = [v["x"] for v in vertices], [v["y"] for v in vertices]
            placed.append(((min(ys) + max(ys)) / 2, (min(xs) + max(xs)) / 2, max(ys) - min(ys), text))
    if not placed:
        return [], False
    word_height = statistics.median(height for _, _, height, _ in placed) or 1
    rows: list[list[str]] = []
    count = 0
    while placed and count < CONTEXT_WORDS + 1:
        edge = max(y for y, _, _, _ in placed) if at_end else min(y for y, _, _, _ in placed)
        in_row = [p for p in placed if abs(p[0] - edge) <= 0.6 * word_height]
        placed = [p for p in placed if abs(p[0] - edge) > 0.6 * word_height]
        rows.append([text for _, _, _, text in sorted(in_row, key=lambda p: p[1])])
        count += len(in_row)
    if at_end:
        rows.reverse()  # peeled bottom-up; read top-down
    return [text for row in rows for text in row], bool(placed)
