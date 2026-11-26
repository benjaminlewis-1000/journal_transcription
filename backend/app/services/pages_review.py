"""Assembles everything the transcription review screen needs for one
page: per-line text (with paragraph breaks), each open flag resolved to
an image bounding box, and a vertical anchor for every line so the UI
can place a line near where it actually sits on the page image.

Two independent signals locate things on the image (see
app/services/ocr_align.py for the full rationale): a text match against
Vision's OCR words, and a content-blind estimate from how far into the
transcript's own word sequence something sits. Neither is used as a
strict fallback for the other -- `consistent_with_estimate` cross-checks
a text match against the estimate, and prefers the estimate over a text
match that landed somewhere the word-count signal says is implausible
(most likely the wrong occurrence of a short/common word), rather than
trusting a plausible-looking match that disagrees with it.
"""
from __future__ import annotations

from sqlalchemy.orm import Session

from app.models import OcrRun, Page
from app.services.ocr_align import (
    OcrWordLike,
    consistent_with_estimate,
    estimate_bbox_by_word_index,
    locate_line,
    locate_phrase,
)


def _context_for_flag(lines: list[dict], flag_line: int, phrase: str) -> tuple[str, str, int | None]:
    """A few words of real text immediately before/after `phrase` within
    its own line, spilling into the previous/next line if `phrase` sits
    at a line boundary -- plus how many words into its own line `phrase`
    starts (for the word-count position estimate), or None if `phrase`
    isn't found verbatim in its own line at all.
    """
    by_n = {line["n"]: line["text"] for line in lines}
    line_text = by_n.get(flag_line, "")
    idx = line_text.find(phrase)
    if idx == -1:
        # The model's flagged "text" didn't appear verbatim in its own
        # line (e.g. punctuation normalized differently, or the model's
        # own flag text disagreeing with its own line text) -- no local
        # context to anchor the text match on, and no in-line word
        # offset for the position estimate either.
        return "", "", None

    before = line_text[:idx]
    after = line_text[idx + len(phrase):]
    words_before_in_line = len(before.split())
    if not before.strip() and (flag_line - 1) in by_n:
        before = by_n[flag_line - 1] + " " + before
    if not after.strip() and (flag_line + 1) in by_n:
        after = after + " " + by_n[flag_line + 1]
    return before, after, words_before_in_line


def _ocr_words(db: Session, page: Page) -> list[OcrWordLike]:
    ocr_run = db.query(OcrRun).filter_by(page_id=page.id).order_by(OcrRun.created_at.desc()).first()
    if ocr_run is None:
        return []
    return [OcrWordLike(text=w.text, bbox=w.bbox) for w in ocr_run.words]


def _line_word_counts(raw_lines: list[dict]) -> tuple[dict[int, int], dict[int, int], int]:
    """Per-line transcript word counts, each line's cumulative word
    count before it, and the page's total word count -- computed once
    per page for the word-count position estimate, keyed by line number
    (`n`) rather than list index since line numbers are the only thing
    callers elsewhere key on.
    """
    counts = {line["n"]: len(line["text"].split()) for line in raw_lines}
    cumulative: dict[int, int] = {}
    running = 0
    for line in raw_lines:
        cumulative[line["n"]] = running
        running += counts[line["n"]]
    return counts, cumulative, running


def _interpolate(anchors: list[float | None]) -> None:
    """Last-resort gap filler for the rare case neither signal placed a
    line at all (e.g. the page has zero OCR words). Fills `None` entries
    in place by linear interpolation between their nearest positioned
    neighbors; a leading/trailing gap copies the nearest known value
    rather than extrapolating past it.
    """
    known = [(i, v) for i, v in enumerate(anchors) if v is not None]
    if not known:
        return
    for i in range(len(anchors)):
        if anchors[i] is not None:
            continue
        before = [k for k in known if k[0] < i]
        after = [k for k in known if k[0] > i]
        if before and after:
            bi, bv = before[-1]
            ai, av = after[0]
            anchors[i] = bv + (av - bv) * (i - bi) / (ai - bi)
        elif before:
            anchors[i] = before[-1][1]
        elif after:
            anchors[i] = after[0][1]


def assemble_paragraph_text(lines: list[dict]) -> str:
    """Turns edited per-line text back into the flowing, paragraph-broken
    text that `page_text.text` actually stores (and that downstream
    export/stitching consumes) -- lines within a paragraph are joined
    with a space, a new paragraph (new_paragraph=True) starts after a
    blank line. The model's own per-line breaks are a transcription
    convenience, not meaningful prose structure, so they don't survive
    into the saved text on their own.
    """
    paragraphs: list[list[str]] = []
    for line in lines:
        text = line["text"].strip()
        if not text:
            continue
        if line.get("new_paragraph") or not paragraphs:
            paragraphs.append([text])
        else:
            paragraphs[-1].append(text)
    return "\n\n".join(" ".join(p) for p in paragraphs)


def _best_bbox(exact: dict | None, approx: dict | None, ocr_words: list[OcrWordLike]) -> tuple[dict | None, bool]:
    """Combines the two signals: prefer the text match only when it
    agrees with the content-blind estimate closely enough to trust;
    otherwise prefer the estimate (if one exists) over nothing. Returns
    (bbox, is_approx) so callers/the UI can tell the two apart.
    """
    if exact is not None and consistent_with_estimate(exact, approx, ocr_words):
        return exact, False
    if approx is not None:
        return approx, True
    return None, False


def build_review_detail(db: Session, page: Page) -> dict:
    accepted_run = next((r for r in page.runs if page.text and r.id == page.text.run_id), None)
    spans = accepted_run.spans if accepted_run else []
    raw_lines = accepted_run.raw_json.get("lines", []) if accepted_run else []

    ocr_words = _ocr_words(db, page)
    _counts, cumulative_before, total_words = _line_word_counts(raw_lines)

    flags = []
    for s in spans:
        bbox, bbox_approx = s.bbox, False
        if bbox is None and ocr_words:
            before, after, words_before_in_line = _context_for_flag(raw_lines, s.line, s.text)
            exact = locate_phrase(before, s.text, after, ocr_words)
            start_word_index = cumulative_before.get(s.line, 0) + (words_before_in_line or 0)
            approx = estimate_bbox_by_word_index(start_word_index, len(s.text.split()), total_words, ocr_words)
            bbox, bbox_approx = _best_bbox(exact, approx, ocr_words)
        flags.append(
            {
                "id": s.id,
                "line": s.line,
                "text": s.text,
                "alts": s.alts,
                "reason": s.reason,
                "status": s.review_status,
                "kind": s.kind,
                "bbox": bbox,
                "bbox_approx": bbox_approx,
            }
        )

    anchors: list[float | None] = []
    for line in raw_lines:
        exact = locate_line(line["text"], ocr_words) if ocr_words else None
        approx = estimate_bbox_by_word_index(cumulative_before[line["n"]], _counts[line["n"]], total_words, ocr_words)
        bbox, _ = _best_bbox(exact, approx, ocr_words)
        anchors.append((bbox["y0"] + bbox["y1"]) / 2 if bbox else None)
    _interpolate(anchors)

    lines = [
        {"n": line["n"], "text": line["text"], "new_paragraph": line.get("new_paragraph", False), "y": anchors[i]}
        for i, line in enumerate(raw_lines)
    ]

    return {
        "page_id": page.id,
        "image_path": page.image_path,
        "status": page.status,
        "lines": lines,
        "flags": flags,
        "model": accepted_run.model if accepted_run else None,
        "engine": accepted_run.engine if accepted_run else None,
    }
