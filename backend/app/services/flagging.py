"""Decides which spans go to the review queue. A span is flagged if any of:

1. The model listed it in `uncertain`.
2. Two readings disagree (two models' transcriptions diffed with difflib).
3. Phase 2: Google Vision gave the word low confidence or read it differently.
4. The date header's weekday doesn't match the calendar for the parsed date.
"""
from __future__ import annotations

import calendar
import difflib
import re
from dataclasses import dataclass, field
from datetime import date

VISION_CONFIDENCE_THRESHOLD = 0.75

# The model marks a strikethrough's location inline in the line's own text
# with a bracketed placeholder -- confirmed variants across real pages:
# "[struck]", "[struck word]", "[scribbled out]", "[scribbled out word]" --
# but `strikethrough[].text` is a *separate*, more descriptive guess at what
# the struck word actually said (e.g. '[illegible word, possibly "glory"]'),
# never meant to equal that inline token. Confirmed on a real page: using
# the description as the span's own anchor text meant it could never
# literally be found in the line, so "Remove" was a silent no-op -- the
# placeholder that's actually there has to be found and matched instead.
# Not every strikethrough entry has one of these, though -- a single
# overwritten/scribbled-over letter *within* an otherwise normal word (e.g.
# "e (final letter of 'fireside', scribbled over)") has no separate bracket
# token at all, since there's nothing to cut out of the line; those
# correctly fall through to the description-text fallback below, which
# stays unlocatable (nothing to actually remove).
STRUCK_PLACEHOLDER_RE = re.compile(r"\[[^\]]*(?:struck|scribbled)[^\]]*\]", re.IGNORECASE)


@dataclass
class FlaggedSpan:
    line: int
    text: str
    reason: str
    alts: list[str] = field(default_factory=list)
    source: str = "claude"
    kind: str = "uncertain"  # uncertain|awkward|struck|non_english -- see TRANSCRIPTION_PROMPT
    lang: str | None = None  # ISO 639-1, only set (and only meaningful) for kind="non_english"


def flags_from_model_output(page_json: dict) -> list[FlaggedSpan]:
    """"uncertain" (handwriting itself was ambiguous) and "awkward" (read
    confidently, but the resulting sentence looks like a possible
    misread) are different signals -- kept as separate `kind`s so the
    review UI can distinguish them, even though both become spans the
    same way.

    "strikethrough" (physically crossed out in the handwriting) is a
    third, differently-shaped signal: TRANSCRIPTION_PROMPT has always
    asked for it, but it was silently discarded here -- never turned into
    a span, so a struck-through word never actually surfaced anywhere in
    the review UI. No `alts` (there's no "alternative reading" for text
    that's just supposed to go away) -- see the review UI's "Remove" quick
    action for how a human actually resolves one of these.

    "non_english" (the model's own guess that a word/phrase is in a
    different language than the rest of the page) was the same story as
    strikethrough -- TRANSCRIPTION_PROMPT has always asked for it and the
    model populates it, but nothing downstream ever read it. Surfaced
    here mainly so a human can *confirm or correct* the model's own
    guess (it's confirmed missing real cases, e.g. a Portuguese word
    that happens to also be a valid English word read out of context) --
    see the review UI's language field for both confirming one of these
    and for a human tagging a word the model didn't catch at all.
    """
    flags = [
        FlaggedSpan(line=u["line"], text=u["text"], reason=u.get("reason", "model uncertain"), alts=u.get("alts", []))
        for u in page_json.get("uncertain", [])
    ]
    flags += [
        FlaggedSpan(line=a["line"], text=a["text"], reason=a.get("reason", "reads awkwardly"), alts=a.get("alts", []), kind="awkward")
        for a in page_json.get("awkward", [])
    ]
    flags += _struck_flags(page_json)
    flags += [
        FlaggedSpan(
            line=n["line"],
            text=n["text"],
            reason=f"detected as non-English ({n.get('lang', '?')})",
            kind="non_english",
            lang=n.get("lang"),
        )
        for n in page_json.get("non_english", [])
    ]
    return flags


