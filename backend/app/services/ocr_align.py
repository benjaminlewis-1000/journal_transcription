"""Aligns Claude's transcription (per-line text, and flagged words within
a line) to Google Vision's word-level bounding boxes, so the review UI
can highlight a flagged word (or roughly position a whole line) on the
actual page image.

Two independent, complementary signals are used together, not one as a
strict fallback for the other:

1. **Text matching** (`_locate`, via `locate_phrase`/`locate_line`): finds
   where a target string (a flagged phrase plus a few words of real
   context on either side, or a whole line) best aligns within the
   page's OCR text, using an edit-distance "free start" approximate
   substring search (Sellers' algorithm) rather than requiring literal
   contiguous equality -- a scattered OCR misreading (one wrong letter
   mid-word) or a stray misplaced word next to the target no longer
   breaks the match the way a strict contiguous-run check would.
2. **Word-count position** (`estimate_bbox_by_word_index`): completely
   content-blind -- maps how far into the *transcript's own word
   sequence* a target sits onto the same proportional position in the
   *OCR word sequence*. It only assumes both sources roughly agree on
   how many words come before a point, which holds even when OCR
   garbles a word's spelling beyond any text-matching tolerance.

`consistent_with_estimate` cross-checks the two: a text match that lands
far from where word-counting says it should be is more likely to have
locked onto the wrong occurrence of a short/common target than to be
right despite the disagreement, so callers prefer the word-count
estimate in that case rather than trust a plausible-looking but
positionally-nonsensical text match. Vision groups words by its own
paragraph/line detection, which routinely disagrees with Claude's line
breaks -- so all of this treats a page's OCR words as one flat,
reading-order sequence, never Vision's own line/paragraph grouping.

A match that's too costly (edit distance too high relative to the
target's length) or too ambiguous (a second, unrelated location scores
nearly as well) is treated as no match at all rather than guessed at --
callers fall back to the word-count estimate, or to nothing, rather than
draw a box that might be wrong.
"""
from __future__ import annotations

from dataclasses import dataclass

CONTEXT_WORDS = 3
MAX_NORMALIZED_COST = 0.3  # edit distance as a fraction of the target string's length
AMBIGUITY_MARGIN = 2  # a runner-up candidate must cost at least this many more edits


@dataclass
class OcrWordLike:
    """Structural stand-in for app.models.OcrWord -- avoids importing
    the ORM model here so this stays a pure, independently-testable
    function of plain data.
    """

    text: str
    bbox: dict  # {"vertices": [{"x": int, "y": int}, ...]}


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


@dataclass
class _MatchResult:
    start: int
    end: int
    cost: int
    runner_up_cost: int | None
    char_map: dict[int, int]  # target char index -> full_text char index


def _approx_substring_match(full_text: str, target: str) -> _MatchResult | None:
    """Finds the substring of `full_text` with the lowest edit distance
    to `target`, free to start and end anywhere (classic "k-differences"
    approximate string matching). `dp[i][0] = 0` for every row `i`, not
    just row 0, is what makes the match free to start anywhere rather
    than anchored at the beginning of `full_text`.

    `char_map` records, for each `target` character actually aligned
    (matched or substituted) rather than inserted as an extra character
    with no counterpart, which `full_text` position it corresponds to --
    callers use this to isolate a sub-span of `target` (e.g. just the
    phrase within its surrounding context) after the fact.
    """
    n, m = len(full_text), len(target)
    if m == 0 or n == 0:
        return None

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

    end_costs = [dp[i][m] for i in range(n + 1)]
    best_end = min(range(n + 1), key=lambda i: end_costs[i])
    best_cost = end_costs[best_end]

    # A candidate within `exclusion` of the winner is the same alignment
    # shifted by a character or two, not a genuinely different location.
    exclusion = max(m, 1)
    runner_up_cost = min(
        (c for i, c in enumerate(end_costs) if abs(i - best_end) > exclusion),
        default=None,
    )

    i, j = best_end, m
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

    return _MatchResult(start=i, end=best_end, cost=best_cost, runner_up_cost=runner_up_cost, char_map=char_map)


