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
`_apply_even_spacing_cadence`, which fits the page's uniform pitch
through two real, already-row-mapped anchors -- the second line from the
top and the second line from the bottom -- rather than a rough page-
span/line-count average, or a median fit across every row that could
leave the very top/bottom lines (most likely to be the one row `cluster_
rows` misdetects, and the easiest for a human to check against the scan)
visibly off real alignment.

**Flagged-word position** uses the two-signal fusion documented in
ocr_align.py -- text matching (which can surface several comparably-good
candidates, not just one) combined with a word-count estimate via
`fuse_location_signals` -- searched against the whole page's OCR words,
never scoped to a row (not even loosely, via a window). This was tried
(scoping to just a line's assigned row, then to a window of rows around
it) and confirmed wrong both times on real pages: row assignment is a
best-effort *position* estimate (`map_line_to_row`), not a content match,
and a `cluster_rows` merge/split elsewhere on the page can leave a whole
stretch of lines pointing a row (or more) off from their real content --
anchoring the search on that row index at all, even loosely, can miss the
real match entirely. Searching the whole page instead relies on the two
signals' own fusion to resolve ambiguity: text+context matching (which a
few words of real surrounding text usually disambiguates even a short or
common word with) combined with a word-count position estimate based on
the phrase's own position in the transcript's full word sequence --
neither one depends on `cluster_rows`/`map_line_to_row` at all.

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
from app.services.date_detect import detect_date_candidates
from app.services.ocr_align import (
    OcrWordLike,
    cluster_rows,
    estimate_bbox_by_word_index,
    estimate_word_index,
    fuse_location_signals,
    locate_phrase,
    map_line_to_row,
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


def _apply_even_spacing_cadence(anchors: list[float | None]) -> None:
    """Sets every anchor to its position on a perfectly uniform grid --
    ruled notebook paper really is at fixed, near-exact pixel intervals,
    so every line's final position is read directly off that grid rather
    than kept at its own (noisier) individual measurement.

    The grid itself (`pitch` and `intercept`) is fit through two real,
    already-row-mapped anchors: the *second* line from the top and the
    *second* line from the bottom, skipping the very first/last. A page's
    top and bottom edges are exactly where `cluster_rows` is most likely
    to misdetect a row -- a partially cropped line, a margin smudge, a
    staple or binding mark -- so trusting the real measured position one
    line in from either edge, and interpolating evenly between them,
    keeps the whole page anchored to reality without being thrown off by
    the single row most likely to be wrong. (Previously this fit a line
    through *every* row via a median offset, which could leave the very
    top/bottom lines visibly off real alignment -- exactly where it's
    easiest for a human reviewer to check against the source scan.)
    An earlier version before that only pulled a measurement back when it
    strayed past a tolerance band, which still let real pages show far-
    from-uniform gaps (tens of pixels off) that a ruled page should never
    have.
    """
    known = [(i, v) for i, v in enumerate(anchors) if v is not None]
    if len(known) < 2:
        return

    # Skipping one anchor in from *both* ends only makes sense with at
    # least 4 known anchors -- with exactly 3, "second from the start"
    # and "second from the end" are the same single middle point, so
    # there'd be nothing distinct to fit a line through. Below that,
    # fall back to the literal first/last anchors.
    if len(known) >= 4:
        start_i, start_v = known[1]
        end_i, end_v = known[-2]
    else:
        start_i, start_v = known[0]
        end_i, end_v = known[-1]
    pitch = (end_v - start_v) / (end_i - start_i)
    intercept = start_v - pitch * start_i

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


def effective_lines(page: Page) -> list[dict]:
    """The page's current lines, in order by `n` -- raw_lines (the
    accepted run's immutable transcription output) overlaid by
    page.text.lines_json, same as build_review_detail's own overlay
    except this also picks up lines lines_json has that raw_lines never
    did at all: an inserted line (see PageLinesUpdate), added at a
    fractional `n` between two real lines to hold text/a date the model
    missed. assemble_paragraph_text and stitch_notebook both need that
    inserted line to actually show up, not just raw_lines' own shape.
    """
    accepted_run = _accepted_run(page)
    raw_lines = accepted_run.raw_json.get("lines", []) if accepted_run else []
    by_n: dict[float, dict] = {line["n"]: line for line in raw_lines}
    if page.text and page.text.lines_json:
        by_n.update({line["n"]: line for line in page.text.lines_json})
    return [by_n[n] for n in sorted(by_n.keys())]


def _compute_positions(accepted_run: Run, ocr_words: list[OcrWordLike]) -> tuple[list[float | None], list[tuple[dict | None, bool]]]:
    """The actual positioning work (see module docstring) -- pulled out
    on its own so `ensure_review_cache` can call it once and persist the
    result, instead of it living inline in `build_review_detail` and
    re-running on every page view.
    """
    raw_lines = accepted_run.raw_json.get("lines", [])
    spans = accepted_run.spans
    counts, cumulative_before, total_words = _line_word_counts(raw_lines)

    rows = cluster_rows(ocr_words, expected_rows=len(raw_lines)) if ocr_words else []
    row_for_line_index = [map_line_to_row(i, len(raw_lines), len(rows)) for i in range(len(raw_lines))]

    # `ocr_words` in its raw, as-stored order is *not* reliably reading
    # order -- confirmed on a real page: Vision's own internal block
    # grouping put a handful of words from a much lower physical row in
    # the middle of a sequence of words from a row near the top, with
    # nothing to do with any text ambiguity. `locate_phrase` and the
    # word-count position estimates below both implicitly assume reading
    # order (the whole point of the word-count signal is that transcript
    # position and OCR position agree on "how many words came before"),
    # so a position-only fallback bbox ended up spanning from one row
    # down to a much later one whenever the jumbled stretch fell inside
    # its estimated word range. `cluster_rows` already recovers real
    # reading order once, by y-proximity, for row detection -- reusing
    # that ordering here instead of the raw list fixes both.
    ocr_words = [w for row in rows for w in row.words] if rows else ocr_words

    # A flagged word's own position is found by searching for *it*, with
    # its real surrounding context, directly against the whole page's OCR
    # words -- never scoped to "this line's assigned row" (not even a
    # window around it). The row mapping is a best-effort *position*, not
    # a content match: confirmed on a real page that a `cluster_rows`
    # merge/split elsewhere can leave a whole stretch of lines pointing a
    # row (or more) off from their real content, so anchoring the search
    # on that row index at all -- even loosely -- can miss the real match
    # entirely. Both signals here are the same whole-page ones the "no
    # rows detected" fallback below already uses: text+context matching
    # across every OCR word, and a word-count position estimate based on
    # the phrase's own position in the *transcript's* full word sequence
    # -- neither depends on cluster_rows or map_line_to_row at all.
    flag_results: list[tuple[dict | None, bool]] = []
    for s in spans:
        before, after, words_before_in_line = _context_for_flag(raw_lines, s.line, s.text)
        candidates = locate_phrase(before, s.text, after, ocr_words)
        word_count = len(s.text.split())
        start_word_index = cumulative_before.get(s.line, 0) + (words_before_in_line or 0)
        expected_idx = estimate_word_index(start_word_index, word_count, total_words, len(ocr_words))
        approx = estimate_bbox_by_word_index(start_word_index, word_count, total_words, ocr_words)
        flag_results.append(fuse_location_signals(candidates, expected_idx, approx, len(ocr_words)))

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
        # map_line_to_row anchors both ends exactly (line 0 -> row 0, the
        # last line -> the last row, see its own docstring), so before
        # cadence-smoothing overwrites them, anchors[0]/anchors[-1] are
        # already the real, actually-detected top/bottom row positions --
        # worth keeping as the true bounds to pin back to afterward, since
        # the whole point of fitting through the second-from-each-end
        # points is to not simply trust these two in isolation.
        real_first, real_last = anchors[0], anchors[-1]
        _apply_even_spacing_cadence(anchors)
        # Rescale the smoothed grid so its own first/last values land
        # exactly on those real bounds again -- keeps the robust pitch
        # derived from the inner, more-trustworthy anchors, but stops the
        # transcript's total rendered height from drifting past what the
        # real OCR actually detected at the top and bottom of the page
        # (confirmed live: without this, a1968365's transcript rendered
        # taller than its own source image).
        if real_first is not None and real_last is not None and anchors[-1] != anchors[0]:
            scale = (real_last - real_first) / (anchors[-1] - anchors[0])
            anchors = [real_first + (a - anchors[0]) * scale for a in anchors]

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
            "lang": s.lang,
            "bbox": s.bbox,
            "bbox_approx": bool(s.bbox_approx),
        }
        for s in spans
    ]

    # anchors/flags above are indexed against raw_lines' own order (an
    # edit never changes that shape, only text) -- anchor_by_n lets the
    # merged line list below (which can also contain an *inserted* line
    # raw_lines never had at all, see effective_lines) look an anchor up
    # by `n` instead of position.
    anchor_by_n = {raw_lines[i]["n"]: anchors[i] for i in range(len(raw_lines))}
    raw_ns = set(anchor_by_n)
    # The page's uniform line-to-line pitch (see _apply_even_spacing_cadence
    # above, which already puts every real anchor on one consistent grid)
    # -- recovered from any two consecutive real anchors rather than
    # assumed, since the "no rows detected" fallback earlier in this
    # function skips that smoothing. Needed below so a line inserted
    # *before* the first real line (or after the last) can be placed one
    # pitch away from its one real neighbor, instead of landing exactly
    # on top of it.
    ordered_anchor_values = [anchor_by_n[k] for k in sorted(anchor_by_n) if anchor_by_n[k] is not None]
    pitch = ordered_anchor_values[1] - ordered_anchor_values[0] if len(ordered_anchor_values) >= 2 else None

    merged = effective_lines(page)
    lines = []
    for line in merged:
        n = line["n"]
        y = anchor_by_n.get(n)
        if n not in raw_ns:
            # An inserted line has no OCR row of its own to measure, so it
            # always goes on the same uniform grid every real line already
            # sits on (_apply_even_spacing_cadence above), interpolated or
            # extrapolated from its real neighbors -- never positioned from
            # a flag's bbox: that's found by searching the *whole page* for
            # the flag's text (see the module docstring), not scoped to
            # this line, so it can land anywhere and breaks both the
            # uniform spacing and the monotonic-in-n ordering the UI
            # depends on (confirmed live: a date's bbox landed below the
            # very next real line's own grid anchor).
            before = [v for k, v in anchor_by_n.items() if k < n and v is not None]
            after = [v for k, v in anchor_by_n.items() if k > n and v is not None]
            if before and after:
                y = (max(before) + min(after)) / 2
            elif before and pitch is not None:
                y = max(before) + pitch
            elif after and pitch is not None:
                y = min(after) - pitch
            elif before:
                y = max(before)
            elif after:
                y = min(after)
        lines.append({
            "n": n,
            "text": line["text"],
            "new_paragraph": line.get("new_paragraph", False),
            "y": y,
            "inserted": n not in raw_ns,
        })

    # Extrapolating a line above the page's first real anchor (an inserted
    # line before everything, e.g. a date header) can land below 0 -- never
    # a per-line clamp (that would compress just that one gap and break the
    # uniform spacing), but a single shift of *every* line on the page by
    # the same constant, which preserves every gap exactly and just moves
    # the whole page's coordinate origin down to fit.
    y_values = [l["y"] for l in lines if l["y"] is not None]
    if y_values and min(y_values) < 0:
        offset = -min(y_values)
        for l in lines:
            if l["y"] is not None:
                l["y"] += offset

    candidates = detect_date_candidates(merged, page.notebook.project.languages)
    confirmed_lines = {marker.line_n for marker in page.date_markers}

    return {
        "page_id": page.id,
        "image_path": page.image_path,
        "status": page.status,
        "lines": lines,
        "flags": flags,
        "model": accepted_run.model if accepted_run else None,
        "engine": accepted_run.engine if accepted_run else None,
        "date_markers": [
            {"id": m.id, "line_n": m.line_n, "date": m.date.isoformat(), "raw_text": m.raw_text}
            for m in page.date_markers
        ],
        # Candidates on a line that already has a confirmed marker are
        # dropped -- the human already decided that line's date, no need
        # to keep nagging them about the text that led to it.
        "date_candidates": [
            {
                "line_n": c.line_n,
                "raw": c.raw,
                "iso": c.iso,
                "confidence": c.confidence,
                "ambiguous_isos": c.ambiguous_isos,
                "weekday_note": c.weekday_note,
            }
            for c in candidates
            if c.line_n not in confirmed_lines
        ],
    }
