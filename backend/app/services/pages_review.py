"""Assembles everything the transcription review screen needs for one
page: per-line text (with paragraph breaks), each open flag resolved to
an image bounding box, and a vertical anchor for every line so the UI
can place a line near where it actually sits on the page image.

Two independent signals locate things on the image (see
app/services/ocr_align.py for the full rationale): text matching against
Vision's OCR words -- which can surface several comparably-good
candidates, not just one -- and a content-blind estimate from how far
into the transcript's own word sequence something sits.
`fuse_location_signals` scores every text candidate against the
estimate and picks whichever agrees best, rather than text matching
picking a winner (or refusing on ambiguity) on its own first.

That fusion is real per-page compute -- confirmed measured at ~1s for a
31-line, 8-flag page, almost all of it the edit-distance search's O(n*m)
DP table -- so `ensure_review_cache` runs it *once*, as soon as both a
transcription and an OCR run exist for a page (called from
app/services/transcription_results.py right after a transcription lands,
and from app/services/vision_ocr.py right after OCR lands -- whichever
finishes second is what actually triggers the computation), and persists
the result onto `Run.line_anchors`/`Span.bbox`/`Span.bbox_approx` rather
than recomputing on every page view. `build_review_detail` itself only
calls it as a safety net (a page whose cache is somehow missing or
stale still gets a correct, if slower, first read) and otherwise just
reads what's already there. `cli backfill-review-cache` runs it over
every already-transcribed-and-OCR'd page for the one-time backfill this
feature needed when it shipped.
"""
from __future__ import annotations

from sqlalchemy.orm import Session

