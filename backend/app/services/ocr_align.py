"""Fuzzy-aligns Claude's transcription (per-line text, and flagged words
within a line) to Google Vision's word-level bounding boxes, so the
review UI can highlight a flagged word (or roughly position a whole
line) on the actual page image.

The two don't share line numbering -- Vision groups words by its own
paragraph/line detection, which routinely disagrees with Claude's line
breaks -- so this treats a page's OCR words as one flat, reading-order
sequence and finds where a target string (a flagged phrase plus a few
words of real context on either side, or a whole line) best aligns
within it, using difflib's longest-contiguous-match rather than
requiring an exact word-for-word correspondence (OCR word segmentation,
spelling, and Claude's transcription can all differ slightly for the
same underlying handwriting).

A flagged word alone (e.g. "it") can match dozens of places on a page;
requiring surrounding context to also match is what narrows that down
to (hopefully) one real location. A match covering too small a
fraction of the requested target is treated as no match at all rather
than guessed at -- the UI should simply not draw a box rather than draw
a wrong one.
"""
from __future__ import annotations

import difflib
from dataclasses import dataclass

CONTEXT_WORDS = 3
MIN_MATCH_FRACTION = 0.5  # of the requested target string's length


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


def _locate(target: str, phrase_start: int, phrase_end: int, ocr_words: list[OcrWordLike]) -> dict | None:
    """Finds `target[phrase_start:phrase_end]` (the actual phrase, as
    opposed to its surrounding context) among `ocr_words`, by finding
    the longest contiguous match of the whole (context + phrase +
    context) `target` string within the page's OCR text, then checking
    that match actually overlaps the phrase's own position in `target`
    rather than landing purely on the context -- if it doesn't, or the
    match is too small relative to what we asked for, this returns None
    rather than a low-confidence guess.
    """
    if not ocr_words or not target.strip():
        return None

    full_text, offsets = _joined_with_offsets(ocr_words)
    matcher = difflib.SequenceMatcher(None, full_text.lower(), target.lower())
    match = matcher.find_longest_match(0, len(full_text), 0, len(target))

    if match.size < MIN_MATCH_FRACTION * len(target):
        return None

    match_end_in_target = match.b + match.size
    if match_end_in_target <= phrase_start or match.b >= phrase_end:
        return None  # the matched run doesn't actually cover the phrase itself

    # `match` is a literal, contiguous, same-length correspondence between
    # target and full_text (find_longest_match guarantees
    # full_text[match.a:match.a+size] == target[match.b:match.b+size]), so
    # the phrase's own position within target maps 1:1 to a position
    # within full_text at the same offset from the match's start --
    # narrow down to just that sub-range rather than the whole matched
    # (context + phrase + context) block.
    phrase_start_in_match = max(0, phrase_start - match.b)
    phrase_end_in_match = min(match.size, phrase_end - match.b)
    matched_start_in_full = match.a + phrase_start_in_match
    matched_end_in_full = match.a + phrase_end_in_match
    words = [w for (s, e, w) in offsets if e > matched_start_in_full and s < matched_end_in_full]
    if not words:
        return None
    return _merge_bbox(words)


def locate_phrase(context_before: str, phrase: str, context_after: str, ocr_words: list[OcrWordLike]) -> dict | None:
    """`context_before`/`context_after` should be the real neighboring
    words from the same line (and spilling into the next/previous line
    at a line boundary) -- a handful of words of real context, not the
    whole page, per CONTEXT_WORDS.

    Tries the full context window first, then shrinks it one word at a
    time down to a single word on each side (never to zero -- see
    CONTEXT_WORDS's docstring note on why bare-word matches are
    deliberately not attempted here). Confirmed necessary against a real
    page: Vision's own reading order routinely interleaves a stray
    misread or out-of-place word right next to a flagged phrase (its
    line/paragraph grouping disagreeing with the model's), which breaks
    the *contiguous* match _locate requires at the full context window
    even though the phrase itself, plus one real neighboring word, is
    sitting right there. Shrinking only after the wider window fails
    means a confident wide-context match is still preferred when one
    exists.
    """
    before_words = context_before.split()
    after_words = context_after.split()
    for n in range(CONTEXT_WORDS, 0, -1):
        before = " ".join(before_words[-n:])
        after = " ".join(after_words[:n])
        target = " ".join(p for p in (before, phrase, after) if p)
        phrase_start = len(before) + (1 if before else 0)
        phrase_end = phrase_start + len(phrase)
        result = _locate(target, phrase_start, phrase_end, ocr_words)
        if result is not None:
            return result
    return None


def locate_line(line_text: str, ocr_words: list[OcrWordLike]) -> dict | None:
    """Same mechanism, for anchoring a whole line's vertical position
    rather than a flagged word within it (see app/services/pages_review.py).
    """
    return _locate(line_text, 0, len(line_text), ocr_words)
