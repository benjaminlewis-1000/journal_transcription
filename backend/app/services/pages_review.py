"""Assembles everything the transcription review screen needs for one
page: per-line text (with paragraph breaks), each open flag resolved to
an image bounding box when Vision OCR found one confidently enough
(see app/services/ocr_align.py), and a rough vertical anchor for every
line so the UI can place a line near where it actually sits on the
page image.
"""
from __future__ import annotations

from sqlalchemy.orm import Session

from app.models import OcrRun, Page
from app.services.ocr_align import OcrWordLike, locate_line, locate_phrase


def _context_for_flag(lines: list[dict], flag_line: int, phrase: str) -> tuple[str, str]:
    """A few words of real text immediately before/after `phrase` within
    its own line, spilling into the previous/next line if `phrase` sits
    at a line boundary.
    """
    by_n = {line["n"]: line["text"] for line in lines}
    line_text = by_n.get(flag_line, "")
    idx = line_text.find(phrase)
    if idx == -1:
        # The model's flagged "text" didn't appear verbatim in its own
        # line (e.g. punctuation normalized differently) -- no local
        # context to anchor on; the match below will simply fail its
        # confidence check rather than use a wrong one.
        return "", ""

    before = line_text[:idx]
    after = line_text[idx + len(phrase):]
    if not before.strip() and (flag_line - 1) in by_n:
        before = by_n[flag_line - 1] + " " + before
    if not after.strip() and (flag_line + 1) in by_n:
        after = after + " " + by_n[flag_line + 1]
    return before, after


def _ocr_words(db: Session, page: Page) -> list[OcrWordLike]:
    ocr_run = db.query(OcrRun).filter_by(page_id=page.id).order_by(OcrRun.created_at.desc()).first()
    if ocr_run is None:
        return []
    return [OcrWordLike(text=w.text, bbox=w.bbox) for w in ocr_run.words]


def _interpolate(anchors: list[float | None]) -> None:
    """Fills in None entries in place by linear interpolation between
    their nearest positioned neighbors. A leading/trailing gap (no
    positioned neighbor on one side) copies the nearest known value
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


def build_review_detail(db: Session, page: Page) -> dict:
    accepted_run = next((r for r in page.runs if page.text and r.id == page.text.run_id), None)
    spans = accepted_run.spans if accepted_run else []
    raw_lines = accepted_run.raw_json.get("lines", []) if accepted_run else []

    ocr_words = _ocr_words(db, page)

    flags = []
    for s in spans:
        bbox = s.bbox
        if bbox is None and ocr_words:
            before, after = _context_for_flag(raw_lines, s.line, s.text)
            bbox = locate_phrase(before, s.text, after, ocr_words)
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
            }
        )

    anchors: list[float | None] = []
    for line in raw_lines:
        bbox = locate_line(line["text"], ocr_words) if ocr_words else None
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
