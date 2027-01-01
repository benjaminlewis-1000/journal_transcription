"""Assembles everything the transcription review screen needs for one
page: per-line text (with paragraph breaks), each open flag resolved to
an image bounding box, and a vertical anchor for every line so the UI
can place a line near where it actually sits on the page image.

**Line position** is where OCR found the line's own words
(`ocr_align.place_lines_by_words`): every OCR word matching one of the
line's words votes for a spot, and the lines take the best spots that keep
them in order down the page. A line saved as the top of a band one line
tall centred on its writing, so the typed line on the computer sits level
with its handwriting and the phone cuts that band as the line's strip. A
line none of whose words OCR read goes between its placed neighbours. This
replaced pairing transcript line N with OCR row N by count, spread evenly
between the first and last rows found, which measured on 1,615 pages
(audit #30) put 1,174 pages more than a quarter of their lines over half a
row out: writing showing through from the back and page numbers add rows,
tall loops lift a row's top edge, a skipped row moves every line below it.
(A text search for lines was tried before that and found worse than
counting on a real page; what it lacked was the voting and the order,
which keep one common word from deciding where a line goes.)

**Flagged-word position** uses the two-signal fusion documented in
ocr_align.py -- text matching (which can surface several comparably-good
candidates, not just one) combined with a word-count estimate via
`fuse_location_signals` -- searched against the whole page's OCR words,
never scoped to a row (not even loosely, via a window). This was tried
(scoping to just a line's assigned row, then to a window of rows around
it) and confirmed wrong both times on real pages: rows were then assigned
to lines by count, a *position* estimate rather than a content match,
and a `cluster_rows` merge/split elsewhere on the page can leave a whole
stretch of lines pointing a row (or more) off from their real content --
anchoring the search on that row index at all, even loosely, can miss the
real match entirely. Searching the whole page instead relies on the two
signals' own fusion to resolve ambiguity: text+context matching (which a
few words of real surrounding text usually disambiguates even a short or
common word with) combined with a word-count position estimate based on
the phrase's own position in the transcript's full word sequence --
neither one depends on where any line was placed.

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

import hashlib
import json
import statistics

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
    place_lines_by_words,
    unpack_box,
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
    return [OcrWordLike(text=w["word"], bbox=unpack_box(w["box"])) for w in ocr_run.words or []]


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


def _fill_unplaced(centers: list[float | None], spacing: float) -> list[float | None]:
    """A line OCR couldn't place goes between its nearest placed
    neighbours, evenly by line count, or a line spacing on from the first
    or last placed line. Leaves the list alone when nothing was placed."""
    known = [(i, c) for i, c in enumerate(centers) if c is not None]
    if not known:
        return list(centers)
    filled: list[float | None] = []
    for i, c in enumerate(centers):
        if c is not None:
            filled.append(c)
            continue
        before = next(((j, v) for j, v in reversed(known) if j < i), None)
        after = next(((j, v) for j, v in known if j > i), None)
        if before and after:
            filled.append(before[1] + (after[1] - before[1]) * (i - before[0]) / (after[0] - before[0]))
        elif before:
            filled.append(before[1] + spacing * (i - before[0]))
        else:
            filled.append(after[1] - spacing * (after[0] - i))
    return filled


def assemble_paragraph_text(lines: list[dict]) -> str:
    """Turns edited per-line text back into the flowing, paragraph-broken
    text that `page_text.text` actually stores (and that downstream
    export/stitching consumes) -- lines within a paragraph are joined
    with a space, a new paragraph (new_paragraph=True) starts after a
    blank line. The model's own per-line breaks are a transcription
    convenience, not meaningful prose structure, so they don't survive
    into the saved text on their own. Blank lines are skipped.
    """
    return assemble_paragraph_text_with_ends(lines)[0]


def assemble_paragraph_text_with_ends(lines: list[dict]) -> tuple[str, dict[float, int]]:
    """assemble_paragraph_text, plus where each line's text ends in it, by
    the line's `n` (a blank line ends where the one before it did) -- so
    stitch can put a boxed picture right after a given line."""
    text = ""
    ends: dict[float, int] = {}
    for line in lines:
        line_text = line["text"].strip()
        if line_text:
            separator = "" if not text else "\n\n" if line.get("new_paragraph") else " "
            text += separator + line_text
        ends[line["n"]] = len(text)
    return text, ends


def segment_lines(lines: list[dict], start_line: float | None, end_line: float | None) -> list[dict]:
    """The half-open-interval slice `[start_line, end_line)` over a
    page's lines, by `n` -- the exact same condition stitch_notebook
    uses to build an EntryPage's own contribution, factored out so a
    reader can reproduce precisely which lines an entry's segment on
    that page covers (e.g. to show/edit just that segment, not the
    whole page). `None` on either end means unbounded on that side.
    """
    return [l for l in lines if (start_line is None or l["n"] >= start_line) and (end_line is None or l["n"] < end_line)]


def _accepted_run(page: Page) -> Run | None:
    return next((r for r in page.runs if page.text and r.id == page.text.run_id), None)


def review_version(page: Page) -> str:
    """A fingerprint of everything the review screen shows for this page
    -- its text (via page_text.version), which run is accepted, every
    flag's state, and its date markers -- so the screen can tell whether
    a copy it loaded earlier (the next page, prefetched while reviewing
    this one) is still current before showing it. page_text.version alone
    missed flag and date changes, which don't touch the text row.

    Computed from the data on each call rather than stored, so no writer
    (route, worker, CLI, raw SQL) can forget to bump it.
    """
    accepted = _accepted_run(page)
    spans = sorted(
        (s.id, s.line, s.text, s.review_status, s.kind, s.lang) for s in (accepted.spans if accepted else [])
    )
    markers = sorted((m.id, m.line_n, m.date.isoformat(), m.raw_text) for m in page.date_markers)
    payload = [page.text.version if page.text else None, accepted.id if accepted else None, spans, markers]
    return hashlib.sha1(json.dumps(payload, default=str).encode()).hexdigest()[:20]


def effective_lines(page: Page) -> list[dict]:
    """The page's current lines, in order by `n`: page.text.lines_json
    once a human has saved the page, else the accepted run's own
    (immutable, original-transcription) raw_json["lines"].

    lines_json is always the page's *complete* line list -- both writers
    (update_text, from the review screen's whole line array, and
    update_line_range) save every line, inserted ones at fractional `n`
    included. It must never be overlaid on raw_lines by `n`: confirmed
    live (2026-12-17, Journal 1 pages 35 and 61), a reading-screen edit
    replaced a page's lines with fresh paragraphs at new numbers, and an
    overlay brought every original line those numbers no longer covered
    back to life -- the stitched entry and the review screen both showed
    the date header twice and the machine's old wording after the
    human's corrected text.
    """
    if page.text and page.text.lines_json:
        return sorted(page.text.lines_json, key=lambda line: line["n"])
    accepted_run = _accepted_run(page)
    raw_lines = accepted_run.raw_json.get("lines", []) if accepted_run else []
    return sorted(raw_lines, key=lambda line: line["n"])


def _compute_positions(accepted_run: Run, ocr_words: list[OcrWordLike], merged_lines: list[dict]) -> tuple[dict[float, float | None], list[tuple[dict | None, bool]]]:
    """The actual positioning work (see module docstring) -- pulled out
    on its own so `ensure_review_cache` can call it once and persist the
    result, instead of it living inline in `build_review_detail` and
    re-running on every page view.

    Row detection/mapping runs over every currently *visible* line
    (`merged_lines`, from `effective_lines` -- raw_json["lines"] overlaid
    by any human-inserted line), not just the model's original
    raw_json["lines"] -- a human-inserted line with real text (e.g. a
    backfilled date header) occupies a real physical row same as any
    other, and OCR naturally detects it as one. Confirmed wrong on a
    real page otherwise (a1968365): undercounting rows by however many
    inserted lines exist shifted `cluster_rows`' k-means grouping for
    every row *after* that point, visibly misaligning the middle of the
    page until some other row's merge happened to "catch up" by
    coincidence near the bottom. An inserted line with no text at all
    (an empty line a human added and hasn't filled in yet) is excluded
    from the expected count instead -- it has no physical ink on the
    page for OCR to have detected as its own row, and *including* it
    would overcount rows the opposite way, forcing a real row elsewhere
    to be split in two to still hit the (now inflated) count.
    """
    raw_lines = accepted_run.raw_json.get("lines", [])
    spans = accepted_run.spans
    counts, cumulative_before, total_words = _line_word_counts(raw_lines)

    row_target_indices = [i for i, line in enumerate(merged_lines) if line["text"].strip()]
    rows = cluster_rows(ocr_words, expected_rows=len(row_target_indices)) if ocr_words else []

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
    # -- neither depends on where any line was placed.
    flag_results: list[tuple[dict | None, bool]] = []
    for s in spans:
        before, after, words_before_in_line = _context_for_flag(raw_lines, s.line, s.text)
        candidates = locate_phrase(before, s.text, after, ocr_words)
        word_count = len(s.text.split())
        start_word_index = cumulative_before.get(s.line, 0) + (words_before_in_line or 0)
        expected_idx = estimate_word_index(start_word_index, word_count, total_words, len(ocr_words))
        approx = estimate_bbox_by_word_index(start_word_index, word_count, total_words, ocr_words)
        flag_results.append(fuse_location_signals(candidates, expected_idx, approx, len(ocr_words)))

    return _line_positions(accepted_run, ocr_words, merged_lines), flag_results


def _line_positions(accepted_run: Run, ocr_words: list[OcrWordLike], merged_lines: list[dict]) -> dict[float, float | None]:
    """Each line where OCR found its own words, saved as the top of a band
    one line tall centred on them (see the module docstring); a line it
    couldn't place goes between its neighbours. `ocr_words` in reading
    order, for the fallback."""
    centers, spacing = place_lines_by_words([line["text"] for line in merged_lines], ocr_words)
    anchors: list[float | None] = [None] * len(merged_lines)
    if spacing is not None and any(c is not None for c in centers):
        anchors = [c - spacing / 2 if c is not None else None for c in _fill_unplaced(centers, spacing)]

    if not any(a is not None for a in anchors):
        # No line found by its words (OCR found nothing, or nothing that
        # matches) -- fall back to the word-count estimate across the
        # page, for whichever lines actually have one (raw_lines only --
        # an inserted line has no established position in the
        # transcript's own word sequence to estimate from; left None here,
        # picked up by build_review_detail's interpolation same as always).
        counts, cumulative_before, total_words = _line_word_counts(accepted_run.raw_json.get("lines", []))
        for i, line in enumerate(merged_lines):
            n = line["n"]
            if n in cumulative_before:
                approx = estimate_bbox_by_word_index(cumulative_before[n], counts[n], total_words, ocr_words)
                anchors[i] = approx["y0"] if approx else None
    return {merged_lines[i]["n"]: anchors[i] for i in range(len(merged_lines))}


def _cache_state(db: Session, page: Page) -> tuple[Run | None, OcrRun | None, list[dict], bool]:
    """The page's accepted run, its latest OCR run, its current lines, and
    whether the run's saved positions were worked out from exactly those
    (the same OCR run and the same inserted lines)."""
    accepted_run = _accepted_run(page)
    ocr_run = db.query(OcrRun).filter_by(page_id=page.id).order_by(OcrRun.created_at.desc()).first()
    if accepted_run is None or ocr_run is None:
        return accepted_run, ocr_run, [], False
    merged_lines = effective_lines(page)
    raw_ns = {line["n"] for line in accepted_run.raw_json.get("lines", [])}
    inserted_ns = sorted(line["n"] for line in merged_lines if line["n"] not in raw_ns)
    current = accepted_run.cached_ocr_run_id == ocr_run.id and accepted_run.cached_inserted_lines == inserted_ns
    return accepted_run, ocr_run, merged_lines, current


def refresh_line_positions(db: Session, page: Page) -> bool:
    """Works `page`'s saved line positions out again with the current
    method and saves only those, leaving its flag boxes exactly as they
    are -- for redoing every page after the way lines are placed changed
    (`cli backfill-review-cache --lines-only`), without the slow flag
    search or any change to boxes this didn't touch. A page whose saved
    positions are out of date anyway gets the full `ensure_review_cache`.
    Returns whether anything was saved."""
    accepted_run, ocr_run, merged_lines, current = _cache_state(db, page)
    if accepted_run is None or ocr_run is None:
        return False
    if not current:
        ensure_review_cache(db, page)
        return True
    words = _ocr_words(ocr_run)
    nonblank = sum(1 for line in merged_lines if line["text"].strip())
    rows = cluster_rows(words, expected_rows=nonblank) if words else []
    in_reading_order = [w for row in rows for w in row.words] if rows else words
    anchors_by_n = _line_positions(accepted_run, in_reading_order, merged_lines)
    accepted_run.line_anchors = {str(n): y for n, y in anchors_by_n.items()}
    db.commit()
    return True


def ensure_review_cache(db: Session, page: Page) -> None:
    """Computes and persists line positions/flag bboxes for `page` once
    both a transcription and an OCR run exist -- see the module
    docstring for why this is eager, not render-time. No-ops if either
    side isn't ready yet, or if the cache already matches both the
    page's current OCR run *and* its current set of inserted lines (so
    calling this from both completion points, and from
    `build_review_detail` as a safety net, is cheap and safe). The
    inserted-line set matters here too, not just the OCR run: row
    detection's own expected row count depends on how many lines are
    currently visible (see `_compute_positions`), so adding or removing
    an inserted line can change every *real* line's detected row, not
    just the inserted one's.
    """
    accepted_run, ocr_run, merged_lines, current = _cache_state(db, page)
    if accepted_run is None or ocr_run is None or current:
        return
    raw_ns = {line["n"] for line in accepted_run.raw_json.get("lines", [])}
    inserted_ns = sorted(line["n"] for line in merged_lines if line["n"] not in raw_ns)

    ocr_words = _ocr_words(ocr_run)
    anchors_by_n, flag_results = _compute_positions(accepted_run, ocr_words, merged_lines)

    accepted_run.line_anchors = {str(n): y for n, y in anchors_by_n.items()}
    accepted_run.cached_ocr_run_id = ocr_run.id
    accepted_run.cached_inserted_lines = inserted_ns
    for s, (bbox, bbox_approx) in zip(accepted_run.spans, flag_results):
        s.bbox = bbox
        s.bbox_approx = bbox_approx
    db.commit()


def build_review_detail(db: Session, page: Page) -> dict:
    ensure_review_cache(db, page)

    accepted_run = _accepted_run(page)
    spans = accepted_run.spans if accepted_run else []
    raw_lines = accepted_run.raw_json.get("lines", []) if accepted_run else []
    raw_ns = {line["n"] for line in raw_lines}
    # Stored with string keys (JSON object keys are always strings) --
    # Python dict lookup treats an int `n` and its equal float the same
    # (hash(1) == hash(1.0)), so float-converting here is safe regardless
    # of whether a given line's own `n` is an int (a raw line) or a float
    # (an inserted one).
    anchor_by_n: dict[float, float | None] = (
        {float(k): v for k, v in accepted_run.line_anchors.items()} if accepted_run and accepted_run.line_anchors else {}
    )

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

    # The page's line spacing: the middle gap between neighbouring saved
    # lines. Needed below so a line inserted *before* the first real line
    # (or after the last) can be placed one line away from its one real
    # neighbor, instead of landing exactly on top of it.
    ordered_anchor_values = [anchor_by_n[k] for k in sorted(anchor_by_n) if anchor_by_n[k] is not None]
    gaps = [b - a for a, b in zip(ordered_anchor_values, ordered_anchor_values[1:]) if b > a]
    pitch = statistics.median(gaps) if gaps else None

    merged = effective_lines(page)
    merged_ns = [line["n"] for line in merged]
    # Computed per *run* of consecutive lines lacking a known anchor, not
    # per line in isolation -- confirmed wrong otherwise on a real page:
    # two inserted lines both before the first real line (an accidental
    # duplicate insert) each only ever looked at the same two real
    # neighbors, so they landed on the exact same y, stacked on top of
    # each other with no visual way to tell them apart. Not keyed to
    # `raw_ns` any more either: an inserted line with real text (e.g. a
    # backfilled date) can now get its own real detected row too (see
    # _compute_positions), so "needs interpolation" means "no known
    # anchor at all", not "isn't one of the model's original lines".
    y_by_n: dict[float, float | None] = dict(anchor_by_n)
    for n in merged_ns:
        y_by_n.setdefault(n, None)
    i = 0
    while i < len(merged_ns):
        n = merged_ns[i]
        if y_by_n.get(n) is not None:
            i += 1
            continue
        run_start = i
        while i < len(merged_ns) and y_by_n.get(merged_ns[i]) is None:
            i += 1
        run_ns = merged_ns[run_start:i]
        before_y = y_by_n.get(merged_ns[run_start - 1]) if run_start > 0 else None
        after_y = y_by_n.get(merged_ns[i]) if i < len(merged_ns) else None
        k = len(run_ns)
        # A line with no known anchor (an inserted line added since the
        # positions were saved) goes evenly between its nearest known
        # neighbors, or a line spacing beyond them -- never positioned
        # from a flag's bbox: that's found
        # by searching the *whole page* for the flag's text (see the
        # module docstring), not scoped to this line, so it can land
        # anywhere and breaks both the uniform spacing and the
        # monotonic-in-n ordering the UI depends on (confirmed live: a
        # date's bbox landed below the very next real line's own grid
        # anchor).
        if before_y is not None and after_y is not None:
            step = (after_y - before_y) / (k + 1)
            for j, rn in enumerate(run_ns):
                y_by_n[rn] = before_y + step * (j + 1)
        elif before_y is not None and pitch is not None:
            for j, rn in enumerate(run_ns):
                y_by_n[rn] = before_y + pitch * (j + 1)
        elif after_y is not None and pitch is not None:
            for j, rn in enumerate(run_ns):
                y_by_n[rn] = after_y - pitch * (k - j)
        elif before_y is not None:
            for rn in run_ns:
                y_by_n[rn] = before_y
        elif after_y is not None:
            for rn in run_ns:
                y_by_n[rn] = after_y
        # else: no real anchor anywhere on the page at all -- every y_by_n
        # entry is already None, nothing to do.

    lines = []
    for line in merged:
        n = line["n"]
        lines.append({
            "n": n,
            "text": line["text"],
            "new_paragraph": line.get("new_paragraph", False),
            "y": y_by_n.get(n),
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

    return {
        "page_id": page.id,
        "status": page.status,
        # The scan's original missing or changed (originals_check.py): the
        # screen says so plainly instead of showing a broken picture.
        "scan_filename": page.scan.filename,
        "original_problem": page.scan.original_problem,
        "original_problem_note": page.scan.original_problem_note,
        # Sent back with each save as base_version (see PageLinesUpdate).
        "text_version": page.text.version if page.text else None,
        # Compared against acquire_lease's to tell a stale prefetched copy.
        "review_version": review_version(page),
        "lines": lines,
        "flags": flags,
        "model": accepted_run.model if accepted_run else None,
        "engine": accepted_run.engine if accepted_run else None,
        "date_markers": [
            {"id": m.id, "line_n": m.line_n, "date": m.date.isoformat(), "raw_text": m.raw_text}
            for m in page.date_markers
        ],
        "date_candidates": review_date_candidates(page, merged),
    }


def review_date_candidates(page: Page, lines: list[dict] | None = None) -> list[dict]:
    """The date suggestions the review screen shows for a page: each date
    the date finder reads in its current lines (`lines`, or
    effective_lines). Sent with the page, and again with each save's
    answer (routers/pages.py's update_text), so a date typed or fixed on
    the page gets its suggestion without opening the page again.

    Candidates on a line that already has a confirmed marker are
    dropped -- the human already decided that line's date, no need to
    keep nagging them about the text that led to it."""
    confirmed_lines = {marker.line_n for marker in page.date_markers}
    found = detect_date_candidates(effective_lines(page) if lines is None else lines, page.notebook.project.languages)
    return [
        {
            "line_n": c.line_n,
            "raw": c.raw,
            "iso": c.iso,
            "confidence": c.confidence,
            "ambiguous_isos": c.ambiguous_isos,
            "weekday_note": c.weekday_note,
        }
        for c in found
        if c.line_n not in confirmed_lines
    ]