def _locate(target: str, phrase_start: int, phrase_end: int, ocr_words: list[OcrWordLike]) -> dict | None:
    """Finds `target[phrase_start:phrase_end]` (the actual phrase, as
    opposed to its surrounding context) among `ocr_words`.
    """
    if not ocr_words or not target.strip():
        return None

    full_text, offsets = _joined_with_offsets(ocr_words)
    result = _approx_substring_match(full_text.lower(), target.lower())
    if result is None:
        return None

    if result.cost > MAX_NORMALIZED_COST * len(target):
        return None
    if result.runner_up_cost is not None and result.runner_up_cost <= result.cost + AMBIGUITY_MARGIN:
        return None  # another location on the page scores nearly as well -- don't guess

    mapped = [result.char_map[j] for j in range(phrase_start, phrase_end) if j in result.char_map]
    if not mapped:
        return None
    matched_start_in_full, matched_end_in_full = min(mapped), max(mapped) + 1

    words = [w for (s, e, w) in offsets if e > matched_start_in_full and s < matched_end_in_full]
    if not words:
        return None
    return _merge_bbox(words)


def locate_phrase(context_before: str, phrase: str, context_after: str, ocr_words: list[OcrWordLike]) -> dict | None:
    """`context_before`/`context_after` should be the real neighboring
    words from the same line (and spilling into the next/previous line
    at a line boundary) -- a handful of words of real context, not the
    whole page, per CONTEXT_WORDS. Context is never shrunk or dropped
    here (unlike an earlier version of this function) -- the edit-distance
    match in `_locate` already tolerates a stray misplaced word within
    the full context window, and keeping real context in place is what
    lets the ambiguity check tell a common word's one real occurrence
    apart from its other occurrences elsewhere on the page.
    """
    before = " ".join(context_before.split()[-CONTEXT_WORDS:])
    after = " ".join(context_after.split()[:CONTEXT_WORDS])
    target = " ".join(p for p in (before, phrase, after) if p)
    phrase_start = len(before) + (1 if before else 0)
    phrase_end = phrase_start + len(phrase)
    return _locate(target, phrase_start, phrase_end, ocr_words)


def locate_line(line_text: str, ocr_words: list[OcrWordLike]) -> dict | None:
    """Same mechanism, for anchoring a whole line's vertical position
    rather than a flagged word within it (see app/services/pages_review.py).
    """
    return _locate(line_text, 0, len(line_text), ocr_words)


def estimate_bbox_by_word_index(start_word_index: int, word_count: int, total_words: int, ocr_words: list[OcrWordLike]) -> dict | None:
    """Content-blind position estimate: maps a target's position in the
    *transcript's* own word sequence proportionally onto the same
    position in the page's OCR word sequence (both already in reading
    order). Ignores what the words actually say -- it only needs both
    sources to roughly agree on how many words come before this point,
    which holds even when OCR can't read a word at all.
    """
    if not ocr_words or total_words <= 0 or word_count <= 0:
        return None
    n = len(ocr_words)
    start_idx = min(n - 1, max(0, round(start_word_index / total_words * n)))
    end_idx = min(n, max(start_idx + 1, round((start_word_index + word_count) / total_words * n)))
    return _merge_bbox(ocr_words[start_idx:end_idx])


def consistent_with_estimate(exact_bbox: dict | None, approx_bbox: dict | None, ocr_words: list[OcrWordLike], tolerance_fraction: float = 0.08) -> bool:
    """True if a text match (`exact_bbox`) sits close enough, vertically,
    to where the content-blind word-count estimate (`approx_bbox`) says
    it should be. A text match that disagrees sharply with the estimate
    is more likely to have locked onto the wrong occurrence of a
    short/common target than to be correct despite the disagreement --
    callers should prefer the estimate in that case. `tolerance_fraction`
    is a fraction of the page's own total vertical word-bbox span, so it
    scales with page size/resolution rather than being a fixed pixel count.
    """
    if exact_bbox is None or approx_bbox is None:
        return exact_bbox is not None
    ys = [v["y"] for w in ocr_words for v in w.bbox.get("vertices", [])]
    if not ys:
        return True
    span = max(1, max(ys) - min(ys))
    tolerance = tolerance_fraction * span
    exact_mid = (exact_bbox["y0"] + exact_bbox["y1"]) / 2
    approx_mid = (approx_bbox["y0"] + approx_bbox["y1"]) / 2
    return abs(exact_mid - approx_mid) <= tolerance
