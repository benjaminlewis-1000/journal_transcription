"""Aligns Claude's transcription (per-line text, and flagged words within
a line) to Google Vision's word-level bounding boxes, so the review UI
can highlight a flagged word (or roughly position a whole line) on the
actual page image.

Two independent signals are fused, not chained as one's fallback for
the other:

1. **Text matching** (`locate_phrase`/`locate_line`): finds every
   textually-plausible place a target string (a flagged phrase plus a
   few words of real context, or a whole line) could align within the
   page's OCR text, using an edit-distance "free start" approximate
   substring search (Sellers' algorithm) rather than literal contiguous
   equality -- a scattered OCR misreading or a stray misplaced word next
   to the target no longer breaks the match outright. Each OCR run on a
   page can surface *several* comparably-good candidates (a short or
   repeated word has no one obviously-correct occurrence from text
   alone) -- these are kept, not collapsed to a single winner or
   discarded as "ambiguous."
2. **Word-count position** (`estimate_bbox_by_word_index`): completely
   content-blind -- maps how far into the *transcript's own word
   sequence* a target sits onto the same proportional position in the
   *OCR word sequence*. It only assumes both sources roughly agree on
   how many words come before a point, which holds even when OCR
   garbles a word's spelling beyond any text-matching tolerance (or, for
   that matter, whenever OCR isn't available at all to text-match
   against in the first place).

`fuse_location_signals` is where the two actually combine: rather than
text matching picking a winner (or refusing) on its own and the position
estimate only vetoing that choice after the fact, every textually-
plausible candidate is scored by *both* its own text cost and how far it
sits from the position estimate, and whichever scores best overall wins.
A genuine tie in text cost is resolved by position, not discarded --
that's real signal fusion, not one signal deferring to the other. It
only gives up (and falls back to the position estimate alone, or to
nothing) when even the best-scoring candidate still disagrees with the
position signal by more than `MAX_POSITION_DISAGREEMENT` -- strong
enough evidence it's not actually the right one.

Vision groups words by its own paragraph/line detection, which routinely
disagrees with Claude's line breaks -- so all of this treats a page's
OCR words as one flat, reading-order sequence, never Vision's own
line/paragraph grouping.
"""
from __future__ import annotations

from dataclasses import dataclass

CONTEXT_WORDS = 3
MAX_NORMALIZED_COST = 0.3  # edit distance as a fraction of the target string's length, to even be a candidate at all
MAX_POSITION_DISAGREEMENT = 0.15  # fraction of the page's vertical span; beyond this, no candidate is trusted


@dataclass
class OcrWordLike:
    """Structural stand-in for app.models.OcrWord -- avoids importing
    the ORM model here so this stays a pure, independently-testable
    function of plain data.
    """

    text: str
    bbox: dict  # {"vertices": [{"x": int, "y": int}, ...]}


@dataclass
class Candidate:
    """One textually-plausible place a target might be, before weighing
    it against the position signal. `cost` is its raw edit distance;
    `normalized_cost` is that divided by the target's length, comparable
    across targets of different lengths. `word_index` is this
    candidate's position in `ocr_words`' reading-order sequence (the
    midpoint of the OCR words it matched) -- comparing *that* against
    the word-count estimate, rather than converting both to pixel
    coordinates first, is what lets position correctly tell apart two
    occurrences of the same word sitting on the very same line (same
    y-pixel row, different reading-order position).
    """

    bbox: dict
    cost: int
    normalized_cost: float
    word_index: float


def _merge_bbox(words: list[OcrWordLike]) -> dict:
    xs = [v["x"] for w in words for v in w.bbox.get("vertices", [])]
    ys = [v["y"] for w in words for v in w.bbox.get("vertices", [])]
    return {"x0": min(xs), "y0": min(ys), "x1": max(xs), "y1": max(ys)}


def _joined_with_offsets(words: list[OcrWordLike]) -> tuple[str, list[tuple[int, int, OcrWordLike]]]:
    parts = []
    offsets = []
    pos = 0
    for w in words:
        start = pos
        parts.append(w.text)
        pos += len(w.text)
        offsets.append((start, pos, w))
        parts.append(" ")
        pos += 1
    return "".join(parts), offsets