def _struck_flags(page_json: dict) -> list[FlaggedSpan]:
    lines_by_n = {l["n"]: l["text"] for l in page_json.get("lines", [])}
    # A line can have more than one strikethrough -- matched to that line's
    # placeholders in order, same order the model presumably listed them.
    next_placeholder_idx: dict[int, int] = {}
    spans = []
    for s in page_json.get("strikethrough", []):
        line_text = lines_by_n.get(s["line"], "")
        placeholders = STRUCK_PLACEHOLDER_RE.findall(line_text)
        idx = next_placeholder_idx.get(s["line"], 0)
        next_placeholder_idx[s["line"]] = idx + 1
        if idx < len(placeholders):
            anchor_text = placeholders[idx]
            reason = f'struck through in the handwriting (likely "{s["text"]}")'
        else:
            # No inline placeholder found for this entry (unexpected, but
            # don't just drop the flag) -- fall back to the description
            # itself, same as before this fix.
            anchor_text = s["text"]
            reason = "struck through in the handwriting"
        spans.append(FlaggedSpan(line=s["line"], text=anchor_text, reason=reason, kind="struck"))
    return spans


def flags_from_disagreement(lines_a: list[dict], lines_b: list[dict]) -> list[FlaggedSpan]:
    """Compares two models' `lines` arrays line-by-line with difflib; any
    line where the texts differ is flagged. Both inputs are a page's
    `lines` list (each `{"n": int, "text": str}`).
    """
    by_n_a = {l["n"]: l["text"] for l in lines_a}
    by_n_b = {l["n"]: l["text"] for l in lines_b}
    flagged = []
    for n, text_a in by_n_a.items():
        text_b = by_n_b.get(n)
        if text_b is None:
            continue
        ratio = difflib.SequenceMatcher(None, text_a, text_b).ratio()
        if ratio < 0.98:
            flagged.append(
                FlaggedSpan(line=n, text=text_a, reason=f"model disagreement (vs: {text_b!r})", source="disagreement")
            )
    return flagged


def flags_from_vision(ocr_words: list[dict]) -> list[FlaggedSpan]:
    """Phase 2 stub: expects word dicts with `text`, `confidence`, `line`.
    Not wired into the pipeline until Vision OCR (app/services/vision_ocr.py)
    is implemented.
    """
    return [
        FlaggedSpan(line=w["line"], text=w["text"], reason="low Vision OCR confidence", source="vision")
        for w in ocr_words
        if w.get("confidence", 1.0) < VISION_CONFIDENCE_THRESHOLD
    ]


def check_weekday(iso_date: str | None, weekday_raw: str | None) -> FlaggedSpan | None:
    if not iso_date or not weekday_raw:
        return None
    try:
        parsed = date.fromisoformat(iso_date)
    except ValueError:
        return FlaggedSpan(line=0, text=iso_date, reason="date header did not parse as ISO date")

    actual_weekday = calendar.day_name[parsed.weekday()]
    if actual_weekday.lower()[:3] != weekday_raw.strip().lower()[:3]:
        return FlaggedSpan(
            line=0,
            text=f"{iso_date} ({weekday_raw})",
            reason=f"calendar says {iso_date} is a {actual_weekday}, not {weekday_raw}",
        )
    return None


def collect_flags(page_json: dict, disagreement_json: dict | None = None) -> list[FlaggedSpan]:
    flags = flags_from_model_output(page_json)
    if disagreement_json:
        flags += flags_from_disagreement(page_json.get("lines", []), disagreement_json.get("lines", []))

    header = page_json.get("date_header") or {}
    weekday_flag = check_weekday(header.get("iso"), header.get("weekday"))
    if weekday_flag:
        flags.append(weekday_flag)

    return flags
