"""Scans a page's lines for date-shaped text, scoped to the project's own
configured languages (`Project.languages`) -- not a general-purpose NER
pass over free prose. This answers one question per line: "is there
something here that looks like *the* date for this point in the entry,"
the same question `date_header` used to answer for line 1 only. A
candidate is never written as a `DateMarker` on its own; the review
screen highlights it and a human confirms, edits, or dismisses it (see
app/routers/pages.py's date-marker endpoints).

Month-name tables are hand-maintained per language rather than pulled from
a locale library, since the project's real use case so far is English +
Portuguese (see CLAUDE.md) -- add a language's months here as a new
notebook actually needs it rather than trying to cover every language in
`constants/languages.ts` up front.
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from datetime import date as _date

MONTHS_BY_LANG: dict[str, dict[str, int]] = {
    "en": {
        "january": 1, "jan": 1, "february": 2, "feb": 2, "march": 3, "mar": 3,
        "april": 4, "apr": 4, "may": 5, "june": 6, "jun": 6, "july": 7, "jul": 7,
        "august": 8, "aug": 8, "september": 9, "sep": 9, "sept": 9,
        "october": 10, "oct": 10, "november": 11, "nov": 11, "december": 12, "dec": 12,
    },
    "pt": {
        "janeiro": 1, "jan": 1, "fevereiro": 2, "fev": 2, "marco": 3, "mar": 3,
        "abril": 4, "abr": 4, "maio": 5, "mai": 5, "junho": 6, "jun": 6,
        "julho": 7, "jul": 7, "agosto": 8, "ago": 8, "setembro": 9, "set": 9,
        "outubro": 10, "out": 10, "novembro": 11, "nov": 11, "dezembro": 12, "dez": 12,
    },
}

# Python's date.weekday(): Monday=0 .. Sunday=6. Names below are kept
# accent-stripped/lowercased, same convention as MONTHS_BY_LANG.
WEEKDAYS_BY_LANG: dict[str, dict[str, int]] = {
    "en": {
        "monday": 0, "mon": 0, "tuesday": 1, "tue": 1, "tues": 1,
        "wednesday": 2, "wed": 2, "thursday": 3, "thu": 3, "thurs": 3,
        "friday": 4, "fri": 4, "saturday": 5, "sat": 5, "sunday": 6, "sun": 6,
    },
    "pt": {
        "segunda-feira": 0, "segunda": 0, "seg": 0,
        "terca-feira": 1, "terca": 1, "ter": 1,
        "quarta-feira": 2, "quarta": 2, "qua": 2,
        "quinta-feira": 3, "quinta": 3, "qui": 3,
        "sexta-feira": 4, "sexta": 4, "sex": 4,
        "sabado": 5, "sab": 5,
        "domingo": 6, "dom": 6,
    },
}

ENGLISH_WEEKDAY_NAMES = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]


def _strip_accents(s: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFD", s) if unicodedata.category(c) != "Mn")


@dataclass
class DateCandidate:
    line_n: float
    raw: str
    iso: str | None  # None when ambiguous (two plausible readings, see `ambiguous_isos`)
    confidence: str  # "high" | "ambiguous"
    ambiguous_isos: list[str] | None = None
    # Set when the same line also names a weekday and it doesn't match
    # what the calendar says that iso date actually falls on -- the
    # date itself might still be right (the weekday word is just as
    # likely to be the misread one), so this never changes `confidence`
    # on its own, just surfaces the inconsistency for a human to judge.
    weekday_note: str | None = None


def _find_weekday(line_text: str, languages: list[str]) -> tuple[str, int] | None:
    names = set()
    for lang in languages:
        names.update(WEEKDAYS_BY_LANG.get(lang, {}).keys())
    if not names:
        return None
    alternation = "|".join(sorted(names, key=len, reverse=True))
    m = re.search(rf"\b({alternation})\b", _strip_accents(line_text), re.IGNORECASE)
    if not m:
        return None
    norm = _strip_accents(m.group(1)).lower()
    for lang in languages:
        table = WEEKDAYS_BY_LANG.get(lang, {})
        if norm in table:
            return m.group(1), table[norm]
    return None


def _weekday_mismatch_note(iso: str, found_weekday: int) -> str | None:
    actual = _date.fromisoformat(iso).weekday()
    if actual == found_weekday:
        return None
    return f"calendar says {iso} is a {ENGLISH_WEEKDAY_NAMES[actual]}, not {ENGLISH_WEEKDAY_NAMES[found_weekday]}"


_ISO_RE = re.compile(r"\b(\d{4})-(\d{2})-(\d{2})\b")
_NUMERIC_RE = re.compile(r"\b(\d{1,2})[/\-](\d{1,2})[/\-](\d{2,4})\b")


def _year4(y: str) -> int | None:
    if len(y) == 4:
        return int(y)
    # 2-digit year: this project's real pages are all 2010s-era, so
    # anything plausible rounds to 2000s/1900s the way a human reading
    # a handwritten "08" in a 2008 journal would -- not a general
    # Y2K-proof rule, just enough to not misparse a real page.
    n = int(y)
    return 2000 + n if n <= 69 else 1900 + n


def _try_iso(line_text: str) -> list[DateCandidate]:
    out = []
    for m in _ISO_RE.finditer(line_text):
        y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
        try:
            out.append(DateCandidate(line_n=0, raw=m.group(0), iso=f"{y:04d}-{mo:02d}-{d:02d}", confidence="high"))
        except ValueError:
            continue
    return out


def _try_numeric(line_text: str, default_month_first: bool) -> list[DateCandidate]:
    out = []
    for m in _NUMERIC_RE.finditer(line_text):
        a, b, y = int(m.group(1)), int(m.group(2)), _year4(m.group(3))
        if y is None or not (1 <= a <= 31 and 1 <= b <= 31):
            continue
        if a > 12 and b <= 12:
            month, day = b, a  # a must be the day
        elif b > 12 and a <= 12:
            month, day = a, b  # b must be the day
        elif a <= 12 and b <= 12:
            # Genuinely ambiguous -- both readings are valid calendar
            # dates. Propose the project-language-conventional one but
            # flag it as ambiguous so the review screen asks a human
            # rather than silently picking.
            month, day = (a, b) if default_month_first else (b, a)
            try:
                iso_guess = f"{y:04d}-{month:02d}-{day:02d}"
                alt_month, alt_day = b, a
                alt_iso = f"{y:04d}-{alt_month:02d}-{alt_day:02d}"
            except ValueError:
                continue
            out.append(DateCandidate(line_n=0, raw=m.group(0), iso=None, confidence="ambiguous", ambiguous_isos=[iso_guess, alt_iso]))
            continue
        else:
            continue
        try:
            iso = f"{y:04d}-{month:02d}-{day:02d}"
        except ValueError:
            continue
        out.append(DateCandidate(line_n=0, raw=m.group(0), iso=iso, confidence="high"))
    return out


def _month_name_re(languages: list[str]) -> re.Pattern | None:
    names = set()
    for lang in languages:
        names.update(MONTHS_BY_LANG.get(lang, {}).keys())
    if not names:
        return None
    alternation = "|".join(sorted(names, key=len, reverse=True))
    return re.compile(rf"\b({alternation})\b", re.IGNORECASE)


def _month_number(name: str, languages: list[str]) -> int | None:
    norm = _strip_accents(name.lower())
    for lang in languages:
        table = MONTHS_BY_LANG.get(lang, {})
        if norm in table:
            return table[norm]
    return None


def _try_month_name(line_text: str, languages: list[str]) -> list[DateCandidate]:
    month_re = _month_name_re(languages)
    if month_re is None:
        return []
    norm_text = _strip_accents(line_text)
    out = []
    for m in month_re.finditer(norm_text):
        month = _month_number(m.group(1), languages)
        if month is None:
            continue
        before = norm_text[:m.start()]
        after = norm_text[m.end():]
        # A full stop may follow the day ("3. Agosto 2009") or a month's
        # short name ("Aug. 3, 2009"): a transcription wrote the first,
        # and with no suggestion shown the reviewer had to set the date by
        # hand (2027-01-01). The day is a number of its own, not the end
        # of one: "2010 Setembro" has no day 10.
        day_before = re.search(r"(?<!\d)(\d{1,2})\.?\s*(?:de|do|,)?\s*$", before)
        day_after = re.search(r"^\.?\s*,?\s*(?:de|do)?\s*(\d{1,2})\b", after)
        year_after = re.search(r"\b(\d{4})\b", after[:20])
        year_before = re.search(r"\b(\d{4})\b", before[-20:]) if not year_after else None
        day_match = day_before or day_after
        year_match = year_after or year_before
        if not day_match or not year_match:
            continue
        day = int(day_match.group(1))
        year = int(year_match.group(1))
        if not (1 <= day <= 31):
            continue
        try:
            iso = f"{year:04d}-{month:02d}-{day:02d}"
        except ValueError:
            continue
        span_start = min(m.start(), day_before.start() if day_before else m.start())
        # day_after was searched in `after`, which starts where the month
        # ends.
        span_end = m.end() + day_after.end() if day_after else m.end()
        raw = line_text[span_start:span_end].strip()
        out.append(DateCandidate(line_n=0, raw=raw or m.group(0), iso=iso, confidence="high"))
    return out


def detect_date_candidates(lines: list[dict], languages: list[str]) -> list[DateCandidate]:
    """One pass over a page's current lines (see pages_review.py's
    effective_lines), returning every date-shaped match found -- not
    just line 1, and not capped at one per line or one per page, since a
    page can genuinely contain several (a date at the top, another
    mid-page). `languages` should be the owning project's configured
    language list; an empty/unknown language is simply skipped rather
    than guessed at.
    """
    languages = [l for l in languages if l in MONTHS_BY_LANG] or ["en"]
    default_month_first = "en" in languages and "pt" not in languages
    candidates: list[DateCandidate] = []
    for line in lines:
        text = line.get("text", "")
        if not text.strip():
            continue
        line_candidates = _try_iso(text) + _try_month_name(text, languages) + _try_numeric(text, default_month_first)
        if not line_candidates:
            continue

        weekday_match = _find_weekday(text, languages)
        if weekday_match:
            _, weekday_num = weekday_match
            for c in line_candidates:
                if c.confidence == "ambiguous" and c.ambiguous_isos:
                    # The weekday word, if present, can resolve the
                    # MM/DD-vs-DD/MM ambiguity outright: if exactly one
                    # of the two readings actually falls on that
                    # weekday, that's almost certainly the real one.
                    matching = [iso for iso in c.ambiguous_isos if _date.fromisoformat(iso).weekday() == weekday_num]
                    if len(matching) == 1:
                        c.iso = matching[0]
                        c.confidence = "high"
                        c.ambiguous_isos = None
                elif c.iso:
                    c.weekday_note = _weekday_mismatch_note(c.iso, weekday_num)

        for c in line_candidates:
            c.line_n = line["n"]
            candidates.append(c)
    return candidates