from app.models import OcrRun, Page, Run
from app.services.ocr_align import (
    OcrWordLike,
    estimate_bbox_by_word_index,
    estimate_word_index,
    fuse_location_signals,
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


def _ocr_words(ocr_run: OcrRun | None) -> list[OcrWordLike]:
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


def _apply_even_spacing_cadence(anchors: list[float | None], ocr_words: list[OcrWordLike]) -> None:
    """Fills/corrects `anchors` in place assuming lines are evenly
    spaced. The page's overall line pitch comes from real geometry
    (the OCR vertical span divided by line count) rather than from any
    single measured anchor, so it isn't thrown off by one or two bad
    ones; combined with a robust (median) intercept from whichever
    lines are already confidently placed, that gives a predicted
    position for *every* line, confidently-matched or not.

    A line with no measured anchor at all is simply placed at its
    predicted position. A line that *does* have one is left alone if
    it's close enough to the prediction (real pages have some natural
    variation in spacing) -- but pulled back toward the prediction,
    clamped to within one `tolerance`, if it's too far off to be
    believed. Confirmed necessary on a real page: two consecutive lines
    each landed their own independently-confident text match only 8px
    apart, which can't both be right for handwriting with real line
    height. An earlier version of this fix discarded the implausible
    one outright for interpolation to fill in blind; this pulls it
    toward the page's own cadence instead of throwing the measurement
    away, which is what produced visibly uneven spacing (an arbitrary
    forced gap unrelated to the page's real rhythm) when tried.
    """
    known = [(i, v) for i, v in enumerate(anchors) if v is not None]
    if not known:
        return

    ys = [v["y"] for w in ocr_words for v in w.bbox.get("vertices", [])]
    page_span = (max(ys) - min(ys)) if ys else (known[-1][1] - known[0][1])
    pitch = max(1.0, page_span / len(anchors))
    tolerance = 0.4 * pitch

    offsets = sorted(v - pitch * i for i, v in known)
    mid = len(offsets) // 2
    intercept = offsets[mid] if len(offsets) % 2 else (offsets[mid - 1] + offsets[mid]) / 2

    for i in range(len(anchors)):
        predicted = intercept + pitch * i
        if anchors[i] is None:
            anchors[i] = predicted
            continue
        deviation = anchors[i] - predicted
        if deviation > tolerance:
            anchors[i] = predicted + tolerance
        elif deviation < -tolerance:
            anchors[i] = predicted - tolerance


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


def _accepted_run(page: Page) -> Run | None:
    return next((r for r in page.runs if page.text and r.id == page.text.run_id), None)


def _compute_positions(accepted_run: Run, ocr_words: list[OcrWordLike]) -> tuple[list[float | None], list[tuple[dict | None, bool]]]:
    """The actual fusion work (see module docstring) -- pulled out on
    its own so `ensure_review_cache` can call it once and persist the
    result, instead of it living inline in `build_review_detail` and
    re-running on every page view.
    """
    raw_lines = accepted_run.raw_json.get("lines", [])
    spans = accepted_run.spans
    _counts, cumulative_before, total_words = _line_word_counts(raw_lines)

    flag_results: list[tuple[dict | None, bool]] = []
    for s in spans:
        if not ocr_words:
            flag_results.append((None, False))
            continue
        before, after, words_before_in_line = _context_for_flag(raw_lines, s.line, s.text)
        candidates = locate_phrase(before, s.text, after, ocr_words)
        start_word_index = cumulative_before.get(s.line, 0) + (words_before_in_line or 0)
        word_count = len(s.text.split())
        expected_idx = estimate_word_index(start_word_index, word_count, total_words, len(ocr_words))
        approx = estimate_bbox_by_word_index(start_word_index, word_count, total_words, ocr_words)
        flag_results.append(fuse_location_signals(candidates, expected_idx, approx, len(ocr_words)))

    # Lines are evenly spaced in practice, which word-count estimation
    # doesn't assume and text matching can't always confirm -- so a
    # line without a *confident* match isn't independently estimated
    # here (unlike flags above). Only confident matches seed `anchors`
    # (at the match's top edge, `y0` -- the CSS `top` the frontend
    # positions a line's box at needs a top-edge coordinate, not the
    # vertical center `(y0+y1)/2` used here previously, which pushed
    # every rendered line down by about half a line's height on every
    # page); `_apply_even_spacing_cadence` then fills every gap, and
    # pulls any confident match that's inconsistent with the page's
    # own line rhythm back into line, in one pass.
    anchors: list[float | None] = []
    for line in raw_lines:
        candidates = locate_line(line["text"], ocr_words) if ocr_words else []
        expected_idx = estimate_word_index(cumulative_before[line["n"]], _counts[line["n"]], total_words, len(ocr_words))
        approx = estimate_bbox_by_word_index(cumulative_before[line["n"]], _counts[line["n"]], total_words, ocr_words)
        bbox, is_approx = fuse_location_signals(candidates, expected_idx, approx, len(ocr_words))
        anchors.append(bbox["y0"] if (bbox is not None and not is_approx) else None)

    if not any(a is not None for a in anchors):
        # Nothing on the whole page matched confidently -- no cadence to
        # measure, so fall back to the word-count estimate rather than
        # leave the page with no positions at all.
        for i, line in enumerate(raw_lines):
            approx = estimate_bbox_by_word_index(cumulative_before[line["n"]], _counts[line["n"]], total_words, ocr_words)
            anchors[i] = approx["y0"] if approx else None
    else:
        _apply_even_spacing_cadence(anchors, ocr_words)

    return anchors, flag_results


def ensure_review_cache(db: Session, page: Page) -> None:
    """Computes and persists line positions/flag bboxes for `page` once
    both a transcription and an OCR run exist -- see the module
    docstring for why this is eager, not render-time. No-ops if either
    side isn't ready yet, or if the cache already matches the page's
    current OCR run (so calling this from both completion points, and
    from `build_review_detail` as a safety net, is cheap and safe).
    """
    accepted_run = _accepted_run(page)
    if accepted_run is None:
        return
    ocr_run = db.query(OcrRun).filter_by(page_id=page.id).order_by(OcrRun.created_at.desc()).first()
    if ocr_run is None:
        return
    if accepted_run.cached_ocr_run_id == ocr_run.id:
        return

    ocr_words = _ocr_words(ocr_run)
    anchors, flag_results = _compute_positions(accepted_run, ocr_words)

    accepted_run.line_anchors = anchors
    accepted_run.cached_ocr_run_id = ocr_run.id
    for s, (bbox, bbox_approx) in zip(accepted_run.spans, flag_results):
        s.bbox = bbox
        s.bbox_approx = bbox_approx
    db.commit()


def build_review_detail(db: Session, page: Page) -> dict:
    ensure_review_cache(db, page)

    accepted_run = _accepted_run(page)
    spans = accepted_run.spans if accepted_run else []
    raw_lines = accepted_run.raw_json.get("lines", []) if accepted_run else []
    anchors = accepted_run.line_anchors if accepted_run and accepted_run.line_anchors is not None else [None] * len(raw_lines)

    flags = [
        {
            "id": s.id,
            "line": s.line,
            "text": s.text,
            "alts": s.alts,
            "reason": s.reason,
            "status": s.review_status,
            "kind": s.kind,
            "bbox": s.bbox,
            "bbox_approx": bool(s.bbox_approx),
        }
        for s in spans
    ]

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
