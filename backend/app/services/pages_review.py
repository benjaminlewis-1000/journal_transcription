"""Assembles everything the transcription review screen needs for one
page: per-line text (with paragraph breaks), each open flag resolved to
an image bounding box, and a vertical anchor for every line so the UI
can place a line near where it actually sits on the page image.

**Line position** comes from `app/services/ocr_align.py`'s `cluster_rows`:
Claude's transcription prompt explicitly preserves physical line breaks,
so transcript line N and detected OCR row N should mean the same
physical row of handwriting -- `map_line_to_row` pairs them up by
*position*, not by searching for a line's text at all (confirmed far
more reliable on a real page than fuzzy text search ever was: Vision's
own per-word "line" field is useless for this -- 68 groups for 31 real
lines on one page -- but clustering the raw word boxes ourselves by
vertical proximity recovered all 31 rows in the right order). Any
residual mismatch (OCR missing or merging a row) is smoothed by
`_apply_even_spacing_cadence`, using the *measured* pixel pitch between
real detected rows (robust via median to the rare merged/split one)
rather than a rough page-span/line-count average.

**Flagged-word position** still uses the two-signal fusion documented in
ocr_align.py -- text matching (which can surface several comparably-good
candidates, not just one) combined with a word-count estimate via
`fuse_location_signals` -- but scoped to just the flag's own assigned
row's words, not the whole page. That scoping is what the two-signal
fusion alone couldn't give on its own: searching a few words instead of
hundreds all but eliminates the chance of locking onto the wrong
occurrence of a short/common word elsewhere on the page.

All of this is real per-page compute -- confirmed measured at ~1s for a
31-line, 8-flag page in an earlier version, almost all of it the edit-
distance search's O(n*m) DP table -- so `ensure_review_cache` runs it
*once*, as soon as both a transcription and an OCR run exist for a page
(called from app/services/transcription_results.py right after a
transcription lands, and from app/services/vision_ocr.py right after OCR
lands -- whichever finishes second is what actually triggers the
computation), and persists the result onto
`Run.line_anchors`/`Span.bbox`/`Span.bbox_approx` rather than
recomputing on every page view. `build_review_detail` itself only calls
it as a safety net (a page whose cache is somehow missing or stale
still gets a correct, if slower, first read) and otherwise just reads
what's already there. `cli backfill-review-cache` runs it over every
already-transcribed-and-OCR'd page for the one-time backfill this
feature needed when it shipped.
"""
from __future__ import annotations

from sqlalchemy.orm import Session