def _edit_distance_table(full_text: str, target: str) -> list[list[int]]:
    """`dp[i][j]`: min edit distance aligning `target[:j]` against some
    suffix of `full_text[:i]`. `dp[i][0] = 0` for every row `i`, not just
    row 0, is what makes a match free to start anywhere in `full_text`
    rather than anchored at its beginning.
    """
    n, m = len(full_text), len(target)
    dp = [[0] * (m + 1) for _ in range(n + 1)]
    for j in range(m + 1):
        dp[0][j] = j
    for i in range(1, n + 1):
        dp[i][0] = 0
        row, prev = dp[i], dp[i - 1]
        ti = full_text[i - 1]
        for j in range(1, m + 1):
            sub_cost = prev[j - 1] + (0 if ti == target[j - 1] else 1)
            del_cost = prev[j] + 1
            ins_cost = row[j - 1] + 1
            row[j] = min(sub_cost, del_cost, ins_cost)
    return dp


def _backtrack(dp: list[list[int]], full_text: str, target: str, end: int) -> tuple[int, dict[int, int]]:
    """Walks back from `(end, len(target))` to find where a match ending
    at `end` actually started, and to map each `target` character
    actually aligned (matched or substituted, as opposed to inserted as
    an extra character with no counterpart) to the `full_text` position
    it corresponds to -- callers use this to isolate a sub-span of
    `target` (e.g. just the phrase within its surrounding context).
    """
    m = len(target)
    i, j = end, m
    char_map: dict[int, int] = {}
    while j > 0:
        if i > 0 and dp[i][j] == dp[i - 1][j - 1] + (0 if full_text[i - 1] == target[j - 1] else 1):
            char_map[j - 1] = i - 1
            i, j = i - 1, j - 1
        elif i > 0 and dp[i][j] == dp[i - 1][j] + 1:
            i -= 1
        else:
            char_map[j - 1] = i  # target char with no real counterpart -- nearest anchor
            j -= 1
    return i, char_map


def _candidate_end_positions(end_costs: list[int], exclusion: int) -> list[int]:
    """Clusters `end_costs` (one edit-distance cost per possible match
    end position) into distinct candidate locations: the best position
    within each run of comparably-good costs, skipping `exclusion`
    positions after each pick so a single alignment isn't counted
    several times over for being off by a character or two.
    """
    threshold = min(end_costs) + 1  # stay close to best; MAX_NORMALIZED_COST filters the rest later
    picks = []
    i = 0
    n = len(end_costs)
    while i < n:
        if end_costs[i] <= threshold:
            window_end = min(n, i + exclusion + 1)
            best_i = min(range(i, window_end), key=lambda k: end_costs[k])
            picks.append(best_i)
            i = window_end
        else:
            i += 1
    return picks


def _candidates(target: str, phrase_start: int, phrase_end: int, ocr_words: list[OcrWordLike]) -> list[Candidate]:
    """Every textually-plausible candidate location for
    `target[phrase_start:phrase_end]` among `ocr_words`, not just the
    single best -- see the module docstring for why these are kept
    rather than collapsed or discarded as ambiguous.
    """
    if not ocr_words or not target.strip():
        return []

    full_text, offsets = _joined_with_offsets(ocr_words)
    full_text, target = full_text.lower(), target.lower()
    n, m = len(full_text), len(target)
    if m == 0 or n == 0:
        return []

    dp = _edit_distance_table(full_text, target)
    end_costs = [dp[i][m] for i in range(n + 1)]
    exclusion = max(m, 1)

    results = []
    for end in _candidate_end_positions(end_costs, exclusion):
        cost = end_costs[end]
        if cost > MAX_NORMALIZED_COST * m:
            continue
        _start, char_map = _backtrack(dp, full_text, target, end)
        mapped = [char_map[j] for j in range(phrase_start, phrase_end) if j in char_map]
        if not mapped:
            continue
        matched_start_in_full, matched_end_in_full = min(mapped), max(mapped) + 1
        word_indices = [i for i, (s, e, _w) in enumerate(offsets) if e > matched_start_in_full and s < matched_end_in_full]
        if not word_indices:
            continue
        words = [offsets[i][2] for i in word_indices]
        results.append(
            Candidate(
                bbox=_merge_bbox(words),
                cost=cost,
                normalized_cost=cost / m,
                word_index=(min(word_indices) + max(word_indices)) / 2,
            )
        )
    return results


def locate_phrase(context_before: str, phrase: str, context_after: str, ocr_words: list[OcrWordLike]) -> list[Candidate]:
    """`context_before`/`context_after` should be the real neighboring
    words from the same line (and spilling into the next/previous line
    at a line boundary) -- a handful of words of real context, not the
    whole page, per CONTEXT_WORDS. Returns every textually-plausible
    candidate; see `fuse_location_signals` for picking one.
    """
    before = " ".join(context_before.split()[-CONTEXT_WORDS:])
    after = " ".join(context_after.split()[:CONTEXT_WORDS])
    target = " ".join(p for p in (before, phrase, after) if p)
    phrase_start = len(before) + (1 if before else 0)
    phrase_end = phrase_start + len(phrase)
    return _candidates(target, phrase_start, phrase_end, ocr_words)


def locate_line(line_text: str, ocr_words: list[OcrWordLike]) -> list[Candidate]:
    """Same mechanism, for anchoring a whole line's vertical position
    rather than a flagged word within it (see app/services/pages_review.py).
    """
    return _candidates(line_text, 0, len(line_text), ocr_words)


def estimate_word_index(start_word_index: int, word_count: int, total_words: int, n_ocr_words: int) -> float | None:
    """Content-blind position estimate, in the same units a `Candidate`'s
    `word_index` is in: maps a target's position in the *transcript's*
    own word sequence proportionally onto the same position in the
    page's OCR word sequence (both already in reading order). Ignores
    what the words actually say -- it only needs both sources to
    roughly agree on how many words come before this point, which holds
    even when OCR can't read a word at all.
    """
    if n_ocr_words <= 0 or total_words <= 0 or word_count <= 0:
        return None
    midpoint_word = start_word_index + word_count / 2
    return min(n_ocr_words - 1, max(0, midpoint_word / total_words * n_ocr_words))


def estimate_bbox_by_word_index(start_word_index: int, word_count: int, total_words: int, ocr_words: list[OcrWordLike]) -> dict | None:
    """Same estimate as `estimate_word_index`, rendered as an actual
    bbox (a small span of OCR words around the estimated index) -- used
    when there's no text candidate to fall back on at all.
    """
    if not ocr_words or total_words <= 0 or word_count <= 0:
        return None
    n = len(ocr_words)
    start_idx = min(n - 1, max(0, round(start_word_index / total_words * n)))
    end_idx = min(n, max(start_idx + 1, round((start_word_index + word_count) / total_words * n)))
    return _merge_bbox(ocr_words[start_idx:end_idx])


def fuse_location_signals(
    candidates: list[Candidate], expected_word_index: float | None, approx_bbox: dict | None, n_ocr_words: int
) -> tuple[dict | None, bool]:
    """Combines text-match candidates with the content-blind position
    estimate: each candidate is scored on both its own text cost and how
    far its `word_index` sits from `expected_word_index` -- comparing in
    reading-order word-index units, not pixels, is what lets this tell
    apart two occurrences of the same word on the very same line, where
    a pixel-y comparison alone would see no difference at all. A tie in
    text cost is resolved by position instead of refused. Falls back to
    the position estimate alone (or to nothing) when even the best
    candidate still disagrees with it by more than
    `MAX_POSITION_DISAGREEMENT` (as a fraction of the page's total word
    count) -- stronger evidence of a wrong match than confidence from
    text cost alone. Returns (bbox, is_approx).
    """
    if not candidates:
        return (approx_bbox, True) if approx_bbox is not None else (None, False)

    if expected_word_index is None or n_ocr_words <= 0:
        # No position signal to break a tie with -- only trust a single,
        # unambiguous text candidate.
        return (candidates[0].bbox, False) if len(candidates) == 1 else (None, False)

    def index_distance_fraction(c: Candidate) -> float:
        return abs(c.word_index - expected_word_index) / n_ocr_words

    def score(c: Candidate) -> float:
        return c.normalized_cost + index_distance_fraction(c)

    best = min(candidates, key=score)
    if index_distance_fraction(best) > MAX_POSITION_DISAGREEMENT:
        return (approx_bbox, True) if approx_bbox is not None else (None, False)
    return best.bbox, False