from app.models import OcrRun, Page, Run
from app.services.ocr_align import (
    OcrWordLike,
    cluster_rows,
    estimate_bbox_by_word_index,
    estimate_word_index,
    fuse_location_signals,
    locate_phrase,
    map_line_to_row,
    measure_row_pitch,
    row_bbox,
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


def _apply_even_spacing_cadence(anchors: list[float | None], pitch: float) -> None:
    """Sets every anchor to its position on a perfectly uniform grid,
    `pitch` pixels apart -- see `ocr_align.measure_row_pitch` for how
    that's measured from real detected rows (far more precise than a
    page-span/line-count average). The grid's offset (`intercept`) is
    the median of `measured - pitch * i` over whichever lines already
    have a measured anchor, robust to the rare bad one.

    Ruled notebook paper really is at fixed, near-exact pixel intervals
    -- unlike natural handwriting-size variation, there's no real
    "normal variation" in *line position* worth preserving, so every
    line's final position is read directly off the grid rather than
    kept at its own (noisier) individual measurement. An earlier version
    of this only pulled a measurement back when it strayed past a
    tolerance band, which still let real pages show far-from-uniform
    gaps (tens of pixels off) that a ruled page should never have.
    """
    known = [(i, v) for i, v in enumerate(anchors) if v is not None]
    if not known:
        return

    offsets = sorted(v - pitch * i for i, v in known)
    mid = len(offsets) // 2
    intercept = offsets[mid] if len(offsets) % 2 else (offsets[mid - 1] + offsets[mid]) / 2

    for i in range(len(anchors)):
        anchors[i] = intercept + pitch * i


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
    """The actual positioning work (see module docstring) -- pulled out
    on its own so `ensure_review_cache` can call it once and persist the
    result, instead of it living inline in `build_review_detail` and
    re-running on every page view.
    """
    raw_lines = accepted_run.raw_json.get("lines", [])
    spans = accepted_run.spans
    counts, cumulative_before, total_words = _line_word_counts(raw_lines)

    rows = cluster_rows(ocr_words) if ocr_words else []
    row_for_line_index = [map_line_to_row(i, len(raw_lines), len(rows)) for i in range(len(raw_lines))]
    row_for_n = {raw_lines[i]["n"]: row_for_line_index[i] for i in range(len(raw_lines))}

    flag_results: list[tuple[dict | None, bool]] = []
    for s in spans:
        row_idx = row_for_n.get(s.line)
        row_words = rows[row_idx].words if row_idx is not None else []
        if not row_words:
            flag_results.append((None, False))
            continue
        before, after, words_before_in_line = _context_for_flag(raw_lines, s.line, s.text)
        candidates = locate_phrase(before, s.text, after, row_words)
        word_count = len(s.text.split())
        line_word_count = counts.get(s.line, 0)
        expected_idx = estimate_word_index(words_before_in_line or 0, word_count, line_word_count, len(row_words))
        approx = estimate_bbox_by_word_index(words_before_in_line or 0, word_count, line_word_count, row_words)
        flag_results.append(fuse_location_signals(candidates, expected_idx, approx, len(row_words)))

    # A transcript line's position comes from its assigned row's own top
    # edge (`y0`, not the vertical center `(y0+y1)/2` used here
    # previously -- the CSS `top` the frontend positions a line's box at
    # needs a top-edge coordinate, not a midpoint, or every rendered
    # line ends up visibly below where it really sits).
    anchors: list[float | None] = []
    for i in range(len(raw_lines)):
        row_idx = row_for_line_index[i]
        bbox = row_bbox(rows[row_idx]) if row_idx is not None else None
        anchors.append(bbox["y0"] if bbox else None)

    if not any(a is not None for a in anchors):
        # No rows detected at all (e.g. OCR found nothing) -- fall back
        # to the word-count estimate across the whole page rather than
        # leave the page with no positions at all.
        for i, line in enumerate(raw_lines):
            approx = estimate_bbox_by_word_index(cumulative_before[line["n"]], counts[line["n"]], total_words, ocr_words)
            anchors[i] = approx["y0"] if approx else None
    else:
        pitch = measure_row_pitch(rows)
        if pitch is None:
            # Fewer than 2 rows to measure a real gap from -- fall back
            # to a page-span/line-count average for the cadence pass.
            ys = [v["y"] for w in ocr_words for v in w.bbox.get("vertices", [])]
            page_span = (max(ys) - min(ys)) if ys else 0
            pitch = max(1.0, page_span / max(1, len(raw_lines)))
        _apply_even_spacing_cadence(anchors, pitch)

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

    # page.text.lines_json (if any human edit has ever been saved) holds
    # the actual edited text per line number -- raw_lines' own text is
    # the original, immutable transcription output, never updated by an
    # edit (see PUT .../text in app/routers/pages.py). Overlaid by `n`
    # rather than swapped in wholesale: anchors/flags above are indexed
    # against raw_lines' own order, which an edit never changes the
    # shape of (same line numbers, just possibly different text).
    edited_by_n = {line["n"]: line for line in (page.text.lines_json or [])} if page.text else {}
    lines = [
        {
            "n": line["n"],
            "text": edited_by_n.get(line["n"], line).get("text", line["text"]),
            "new_paragraph": edited_by_n.get(line["n"], line).get("new_paragraph", line.get("new_paragraph", False)),
            "y": anchors[i],
        }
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
