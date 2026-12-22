import { Alert, Badge, Box, Button, Group, Kbd, NavLink, Popover, ScrollArea, Select, Stack, Text, TextInput, Title, Tooltip } from "@mantine/core";
import { notifications } from "@mantine/notifications";
import { memo, useCallback, useEffect, useRef, useState } from "react";
import { useNavigate, useParams } from "react-router-dom";
import {
  api,
  DateCandidate,
  DateMarker,
  PageNeighbor,
  PageNeighbors,
  REVIEW_WINDOW_ID,
  ReviewFlag,
  ReviewLine,
  ReviewPage,
} from "../api/client";
import { OriginalProblemAlert } from "../components/OriginalProblemAlert";
import PictureBoxEditor from "../components/PictureBoxEditor";
import { useActivityHeartbeat } from "../hooks/useActivityHeartbeat";
import { conflictCode, isLeaseConflict, PageTextSaver, SaveStatus } from "../utils/pageTextSaver";
import { ReviewChannel, ReviewMessage } from "../utils/reviewChannel";

// After a "released" message, how long to wait before taking the page
// back: a tab-close release goes by sendBeacon and may land just after
// its message does.
const RESUME_DELAY_MS = 300;

// No mouse/key/scroll/touch activity for this long saves the reviewer's
// work, releases their page and sends them back to the projects page.
// Deliberately shorter than the backend's LEASE_TTL (5 min,
// routers/pages.py): the lease is refreshed at most once a minute, so it
// can expire as little as LEASE_TTL after the last activity, and the idle
// exit's final save has to land while this window still holds the page
// -- otherwise someone else could take it first and that save would
// bounce. Keep this at least ~1 min under LEASE_TTL. Checked on its own
// short timer so a background tab (timers throttled) still gets there.
export const IDLE_RELEASE_MS = 4 * 60_000;
const IDLE_MINUTES = IDLE_RELEASE_MS / 60_000;
// How often a visible window re-checks (and refreshes) its page's lease.
const LEASE_CHECK_MS = 15_000;
const IDLE_CHECK_MS = 15_000;
// How long the idle exit waits for pending saves before giving up and
// leaving the reviewer on the page with the "not saved" warning instead
// (also used when handing a page to another window, and before reloading
// a page that still has saves in flight).
const IDLE_FLUSH_WAIT_MS = 10_000;

const waitForSaves = (saver: PageTextSaver, pageId?: string) =>
  Promise.race([saver.flush(pageId), new Promise<void>((resolve) => setTimeout(resolve, IDLE_FLUSH_WAIT_MS))]);

// Why this window can't change the page on screen any more -- from the
// backend's 409 X-Conflict code (see routers/pages.py's _conflict).
type LostKind = "taken" | "moved" | "stale" | "reviewed";
// `saved`: nothing shown on the page is unsaved (so it's safe to replace
// it with the latest copy once the page is free again -- see tryResume).
// `freeAgain`: the page has been let go since, but `saved` is false, so
// the reviewer picks between copying their text and reloading.
type LostPage = { pageId: string; message: string; kind: LostKind; saved?: boolean; freeAgain?: boolean };

function lostKindFor(code: string | undefined): LostKind {
  switch (code) {
    case "lease_held_by_you":
      return "moved";
    case "stale":
      return "stale";
    case "not_awaiting_review":
      return "reviewed";
    default:
      return "taken";
  }
}

const LOST_TITLES: Record<LostKind, string> = {
  taken: "Someone else has this page now",
  moved: "This page is open in another window now",
  stale: "This page was changed somewhere else",
  reviewed: "This page was marked reviewed elsewhere",
};

const FLAG_COLOR: Record<string, string> = {
  open: "yellow",
  active: "blue",
  resolved: "green",
  struck: "red",
  // A resolved flag that's also tagged with a language reads differently
  // from an ordinary spelling confirmation -- distinct on purpose so a
  // reviewer can tell "this was non-English on purpose" apart from "this
  // spelling was just confirmed/corrected" at a glance, without opening
  // the popover.
  resolvedNonEnglish: "grape",
};

// Matched by substring, not exact model id -- family names stay stable
// across dated model revisions (claude-haiku-5-5, claude-haiku-4-6, ...)
// even though the exact id this app defaults to will keep changing.
// Haiku gets the most visually distinct color on purpose: it's the
// fastest/cheapest tier and needs the most scrutiny on review.
const MODEL_FAMILY_COLOR: [RegExp, string][] = [
  [/haiku/i, "red"],
  [/sonnet/i, "blue"],
  [/opus/i, "grape"],
];

function modelColor(model: string | null | undefined): string {
  if (!model) return "gray";
  return MODEL_FAMILY_COLOR.find(([pattern]) => pattern.test(model))?.[1] ?? "gray";
}

/** Lays out every flag on a line, not just one: finds each flag's
 * (non-overlapping) position in `lineText` via indexOf, left to right,
 * and returns the text split into plain/flagged segments to render in
 * order. A flag whose text doesn't appear verbatim (e.g. the model's own
 * flag text disagreed with its line text -- confirmed happening in
 * practice, not hypothetical) or that overlaps an earlier match is
 * returned separately in `unlocated` rather than silently dropped --
 * the caller still renders it, just not inline at a text position.
 */
/** The actual substring to treat as `flag`'s location within `lineText`
 * -- usually `flag.text` itself, but a model's flagged "text" sometimes
 * disagrees with its own line's spelling even when one of its own `alts`
 * matches the line verbatim (confirmed on a real page: text "L.D!",
 * line read "LD!" -- with alts ["LD!", "L.D!"], the *first* alt was the
 * one actually in the line). Falling back through alts here is what lets
 * both inline highlighting and resolving actually find the right spot,
 * instead of the flag silently becoming "unlocated" -- which also meant
 * resolving it was a no-op, since `line.split(flag.text)` never found a
 * separator to split on in the first place.
 */
function levenshtein(a: string, b: string): number {
  const dp = Array.from({ length: a.length + 1 }, (_, i) => [i, ...Array(b.length).fill(0)]);
  for (let j = 0; j <= b.length; j++) dp[0][j] = j;
  for (let i = 1; i <= a.length; i++) {
    for (let j = 1; j <= b.length; j++) {
      dp[i][j] =
        a[i - 1] === b[j - 1]
          ? dp[i - 1][j - 1]
          : 1 + Math.min(dp[i - 1][j], dp[i][j - 1], dp[i - 1][j - 1]);
    }
  }
  return dp[a.length][b.length];
}

/** Exact-match fallback for when a flag's own spelling (text, or every
 * alt) disagrees with the line's actual spelling -- confirmed on a real
 * page: flag text "Elisabete" (alts ["Elisabete", "Elizabeth"]), line
 * read "Elizabete" -- none of the three match verbatim. Scans the
 * line's words for the closest one by edit distance to flag.text or any
 * alt, within a threshold loose enough to catch a one/two-letter spelling
 * slip but not loose enough to misfire on an unrelated short word.
 */
function fuzzyAnchorTextFor(lineText: string, flag: ReviewFlag): string | null {
  const words = lineText.match(/[A-Za-zÀ-ÿ]+/g) ?? [];
  const candidates = [flag.text, ...flag.alts];
  let best: { word: string; dist: number } | null = null;
  for (const word of words) {
    for (const candidate of candidates) {
      const dist = levenshtein(word.toLowerCase(), candidate.toLowerCase());
      const threshold = Math.max(1, Math.floor(candidate.length * 0.3));
      if (dist <= threshold && (best === null || dist < best.dist)) {
        best = { word, dist };
      }
    }
  }
  return best?.word ?? null;
}

function anchorTextForCandidates(lineText: string, candidates: string[]): string | null {
  // Longest matching candidate wins, not just the first one found --
  // confirmed live (2026-12-15): a phrase-level non-English tag
  // ("Eu gosto machinas") sharing a bbox with the single word it
  // contains ("machinas", from an older, already-resolved flag) merges
  // into the same group (see groupOverlappingFlags), and `.find` was
  // returning whichever candidate happened to come first in the merged
  // group's flag order -- here, the short word from the oldest flag --
  // collapsing the whole group's anchor down to just that word instead
  // of the phrase a human had deliberately tagged.
  const exactMatches = candidates.filter((c) => lineText.includes(c));
  if (exactMatches.length) return exactMatches.reduce((longest, c) => (c.length > longest.length ? c : longest));
  return fuzzyAnchorTextForCandidates(lineText, candidates);
}

function fuzzyAnchorTextForCandidates(lineText: string, candidates: string[]): string | null {
  const words = lineText.match(/[A-Za-zÀ-ÿ]+/g) ?? [];
  let best: { word: string; dist: number } | null = null;
  for (const word of words) {
    for (const candidate of candidates) {
      const dist = levenshtein(word.toLowerCase(), candidate.toLowerCase());
      const threshold = Math.max(1, Math.floor(candidate.length * 0.3));
      if (dist <= threshold && (best === null || dist < best.dist)) {
        best = { word, dist };
      }
    }
  }
  return best?.word ?? null;
}

function bboxesOverlap(
  a: { x0: number; y0: number; x1: number; y1: number },
  b: { x0: number; y0: number; x1: number; y1: number }
): boolean {
  return a.x0 < b.x1 && a.x1 > b.x0 && a.y0 < b.y1 && a.y1 > b.y0;
}

/** Two independent flags (e.g. an "uncertain spelling" flag and a
 * separate "reads awkwardly" flag from the disagreement pass) can both
 * point at the very same word or phrase -- confirmed on a real page,
 * "Funnel Singing" flagged twice over for two different reasons, with
 * the same bbox. Resolving one used to leave the other stranded: its own
 * text/alts described the *pre-edit* wording, which no longer existed
 * anywhere in the line once the first flag's resolution changed it, so
 * it could never be located (or resolved) again. Grouping by bbox overlap
 * lets one popover show every reason and resolve every flag in the group
 * with a single chosen replacement.
 */
function groupOverlappingFlags(lineFlags: ReviewFlag[]): ReviewFlag[][] {
  const groups: ReviewFlag[][] = [];
  for (const flag of lineFlags) {
    const match = flag.bbox
      ? groups.find((g) => g.some((other) => other.bbox && bboxesOverlap(flag.bbox!, other.bbox!)))
      : undefined;
    if (match) {
      match.push(flag);
    } else {
      groups.push([flag]);
    }
  }
  return groups;
}

function groupKey(group: ReviewFlag[]): string {
  return group.map((f) => f.id).join("+");
}

function layoutLineFlags(
  lineText: string,
  lineFlags: ReviewFlag[]
): { segments: { text: string; group: ReviewFlag[] | null }[]; unlocated: ReviewFlag[][] } {
  const groups = groupOverlappingFlags(lineFlags);
  const matches: { start: number; end: number; group: ReviewFlag[] }[] = [];
  const unlocated: ReviewFlag[][] = [];
  for (const group of groups) {
    const candidates = Array.from(new Set(group.flatMap((f) => [f.text, ...f.alts])));
    const anchor = anchorTextForCandidates(lineText, candidates);
    const idx = anchor !== null ? lineText.indexOf(anchor) : -1;
    if (idx === -1) {
      unlocated.push(group);
    } else {
      matches.push({ start: idx, end: idx + anchor!.length, group });
    }
  }
  // Longest-first on a tied start, not just array order -- confirmed
  // live (2026-12-15): tagging "Eu gosto machinas" as a phrase, when
  // "machinas" (or an earlier, shorter attempt at the same phrase) was
  // already flagged starting at the same character, kept losing the
  // inline slot to whichever flag simply happened to come first in the
  // flags array (effectively creation order) -- not the one that
  // actually covers the most text. A human tagging a longer phrase is
  // always the more useful one to show inline.
  matches.sort((a, b) => a.start - b.start || b.end - b.start - (a.end - a.start));

  const kept: typeof matches = [];
  let cursor = 0;
  for (const m of matches) {
    if (m.start < cursor) {
      unlocated.push(m.group); // overlaps a match already kept -- can't render both inline
      continue;
    }
    kept.push(m);
    cursor = m.end;
  }

  const segments: { text: string; group: ReviewFlag[] | null }[] = [];
  let pos = 0;
  for (const m of kept) {
    if (m.start > pos) segments.push({ text: lineText.slice(pos, m.start), group: null });
    segments.push({ text: lineText.slice(m.start, m.end), group: m.group });
    pos = m.end;
  }
  if (pos < lineText.length) segments.push({ text: lineText.slice(pos), group: null });

  return { segments, unlocated };
}

// The backend snaps every line's y onto a uniform, real pixel-measured
// grid (see backend/app/services/pages_review.py's
// _apply_even_spacing_cadence) -- but that grid's pitch is measured off
// the *source scan*, and a scan can be a few thousand pixels tall. Scaling
// the image down to fit a normal browser column width shrinks that same
// pitch down to just a few rendered pixels -- tighter than even one line
// of normal-sized text can fit in. A line's position has to stay an exact
// multiple of that pitch (no per-line adjustment, ever -- an earlier
// version let an overlong line push itself and everything after it down
// a little to avoid overlapping, which looked like "the spacing is wrong
// again" even though the underlying grid never moved). What actually
// keeps every row exactly on the grid is: text never wraps (see
// `whiteSpace: "nowrap"` below, so a row is always exactly one line
// tall regardless of content length -- it scrolls sideways instead), and
// the font shrinks when the pitch is tight so that one line's own natural
// height still fits inside its slot.
const MIN_FONT_PX = 9;
const MAX_FONT_PX = 14; // matches Mantine's "sm" Text size, the previous fixed size
const LINE_HEIGHT_RATIO = 1.55; // Mantine's default body line-height multiplier
const LINE_PADDING_BLOCK = 2;

function medianGap(values: number[]): number | null {
  if (values.length < 2) return null;
  const diffs: number[] = [];
  for (let i = 1; i < values.length; i++) diffs.push(values[i] - values[i - 1]);
  diffs.sort((a, b) => a - b);
  const mid = Math.floor(diffs.length / 2);
  return diffs.length % 2 ? diffs[mid] : (diffs[mid - 1] + diffs[mid]) / 2;
}

/** Maps a click inside a rendered line (plain text, or text with flagged
 * inline spans -- both are just `fullText` sliced into sibling text
 * nodes, so this still has to work across element boundaries) to an
 * absolute character offset into `fullText`, so clicking to start
 * editing a line can drop the cursor at the point clicked -- especially
 * useful at the end of a long line, which used to always enter edit mode
 * with the cursor wherever the browser's default focus behavior put it.
 * Uses the precise DOM caret APIs where available; falls back to a
 * monospace char-width estimate from the element's own rendered width
 * (also what runs under jsdom in tests, which has neither API).
 */
function clickedCharIndex(e: React.MouseEvent<HTMLElement>, fullText: string): number {
  const container = e.currentTarget;
  const doc = container.ownerDocument as Document & {
    caretRangeFromPoint?: (x: number, y: number) => Range | null;
    caretPositionFromPoint?: (x: number, y: number) => { offsetNode: Node; offset: number } | null;
  };
  let node: Node | null = null;
  let offset = 0;
  if (doc.caretRangeFromPoint) {
    const range = doc.caretRangeFromPoint(e.clientX, e.clientY);
    if (range) {
      node = range.startContainer;
      offset = range.startOffset;
    }
  } else if (doc.caretPositionFromPoint) {
    const pos = doc.caretPositionFromPoint(e.clientX, e.clientY);
    if (pos) {
      node = pos.offsetNode;
      offset = pos.offset;
    }
  }
  if (node) {
    // Node-local offset -> absolute offset: sum the text length of every
    // text node that comes before `node` in document order.
    let absolute = 0;
    const walker = doc.createTreeWalker(container, NodeFilter.SHOW_TEXT);
    let current = walker.nextNode();
    while (current) {
      if (current === node) return Math.max(0, Math.min(fullText.length, absolute + offset));
      absolute += current.textContent?.length ?? 0;
      current = walker.nextNode();
    }
  }
  const rect = container.getBoundingClientRect();
  const charWidth = fullText.length > 0 ? rect.width / fullText.length : 0;
  if (charWidth <= 0) return fullText.length;
  return Math.max(0, Math.min(fullText.length, Math.round((e.clientX - rect.left) / charWidth)));
}

// ISO 639-1, labeled by English name so tagging a word never requires
// knowing a language code -- type "Portug..." and pick it from the list.
// Not the full ISO 639-1 standard (184 codes), but a broad practical set;
// extend it if a real journal needs a language that's missing.
const LANGUAGES: { value: string; label: string }[] = [
  { value: "en", label: "English" },
  { value: "pt", label: "Portuguese" },
  { value: "es", label: "Spanish" },
  { value: "fr", label: "French" },
  { value: "de", label: "German" },
  { value: "it", label: "Italian" },
  { value: "nl", label: "Dutch" },
  { value: "ru", label: "Russian" },
  { value: "zh", label: "Chinese" },
  { value: "ja", label: "Japanese" },
  { value: "ko", label: "Korean" },
  { value: "ar", label: "Arabic" },
  { value: "hi", label: "Hindi" },
  { value: "bn", label: "Bengali" },
  { value: "pa", label: "Punjabi" },
  { value: "ur", label: "Urdu" },
  { value: "fa", label: "Persian" },
  { value: "tr", label: "Turkish" },
  { value: "pl", label: "Polish" },
  { value: "uk", label: "Ukrainian" },
  { value: "ro", label: "Romanian" },
  { value: "el", label: "Greek" },
  { value: "he", label: "Hebrew" },
  { value: "sv", label: "Swedish" },
  { value: "no", label: "Norwegian" },
  { value: "da", label: "Danish" },
  { value: "fi", label: "Finnish" },
  { value: "hu", label: "Hungarian" },
  { value: "cs", label: "Czech" },
  { value: "sk", label: "Slovak" },
  { value: "bg", label: "Bulgarian" },
  { value: "hr", label: "Croatian" },
  { value: "sr", label: "Serbian" },
  { value: "sl", label: "Slovenian" },
  { value: "et", label: "Estonian" },
  { value: "lv", label: "Latvian" },
  { value: "lt", label: "Lithuanian" },
  { value: "is", label: "Icelandic" },
  { value: "ga", label: "Irish" },
  { value: "cy", label: "Welsh" },
  { value: "eu", label: "Basque" },
  { value: "ca", label: "Catalan" },
  { value: "gl", label: "Galician" },
  { value: "sw", label: "Swahili" },
  { value: "am", label: "Amharic" },
  { value: "yo", label: "Yoruba" },
  { value: "ig", label: "Igbo" },
  { value: "ha", label: "Hausa" },
  { value: "zu", label: "Zulu" },
  { value: "xh", label: "Xhosa" },
  { value: "af", label: "Afrikaans" },
  { value: "th", label: "Thai" },
  { value: "vi", label: "Vietnamese" },
  { value: "id", label: "Indonesian" },
  { value: "ms", label: "Malay" },
  { value: "tl", label: "Tagalog" },
  { value: "km", label: "Khmer" },
  { value: "lo", label: "Lao" },
  { value: "my", label: "Burmese" },
  { value: "ne", label: "Nepali" },
  { value: "si", label: "Sinhala" },
  { value: "ta", label: "Tamil" },
  { value: "te", label: "Telugu" },
  { value: "ml", label: "Malayalam" },
  { value: "kn", label: "Kannada" },
  { value: "mr", label: "Marathi" },
  { value: "gu", label: "Gujarati" },
  { value: "ka", label: "Georgian" },
  { value: "hy", label: "Armenian" },
  { value: "az", label: "Azerbaijani" },
  { value: "kk", label: "Kazakh" },
  { value: "uz", label: "Uzbek" },
  { value: "mn", label: "Mongolian" },
  { value: "bo", label: "Tibetan" },
  { value: "ps", label: "Pashto" },
  { value: "so", label: "Somali" },
];

function languageName(code: string | null | undefined): string | null {
  return LANGUAGES.find((l) => l.value === code)?.label ?? code ?? null;
}

/** Searchable, filter-as-you-type language picker -- selecting an option
 * both confirms it and fires `onSelect` right away (no separate confirm
 * button): there's nothing to double-check about which language was
 * picked once it's named rather than typed as a bare code.
 */
function LanguageSelect({
  value,
  onSelect,
  placeholder = "Search language...",
}: {
  value?: string | null;
  onSelect: (code: string) => void;
  placeholder?: string;
}) {
  return (
    <Select
      size="xs"
      placeholder={placeholder}
      data={LANGUAGES}
      searchable
      nothingFoundMessage="No matching language"
      value={value ?? null}
      onChange={(code) => {
        if (code) onSelect(code);
      }}
      w={170}
    />
  );
}

function flagKindLabel(kind: string): string {
  if (kind === "struck") return "Struck through: ";
  if (kind === "awkward") return "Reads awkwardly: ";
  if (kind === "non_english") return "Non-English: ";
  return "Uncertain: ";
}

function FlagPopover({
  flags,
  label,
  lineText,
  isOpen,
  onOpenChange,
  onResolve,
  fontSizePx,
}: {
  // Two or more independent flags can land on the very same word/phrase
  // (an "uncertain spelling" flag and a separate "reads awkwardly" flag,
  // say) -- grouped by their overlapping bbox (see groupOverlappingFlags),
  // so one popover shows every reason and one chosen replacement resolves
  // all of them at once, instead of the second flag being stranded
  // (unable to ever locate its own now-superseded wording) once the first
  // one's resolution changes the line.
  flags: ReviewFlag[];
  label?: React.ReactNode;
  // The text actually in the line where this group was located (which
  // can differ from any member's own `text`, see the call site) -- what
  // the edit box starts with. Absent for an unanchored group.
  lineText?: string;
  isOpen: boolean;
  onOpenChange: (open: boolean) => void;
  // null replacement = accept as-is. lang is independent of it: a code
  // tags the word as that language, null removes its tag, undefined
  // leaves the tag alone.
  onResolve: (replacement: string | null, lang?: string | null) => void;
  // Matches the ambient line text's own (dynamically-shrunk) size --
  // without this, this span renders at Mantine Text's default size
  // instead, which is taller than a shrunk line's text and inflates just
  // *that* line's rendered height, even though its position is still an
  // exact multiple of the page's uniform pitch. Confirmed as exactly what
  // was producing uneven-looking gaps that were only ever around a
  // flagged word.
  fontSizePx: number;
}) {
  // The edit box starts as what's already in the line, so accepting it
  // unchanged *is* "accept as-is" (no separate button for that) -- and
  // goes back to that each time the popover opens, in case the line was
  // edited since.
  const initialText = lineText ?? flags[0].text;
  const [customText, setCustomText] = useState(initialText);
  useEffect(() => {
    if (isOpen) setCustomText(initialText);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [isOpen]);
  const unchanged = customText === initialText;
  // A group that couldn't be found in its line (the ⚠ ones, or a line
  // that doesn't exist at all): a replacement would have nowhere to go --
  // it used to update only the flag's own record, silently leaving the
  // line as it was (confirmed live on f2181979, where a typed note ended
  // up stored on the flag and never in the text). So only accepting it
  // is offered; changing the text means editing the line itself.
  const anchored = lineText !== undefined;
  const submitCustomText = () => onResolve(unchanged ? null : customText);
  // Picking an alternative fills the edit box (and the box's button
  // applies it), rather than applying it outright -- so the box always
  // shows exactly what will go into the line, and a picked alternative
  // can still be touched up before applying.
  const customInputRef = useRef<HTMLInputElement>(null);
  const pickAlternative = (alt: string) => {
    setCustomText(alt);
    customInputRef.current?.focus();
  };
  // Prefills from whichever member already has a language tagged -- a
  // model-detected "non_english" flag, or any flag a human tagged earlier.
  const [langValue, setLangValue] = useState<string | null>(flags.find((f) => f.lang)?.lang ?? null);
  // `every` (not `some`): only a *purely* struck-through group hides the
  // normal accept/alts UI entirely (see below) -- a group that's struck
  // *and* something else (e.g. the model also flagged the same
  // placeholder text as "uncertain", with its own alt guesses) still
  // needs the Remove option, which `hasStruck` covers instead. Confirmed
  // live on page f05fd8fe: a struck + uncertain pair landed on the same
  // placeholder text, `isStruck` (then `every`-based, with no `hasStruck`
  // fallback) was false, so the Remove button never rendered at all and
  // "[struck word]" got committed into the final text verbatim.
  const isStruck = flags.every((f) => f.kind === "struck");
  const hasStruck = flags.some((f) => f.kind === "struck");
  // Only a still-undecided crossed-out word is drawn crossed out: once
  // it's kept ("Keep anyway", or any other resolution), it's a real word
  // in the text and looks like any other resolved flag (confirmed live on
  // f2181979: a kept "that missionaries" still showed struck through).
  const showStruck = flags.some((f) => f.kind === "struck" && f.status === "open");

  // "A" accepts as-is (for a crossed-out word: keeps it) while this
  // popover is open -- except while typing in a field (the edit box, the
  // language search), where "a" is just a letter.
  const onResolveRef = useRef(onResolve);
  onResolveRef.current = onResolve;
  useEffect(() => {
    if (!isOpen) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key.toLowerCase() !== "a" || e.ctrlKey || e.metaKey || e.altKey) return;
      const target = e.target as HTMLElement | null;
      if (target && (["INPUT", "TEXTAREA", "SELECT"].includes(target.tagName) || target.isContentEditable)) return;
      e.preventDefault();
      onResolveRef.current(null);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [isOpen]);
  const allResolved = flags.every((f) => f.status !== "open");
  const isTaggedNonEnglish = flags.some((f) => f.lang);
  const color = allResolved
    ? isTaggedNonEnglish
      ? FLAG_COLOR.resolvedNonEnglish
      : FLAG_COLOR.resolved
    : isOpen
      ? FLAG_COLOR.active
      : hasStruck
        ? FLAG_COLOR.struck
        : FLAG_COLOR.open;
  // A single flag's own options are unchanged from before grouping existed
  // (just its own alts). A merged group also offers each member's own
  // `text` as an option -- e.g. "Funnel Singing" (one member's reading)
  // sits alongside "Fennel Singing" (another member's alt) as equally
  // valid choices for the one shared replacement.
  const altOptions = flags.length === 1 ? flags[0].alts : Array.from(new Set(flags.flatMap((f) => [f.text, ...f.alts])));

  return (
    <Popover opened={isOpen} onChange={onOpenChange} withArrow shadow="md" position="bottom-start">
      <Popover.Target>
        <Text
          span
          onClick={(e) => {
            e.stopPropagation();
            onOpenChange(!isOpen);
          }}
          style={{
            backgroundColor: `var(--mantine-color-${color}-2)`,
            // A struck-through word in the handwriting gets an actual
            // strikethrough here too -- immediately readable as "this was
            // crossed out," rather than looking like just another
            // uncertain/awkward highlight the same yellow underline gives.
            borderBottom: showStruck ? undefined : `2px solid var(--mantine-color-${color}-6)`,
            textDecoration: showStruck ? `line-through 2px var(--mantine-color-${color}-7)` : undefined,
            cursor: "pointer",
            borderRadius: 2,
            fontSize: fontSizePx,
            lineHeight: LINE_HEIGHT_RATIO,
          }}
        >
          {label ?? flags[0].text}
        </Text>
      </Popover.Target>
      <Popover.Dropdown onClick={(e) => e.stopPropagation()}>
        <Stack gap="xs" w={260}>
          {flags.map((f) => (
            <Text key={f.id} size="xs" c="dimmed">
              {f.kind === "non_english" && !f.lang ? (
                "Detected as non-English (tag removed)"
              ) : (
                <>
                  {flagKindLabel(f.kind)}
                  {f.kind === "non_english" && f.lang ? languageName(f.lang) : f.reason}
                </>
              )}
            </Text>
          ))}
          {hasStruck && (
            <Group gap="xs">
              <Button size="xs" color={FLAG_COLOR.struck} onClick={() => onResolve("")}>
                Remove
              </Button>
              {isStruck && (
                <Button size="xs" variant="light" onClick={() => onResolve(null)}>
                  Keep anyway
                </Button>
              )}
            </Group>
          )}
          {!isStruck && !anchored && (
            <>
              <Text size="xs">
                This isn't in the line as written any more. If the line still needs changing, edit the line itself.
              </Text>
              <Group gap="xs">
                <Button size="xs" onClick={() => onResolve(null)}>
                  Accept as-is
                </Button>
              </Group>
            </>
          )}
          {!isStruck && anchored && (
            <>
              {altOptions.length > 0 && (
                <Group gap="xs">
                  {altOptions.map((alt) => (
                    <Button
                      key={alt}
                      size="xs"
                      variant={customText === alt ? "filled" : "outline"}
                      onClick={() => pickAlternative(alt)}
                    >
                      {alt}
                    </Button>
                  ))}
                </Group>
              )}
              <Group gap="xs">
                <TextInput
                  ref={customInputRef}
                  size="xs"
                  value={customText}
                  onChange={(e) => setCustomText(e.currentTarget.value)}
                  onKeyDown={(e) => {
                    if (e.key === "Enter") submitCustomText();
                  }}
                  flex={1}
                />
                <Button size="xs" onClick={submitCustomText}>
                  {unchanged ? "Accept as-is" : "Use this"}
                </Button>
              </Group>
              {/* Confirming the spelling is fine and noting it's actually a
                  different language are independent -- this doesn't touch
                  the text at all, just tags it (and marks the flag
                  resolved, same as "Accept as-is") the instant a language
                  is picked. */}
              <Group gap="xs" align="center">
                <Text size="xs" c="dimmed">
                  Non-English?
                </Text>
                <LanguageSelect
                  value={langValue}
                  onSelect={(code) => {
                    setLangValue(code);
                    onResolve(null, code);
                  }}
                />
                {langValue && (
                  <Button
                    size="compact-xs"
                    variant="subtle"
                    color="gray"
                    onClick={() => {
                      setLangValue(null);
                      onResolve(null, null);
                    }}
                  >
                    Remove tag
                  </Button>
                )}
              </Group>
            </>
          )}
          <Text size="xs" c="dimmed">
            Press <Kbd size="xs">A</Kbd> to {isStruck ? "keep it" : "accept as-is"}
          </Text>
        </Stack>
      </Popover.Dropdown>
    </Popover>
  );
}

/** One line's whole row -- its edit/display text, its flag popovers, its
 * date chip, its insert/paragraph/remove buttons. Wrapped in `memo`
 * because it's the thing that actually makes the review screen fast:
 * confirmed via profiler (2026-12-15) that the real cost on this screen
 * was never the fuzzy-match code, it was Mantine's own per-component
 * style-prop extraction (`extractStyleProps`/`filterProps`) running for
 * every line's several Mantine components on every single render of
 * this whole list -- clicking one flag's popover, or typing into one
 * line, re-ran that for every OTHER line too, with nothing isolating
 * them from each other. `memo`'s shallow prop comparison only pays off
 * if every prop below is either a primitive or something that's
 * genuinely unchanged by reference when this line's own data hasn't
 * changed -- see TranscriptionReview's own comment on why its handlers
 * are all `useCallback`'d with refs instead of closing over state
 * directly, and why `layout`/`activeGroupKey`/`langTagText` are each
 * narrowed down to "null unless this is actually about ME" before
 * being passed in, rather than passing the raw whole-page state through.
 */
const Line = memo(function Line({
  line,
  layout,
  isEditing,
  top,
  fontSizePx,
  lineMarker,
  lineCandidate,
  activeGroupKey,
  langTagText,
  editingInputRef,
  liveEditTextRef,
  onSetActiveGroup,
  onResolveGroup,
  onStartEdit,
  onCommitEdit,
  onStartLangTag,
  onSelectLangTag,
  onInsertBefore,
  onToggleNewParagraph,
  onRemoveLine,
  onConfirmDateMarker,
  onRemoveDateMarker,
  onDismissCandidate,
}: {
  line: ReviewLine;
  layout: { segments: { text: string; group: ReviewFlag[] | null }[]; unlocated: ReviewFlag[][] } | undefined;
  isEditing: boolean;
  top: number | null;
  fontSizePx: number;
  lineMarker: DateMarker | null;
  lineCandidate: DateCandidate | null;
  activeGroupKey: string | null;
  langTagText: string | null;
  editingInputRef: React.RefObject<HTMLInputElement>;
  liveEditTextRef: React.MutableRefObject<string | null>;
  onSetActiveGroup: (key: string | null) => void;
  onResolveGroup: (group: ReviewFlag[], replacement: string | null, lang?: string | null) => void;
  onStartEdit: (n: number, lineText: string, e: React.MouseEvent<HTMLElement>) => void;
  onCommitEdit: (n: number) => void;
  onStartLangTag: (n: number, text: string) => void;
  onSelectLangTag: (n: number, text: string, code: string) => void;
  onInsertBefore: (n: number) => void;
  onToggleNewParagraph: (n: number) => void;
  onRemoveLine: (n: number) => void;
  onConfirmDateMarker: (n: number, iso: string, rawText: string | null) => void;
  onRemoveDateMarker: (markerId: string) => void;
  onDismissCandidate: (n: number) => void;
}) {
  let content: React.ReactNode = line.text;
  if (!isEditing && layout) {
    content = (
      <>
        {layout.segments.map((seg, idx) =>
          seg.group ? (
            <FlagPopover
              key={groupKey(seg.group)}
              flags={seg.group}
              // The matched text (seg.text), not any one member's own
              // text -- they can genuinely differ (see
              // anchorTextForCandidates: a group can be located via
              // one member's alt instead of any member's own text),
              // and what's shown inline has to be what's really in
              // the line, not necessarily what the model originally
              // flagged.
              label={seg.text}
              lineText={seg.text}
              isOpen={activeGroupKey === groupKey(seg.group)}
              onOpenChange={(open) => onSetActiveGroup(open ? groupKey(seg.group!) : null)}
              onResolve={(replacement, lang) => onResolveGroup(seg.group!, replacement, lang)}
              fontSizePx={fontSizePx}
            />
          ) : (
            <span key={idx}>{seg.text}</span>
          )
        )}
        {/* Only flags still waiting for a decision: one already resolved
            needs nothing more, and once the line has been edited its
            original wording often isn't there to find any more -- that's
            expected, not a problem to flag (confirmed live on f2181979). */}
        {layout.unlocated
          .filter((group) => group.some((f) => f.status === "open"))
          .map((group) => (
          <FlagPopover
            key={groupKey(group)}
            flags={group}
            label={
              <>
                &nbsp;⚠&nbsp;{Array.from(new Set(group.map((f) => f.text))).join(" / ")}&nbsp;
              </>
            }
            isOpen={activeGroupKey === groupKey(group)}
            onOpenChange={(open) => onSetActiveGroup(open ? groupKey(group) : null)}
            onResolve={(replacement, lang) => onResolveGroup(group, replacement, lang)}
            fontSizePx={fontSizePx}
          />
        ))}
      </>
    );
  }

  return (
    <Box
      pos={top !== null ? "absolute" : "static"}
      // width is the column's own full width for a line with no flags
      // (nothing to interact with past the visible edge), but an
      // *unwrapped* line needs to size to its own text instead -- a
      // width:100% box can't be scrolled into by the ancestor's
      // overflow-x, since nothing about it would ever report being
      // wider than the column.
      style={{
        top: top ?? undefined,
        width: "max-content",
        minWidth: "100%",
        // Visual cue only (doesn't shift the line's own anchor
        // position, since that has to stay an exact multiple of the
        // page's uniform pitch) -- lets a reviewer confirm at a glance
        // whether a paragraph break the model detected actually lines
        // up with one on the page.
        paddingLeft: line.new_paragraph ? 20 : 0,
      }}
    >
      <Group gap={2} wrap="nowrap" align="flex-start">
        <Button
          size="compact-xs"
          variant="subtle"
          color="gray"
          title="Insert a line above this one (e.g. a date the transcription missed)"
          style={{ opacity: 0.35, minWidth: 18, padding: 0, fontSize: 11 }}
          onClick={() => onInsertBefore(line.n)}
        >
          +↑
        </Button>
        <Button
          size="compact-xs"
          variant={line.new_paragraph ? "light" : "subtle"}
          color={line.new_paragraph ? "blue" : "gray"}
          title={
            line.new_paragraph
              ? "Starts a new paragraph here -- click to merge with the previous line's paragraph"
              : "Continues the previous line's paragraph -- click to start a new paragraph here"
          }
          style={{ opacity: line.new_paragraph ? 0.7 : 0.35, minWidth: 18, padding: 0, fontSize: 11 }}
          onClick={() => onToggleNewParagraph(line.n)}
        >
          ¶
        </Button>
        {line.inserted && (
          <Button
            size="compact-xs"
            variant="subtle"
            color="red"
            title="Remove this inserted line (e.g. an accidental duplicate)"
            style={{ opacity: 0.35, minWidth: 18, padding: 0, fontSize: 11 }}
            onClick={() => onRemoveLine(line.n)}
          >
            ×
          </Button>
        )}
        {isEditing ? (
          <Group gap={4} wrap="nowrap" align="flex-start">
            <TextInput
              autoFocus
              ref={editingInputRef}
              // Uncontrolled: typing writes to a plain ref (liveEditTextRef),
              // never to React state, so a keystroke here causes literally
              // zero re-renders anywhere -- not even of this Line. The
              // text is only read back out of that ref once editing ends,
              // in commitLineEdit/selectLangTag. Confirmed live
              // (2026-12-14): even with every line isolated into its own
              // memoized component, routing every keystroke through
              // setLines on the parent still re-rendered the whole page's
              // other, non-Line chrome (the queue sidebar, toolbar, etc.)
              // on every character typed.
              defaultValue={line.text}
              onChange={(e) => {
                liveEditTextRef.current = e.currentTarget.value;
              }}
              onBlur={() => {
                // Mid-tag-flow for this line (the language dropdown is
                // open) -- don't exit edit mode out from under it just
                // because focus moved from this input to that
                // dropdown. onSelect exits edit mode itself once
                // tagging actually completes.
                if (langTagText !== null) return;
                onCommitEdit(line.n);
              }}
              onKeyDown={(e) => {
                if (e.key !== "Enter") return;
                onCommitEdit(line.n);
              }}
              // `ch` is exactly one character's width in a monospace
              // font, so this sizes the input to (approximately) the
              // line's own length instead of whatever small default
              // width a bare <input> gets inside a flex row -- without
              // this, the edit box used to end noticeably short of
              // where the line's own text actually ends.
              w={`${Math.max(line.text.length + 2, 10)}ch`}
              styles={{ input: { fontFamily: "monospace", fontSize: fontSizePx, minHeight: "unset", height: "auto", whiteSpace: "nowrap" } }}
            />
            {/* Select a word/phrase in the box above, then this --
                tags arbitrary text as non-English independent of
                whatever flags (if any) already exist on this line.
                onMouseDown prevents the default focus change a button
                click would otherwise cause, so the input never blurs
                and its selection survives long enough for the click
                handler to read it. No separate Popover wrapping the
                picker below -- Select already floats its own dropdown,
                and nesting it inside another floating-UI component
                (Popover) made the two components' independent "click
                outside closes me" detection race each other: picking
                an option rendered the Select's own portal looked like
                an *outside* click to the wrapping Popover, which
                closed (and reset the pending-tag state) a tick before
                the Select's own onChange ran. */}
            <Button
              size="xs"
              variant="subtle"
              title="Tag selected text as non-English"
              onMouseDown={(e) => {
                e.preventDefault();
                const input = editingInputRef.current;
                if (!input) return;
                const start = input.selectionStart ?? 0;
                const end = input.selectionEnd ?? 0;
                if (start === end) return;
                onStartLangTag(line.n, input.value.slice(start, end));
              }}
            >
              🌐
            </Button>
            {langTagText !== null && (
              <Group gap="xs" wrap="nowrap" align="center">
                <Text size="xs" c="dimmed">
                  Tag "{langTagText}" as:
                </Text>
                <LanguageSelect value={null} onSelect={(code) => onSelectLangTag(line.n, langTagText, code)} />
              </Group>
            )}
          </Group>
        ) : (
          <Text
            style={{
              fontFamily: "monospace",
              fontSize: fontSizePx,
              lineHeight: LINE_HEIGHT_RATIO,
              cursor: "text",
              paddingBlock: LINE_PADDING_BLOCK,
              whiteSpace: "nowrap",
            }}
            onClick={(e) => onStartEdit(line.n, line.text, e)}
          >
            {content}
          </Text>
        )}
        <DateChip
          marker={lineMarker}
          candidate={lineCandidate}
          onConfirm={(iso, rawText) => onConfirmDateMarker(line.n, iso, rawText)}
          onRemove={() => lineMarker && onRemoveDateMarker(lineMarker.id)}
          onDismiss={() => onDismissCandidate(line.n)}
        />
      </Group>
    </Box>
  );
});

/** A confirmed date, a detected-but-unconfirmed candidate, or (with
 * neither) a dim manual-entry affordance -- shown as a small chip after
 * a line's text. Green once a human has confirmed it (a DateMarker
 * exists), blue/orange while it's still just a detected candidate
 * ("ambiguous" orange for e.g. 03/04, which could be March 4 or April
 * 3 -- the detector refuses to guess which), or a faint outline with no
 * marker/candidate at all so a date can still be entered by hand on any
 * line -- the detector's month/number tables won't catch every real
 * format on every page. Clicking opens a popover to confirm, edit to a
 * different date, dismiss a candidate that isn't really a date, or
 * remove an existing marker.
 */
function DateChip({
  marker,
  candidate,
  onConfirm,
  onRemove,
  onDismiss,
}: {
  marker: DateMarker | null;
  candidate: DateCandidate | null;
  onConfirm: (iso: string, rawText: string | null) => void;
  onRemove: () => void;
  onDismiss: () => void;
}) {
  const [opened, setOpened] = useState(false);
  const [draft, setDraft] = useState("");

  const color = marker
    ? "green"
    : candidate?.confidence === "ambiguous" || candidate?.weekday_note
      ? "orange"
      : candidate
        ? "blue"
        : "gray";
  const label = marker ? marker.date : candidate?.iso ?? (candidate ? "date?" : "+ date");

  const toggle = () => {
    setOpened((o) => {
      if (!o) setDraft(marker?.date ?? candidate?.iso ?? "");
      return !o;
    });
  };

  return (
    <Popover opened={opened} onChange={setOpened} withinPortal>
      <Popover.Target>
        <Badge
          ml={6}
          size="sm"
          variant={marker ? "filled" : candidate ? "dot" : "outline"}
          color={color}
          style={{ cursor: "pointer", flexShrink: 0, opacity: marker || candidate ? 1 : 0.4 }}
          onClick={toggle}
        >
          📅 {label}
        </Badge>
      </Popover.Target>
      <Popover.Dropdown>
        <Stack gap="xs" w={220}>
          {candidate && !marker && (
            <Text size="xs" c="dimmed">
              Detected from "{candidate.raw}"
            </Text>
          )}
          {candidate?.weekday_note && !marker && (
            <Text size="xs" c="orange">
              ⚠ {candidate.weekday_note}
            </Text>
          )}
          {candidate?.confidence === "ambiguous" && candidate.ambiguous_isos && !marker && (
            <Group gap="xs">
              {candidate.ambiguous_isos.map((iso) => (
                <Button key={iso} size="xs" variant="light" onClick={() => { onConfirm(iso, candidate.raw); setOpened(false); }}>
                  {iso}
                </Button>
              ))}
            </Group>
          )}
          <Group gap="xs" wrap="nowrap">
            <TextInput size="xs" type="date" value={draft} onChange={(e) => setDraft(e.currentTarget.value)} flex={1} />
            <Button
              size="xs"
              onClick={() => {
                if (!draft) return;
                onConfirm(draft, candidate?.raw ?? marker?.raw_text ?? null);
                setOpened(false);
              }}
            >
              {marker ? "Update" : "Confirm"}
            </Button>
          </Group>
          {marker && (
            <Button size="xs" color="red" variant="subtle" onClick={() => { onRemove(); setOpened(false); }}>
              Remove marker
            </Button>
          )}
          {candidate && !marker && (
            <Button size="xs" color="gray" variant="subtle" onClick={() => { onDismiss(); setOpened(false); }}>
              Not a date
            </Button>
          )}
        </Stack>
      </Popover.Dropdown>
    </Popover>
  );
}

// A page this window can't change any more (see LostPage): the whole
// page area -- scan, text, flags -- goes grey and faint, so an inactive
// window is obvious at a glance, not just from the banner. Still there to
// read (and copy, via "Copy my version"), but nothing on it is clickable.
const LOCKED_STYLE: React.CSSProperties = { pointerEvents: "none", opacity: 0.35, filter: "grayscale(1)" };

function SaveStatusIndicator({
  state,
  onRetry,
}: {
  state: { status: SaveStatus; message?: string; pageId?: string };
  onRetry: () => void;
}) {
  switch (state.status) {
    case "saving":
      return (
        <Text size="sm" c="dimmed" data-testid="save-status">
          Saving…
        </Text>
      );
    case "saved":
      return (
        <Text size="sm" c="dimmed" data-testid="save-status">
          All changes saved
        </Text>
      );
    case "retrying":
      return (
        <Group gap={6} wrap="nowrap" data-testid="save-status">
          <Text size="sm" c="orange" title={state.message}>
            Not saved, retrying…
          </Text>
          <Button size="compact-xs" variant="light" color="orange" onClick={onRetry}>
            Retry now
          </Button>
        </Group>
      );
    case "failed":
      return (
        <Text size="sm" c="red" maw={360} data-testid="save-status">
          Couldn't save page {state.pageId?.slice(0, 8)}: {state.message}
        </Text>
      );
    default:
      return null;
  }
}

// Where the neighbouring pages' words go (see NeighborLine): one line-gap
// above the first line and below the last, as if they were two more
// lines. If the first line sits too close to the top of the scan for
// that, `shift` moves the scan and every line down by the difference,
// keeping the lines level with the scan. `before`/`after` are null when
// the lines aren't positioned against the scan (no OCR): then the words
// simply flow before and after them.
export function neighborPlacement(
  lineTops: (number | null)[],
  pitch: number,
  hasBefore: boolean
): { shift: number; before: number | null; after: number | null } {
  const placed = lineTops.filter((top): top is number => top !== null);
  if (placed.length === 0) return { shift: 0, before: null, after: null };
  const first = Math.min(...placed);
  const last = Math.max(...placed);
  const shift = hasBefore ? Math.max(0, Math.ceil(pitch - first)) : 0;
  return { shift, before: first + shift - pitch, after: last + shift + pitch };
}

// The last words of the page before ("before", above the first line) or
// the first words of the page after ("after", below the last line), laid
// out like a line but read-only: context for whether the first line
// carries on the previous page's sentence -- the paragraph mark that
// decides how stitch joins pages. Just the words; which page they're from
// and whether it's reviewed is in the tooltip. Nothing at all when there's
// no neighbour or it has no words yet.
function NeighborLine({
  neighbor,
  where,
  top,
  fontSizePx,
}: {
  neighbor: PageNeighbor | null | undefined;
  where: "before" | "after";
  top: number | null;
  fontSizePx: number;
}) {
  if (!neighbor || neighbor.source === "none" || !neighbor.text) return null;
  const words = where === "before" ? `${neighbor.cut ? "…" : ""}${neighbor.text}` : `${neighbor.text}${neighbor.cut ? "…" : ""}`;
  const note =
    neighbor.source === "transcribed" ? ", not reviewed yet" : neighbor.source === "ocr" ? ", a rough reading by Vision OCR (not transcribed yet)" : "";
  return (
    <Box
      pos={top !== null ? "absolute" : "static"}
      style={{ top: top ?? undefined, width: "max-content", minWidth: "100%" }}
      data-testid={`neighbor-${where}`}
    >
      <Group gap={2} wrap="nowrap" align="flex-start">
        {/* Where a line's +↑ and ¶ buttons sit, so the words start where the lines' text does. */}
        <Box w={18} />
        <Box w={18} />
        <Text
          c="dimmed"
          fs="italic"
          title={`${where === "before" ? "End" : "Start"} of page ${neighbor.page_seq}${note} -- shown for context, not part of this page`}
          style={{
            fontFamily: "monospace",
            fontSize: fontSizePx,
            lineHeight: LINE_HEIGHT_RATIO,
            paddingBlock: LINE_PADDING_BLOCK,
            whiteSpace: "nowrap",
          }}
        >
          {words}
        </Text>
      </Group>
    </Box>
  );
}

export default function TranscriptionReview() {
  const { projectId } = useParams();
  const navigate = useNavigate();
  const [queue, setQueue] = useState<
    {
      page_id: string;
      open_flags: number;
      model: string | null;
      leased_by?: string | null;
      leased_by_name?: string | null;
      leased_here?: boolean;
    }[]
  >([]);
  const [myUserId, setMyUserId] = useState<string | null>(null);
  useEffect(() => {
    api.me().then((me) => setMyUserId(me.id));
  }, []);
  const [current, setCurrent] = useState<ReviewPage | null>(null);
  const [lines, setLines] = useState<ReviewLine[]>([]);
  const [flags, setFlags] = useState<ReviewFlag[]>([]);
  // The anchor-matching work (layoutLineFlags, whose fuzzy-match
  // fallback runs a Levenshtein comparison of every word on a line
  // against every flag's candidate text) happens ONCE per page load,
  // right here, and the RESULT is what every render reads -- never
  // layoutLineFlags itself, and never even flags.filter() for a given
  // line, during render. A ref-based lazy cache (checked during render)
  // was tried before this and still didn't fix it: computing that
  // cache's own key every render still meant filtering the *entire*
  // flags array and building a string for every flagged line, on every
  // single render, popover-open included -- real cost on a page with
  // many flags, cache hit or not. This instead is real state, computed
  // once in openPage below and patched surgically (recomputing only
  // the ONE line that actually changed) by resolveFlagGroup and the
  // non-English tagging flow -- rendering a line is a single Map.get(),
  // nothing more.
  const [lineLayout, setLineLayout] = useState<Map<number, { segments: { text: string; group: ReviewFlag[] | null }[]; unlocated: ReviewFlag[][] }>>(new Map());

  const computeLineLayouts = (lns: ReviewLine[], flgs: ReviewFlag[]) => {
    const map = new Map<number, { segments: { text: string; group: ReviewFlag[] | null }[]; unlocated: ReviewFlag[][] }>();
    for (const line of lns) {
      const lineFlags = flgs.filter((f) => f.line === line.n && f.text !== "");
      if (lineFlags.length) map.set(line.n, layoutLineFlags(line.text, lineFlags));
    }
    return map;
  };

  // Recomputes just one line's entry (its text or its flags actually
  // changed) and patches it into the existing map -- every other line's
  // already-computed entry is reused untouched, by reference.
  const patchLineLayout = (lineN: number, lns: ReviewLine[], flgs: ReviewFlag[]) => {
    const line = lns.find((l) => l.n === lineN);
    setLineLayout((prev) => {
      const next = new Map(prev);
      const lineFlags = line ? flgs.filter((f) => f.line === lineN && f.text !== "") : [];
      if (line && lineFlags.length) next.set(lineN, layoutLineFlags(line.text, lineFlags));
      else next.delete(lineN);
      return next;
    });
  };
  const [dateMarkers, setDateMarkers] = useState<DateMarker[]>([]);
  const [dateCandidates, setDateCandidates] = useState<DateCandidate[]>([]);
  // Session-only: a candidate the human looked at and decided isn't
  // really a date, without creating a marker for it. Not persisted --
  // nothing is stored for "this isn't a date," so re-opening the page
  // later re-runs detection and asks again. Reset on every openPage.
  const [dismissedCandidateLines, setDismissedCandidateLines] = useState<Set<number>>(new Set());
  const [editingLineN, setEditingLineN] = useState<number | null>(null);
  const [activeFlagId, setActiveFlagId] = useState<string | null>(null);
  const [imgNaturalSize, setImgNaturalSize] = useState<{ w: number; h: number } | null>(null);
  const [imgRenderedSize, setImgRenderedSize] = useState<{ w: number; h: number } | null>(null);
  // The page whose picture failed to load, if any -- keyed by page so
  // moving to another page needs no reset.
  const [imgFailedFor, setImgFailedFor] = useState<string | null>(null);
  const imgRef = useRef<HTMLImageElement>(null);
  // Standalone non-English tagging: select a substring in the line being
  // edited, then the 🌐 button reads it straight off the input element
  // (selectionStart/End), independent of whatever flags already exist.
  const editingInputRef = useRef<HTMLInputElement | null>(null);
  // The edit box's live text, kept as a plain ref (never a state value)
  // so a keystroke writes here instead of through React at all -- no
  // render, not even of Line. Reading editingInputRef.current.value
  // directly looked equivalent but isn't: on an unmount (navigating away
  // mid-edit, see the cleanup effect below), React detaches/nulls DOM
  // refs before -- not after -- that effect's cleanup runs, so the input
  // element is already gone by the time it'd be read. This ref is just a
  // plain object, untouched by that teardown.
  const liveEditTextRef = useRef<string | null>(null);
  const [langTagPrompt, setLangTagPrompt] = useState<{ lineN: number; text: string } | null>(null);
  // Set by the click that starts editing a line (see clickedCharIndex),
  // applied once the TextInput actually mounts -- autoFocus alone would
  // otherwise leave the cursor wherever the browser's own default focus
  // behavior puts it, not where the line was actually clicked.
  const pendingCursorPosRef = useRef<number | null>(null);
  useActivityHeartbeat(projectId ?? null);

  // Save status for the indicator next to "Save & mark reviewed" (see
  // PageTextSaver), and the page this reviewer has lost to someone else
  // (a 409 from a save, a flag/date change, or the lease refresh) -- that
  // page goes read-only with a banner instead of silently dropping edits.
  const [saveState, setSaveState] = useState<{ status: SaveStatus; message?: string; pageId?: string }>({ status: "idle" });
  const [lostPage, setLostPage] = useState<LostPage | null>(null);
  const lostPageRef = useRef(lostPage);
  lostPageRef.current = lostPage;
  // Replaced every render (see the assignment further down) so the
  // saver's callbacks, created once, always reach the current closure.
  const onLeaseLostRef = useRef<(pageId: string, message: string, code?: string, changeRejected?: boolean) => void>(
    () => undefined
  );
  const saverRef = useRef<PageTextSaver | null>(null);
  if (saverRef.current === null) {
    saverRef.current = new PageTextSaver(
      (pid, pageId, payload, baseVersion) => api.updatePageText(pid, pageId, payload.lines, payload.markReviewed, baseVersion),
      {
        onStatus: (status, detail) => setSaveState({ status, message: detail.message, pageId: detail.pageId }),
        onConflict: (pageId, message, code) => onLeaseLostRef.current(pageId, message, code, true),
      }
    );
  }
  const saver = saverRef.current;

  // Messages to/from this reviewer's other review windows in the same
  // browser (see utils/reviewChannel.ts). Created in an effect, not
  // inline like the saver, so StrictMode's simulated unmount/remount
  // closes and reopens it cleanly.
  const channelRef = useRef<ReviewChannel | null>(null);
  const onChannelMessageRef = useRef<(msg: ReviewMessage) => void>(() => undefined);
  useEffect(() => {
    const channel = new ReviewChannel(REVIEW_WINDOW_ID);
    channelRef.current = channel;
    channel.subscribe((msg) => onChannelMessageRef.current(msg));
    return () => {
      channel.close();
      if (channelRef.current === channel) channelRef.current = null;
    };
  }, []);

  useEffect(() => {
    if (editingLineN === null || pendingCursorPosRef.current === null) return;
    const pos = pendingCursorPosRef.current;
    pendingCursorPosRef.current = null;
    editingInputRef.current?.setSelectionRange(pos, pos);
  }, [editingLineN]);

  // Kept current every render so the unmount effect below (whose own
  // closure is fixed at mount time) can still see the latest values --
  // confirmed a real gap: openPage's autosave-before-switch only covers
  // clicking a different page *within this same screen*. Navigating away
  // from the Review route entirely (to a different part of the app and
  // back) unmounts this component instead, with no guarantee a blur
  // event fires in time to save first.
  const editingLineNRef = useRef(editingLineN);
  const linesRef = useRef(lines);
  const currentRef = useRef(current);
  const projectIdRef = useRef(projectId);
  const dateMarkersRef = useRef(dateMarkers);
  const flagsRef = useRef(flags);
  const queueRef = useRef(queue);
  editingLineNRef.current = editingLineN;
  linesRef.current = lines;
  currentRef.current = current;
  projectIdRef.current = projectId;
  dateMarkersRef.current = dateMarkers;
  flagsRef.current = flags;
  queueRef.current = queue;

  // Mouse/key/scroll/touch activity, as a timestamp -- the idle exit
  // below reads it (that's what lets go of a page nobody's working on;
  // the backend's LEASE_TTL is only the backstop for a window that
  // vanished without letting go).
  const lastActivityAtRef = useRef(Date.now());

  // Refreshes this window's lease on the page on screen and checks that
  // the page's text hasn't changed under it. Run once a minute while the
  // reviewer is active, and whenever this window comes back to the front
  // -- the moment someone would start typing into a window that may have
  // lost its page while they were elsewhere (another reviewer took it, or
  // they opened it in a window in another browser/device; windows in the
  // same browser hear about it instantly, see utils/reviewChannel.ts).
  // Either way the page locks before they type, rather than on their
  // first save.
  const checkHoldRef = useRef<() => void>(() => undefined);
  checkHoldRef.current = () => {
    const pid = projectIdRef.current;
    const page = currentRef.current;
    if (!pid || !page || lostPageRef.current?.pageId === page.page_id) return;
    const s = saverRef.current!;
    const knownBefore = s.versionOf(page.page_id);
    api
      .acquirePageLease(pid, page.page_id)
      .then((res) => {
        const latest = res?.text_version;
        const known = s.versionOf(page.page_id);
        if (!latest || known === undefined || currentRef.current?.page_id !== page.page_id) return;
        // A save of ours that landed (or is still going) since asking
        // explains any difference -- only an unexplained one is stale.
        if (s.hasUnsaved(page.page_id) || known !== knownBefore) return;
        if (latest !== known) {
          onLeaseLostRef.current(page.page_id, "This page was changed somewhere else since you opened it.", "stale");
        }
      })
      .catch((err: Error) => {
        // Same read-only state as a rejected save, rather than a toast
        // that lets you keep typing into a page none of whose edits will
        // save.
        if (isLeaseConflict(err)) onLeaseLostRef.current(page.page_id, err.message, conflictCode(err));
        else notifications.show({ message: `Couldn't refresh your reservation on this page: ${err.message}`, color: "orange" });
      });
  };

  // While this window is visible, check the page every LEASE_CHECK_MS
  // whether or not it's being touched -- so a window left open beside
  // another (or on another device) grays out by itself within seconds of
  // its page being taken elsewhere, not only once it's used again. It
  // refreshes the lease too; a visible window nobody touches still lets
  // go after IDLE_RELEASE_MS (the idle exit), and a hidden one isn't
  // checked at all (it re-checks the moment it's back, see below).
  useEffect(() => {
    const mark = () => {
      lastActivityAtRef.current = Date.now();
    };
    const events = ["mousemove", "mousedown", "keydown", "scroll", "touchstart"];
    events.forEach((e) => window.addEventListener(e, mark, { passive: true }));
    const interval = setInterval(() => {
      if (document.visibilityState !== "visible") return;
      checkHoldRef.current();
    }, LEASE_CHECK_MS);
    return () => {
      events.forEach((e) => window.removeEventListener(e, mark));
      clearInterval(interval);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  // Coming back to this window: re-check the page on screen, and refresh
  // the queue (pages may have been reviewed or taken meanwhile). `focus`
  // and `visibilitychange` both fire on a tab switch -- one check is
  // enough.
  const onReturnRef = useRef<() => void>(() => undefined);
  useEffect(() => {
    let lastReturnAt = 0;
    const onReturn = () => {
      if (document.visibilityState !== "visible" || Date.now() - lastReturnAt < 2_000) return;
      lastReturnAt = Date.now();
      checkHoldRef.current();
      onReturnRef.current();
    };
    window.addEventListener("focus", onReturn);
    document.addEventListener("visibilitychange", onReturn);
    return () => {
      window.removeEventListener("focus", onReturn);
      document.removeEventListener("visibilitychange", onReturn);
    };
  }, []);

  // Prefetch cache for "whatever page comes next" -- keyed by page_id,
  // populated ahead of time (see the effect below) so that by the time
  // a human actually clicks "Save & mark reviewed" or a queue item, its
  // detail and image are already sitting in memory/the browser's own
  // HTTP cache instead of a fresh round-trip starting only once they
  // asked for it.
  const pageCacheRef = useRef<Map<string, ReviewPage>>(new Map());

  const prefetchPage = (pageId: string | undefined) => {
    if (!pageId || !projectId || pageCacheRef.current.has(pageId)) return;
    api.getPage(projectId, pageId).then((p) => {
      pageCacheRef.current.set(pageId, p);
    });
    // Warms the browser's own HTTP cache for the image too -- a plain
    // Image() load, never attached to the DOM, just so the bytes are
    // already local by the time the real <img> asks for them.
    new Image().src = `/api/projects/${projectId}/pages/${pageId}/image`;
  };

  // The page that "Save & mark reviewed" (or wrapping past the end of
  // the queue) would land on next, from a given page_id -- same lookup
  // `save()` itself needs, pulled out so the prefetch effect below can
  // ask the identical question without duplicating the wrap-around
  // logic.
  const nextPageIdAfter = (pageId: string): string | undefined => {
    const idx = queue.findIndex((item) => item.page_id === pageId);
    const remaining = queue.filter((item) => item.page_id !== pageId);
    const next = idx >= 0 && idx < queue.length - 1 ? queue[idx + 1] : remaining[0];
    return next?.page_id;
  };

  useEffect(() => {
    if (current) prefetchPage(nextPageIdAfter(current.page_id));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [current?.page_id, queue]);


  // Guards the auto-open below against firing twice for the same mount --
  // confirmed live (2026-12-15): under StrictMode (the dev domain always
  // runs this), this effect runs, cleans up, and runs again on mount,
  // firing two separate openPage calls for the first page. Both resolve
  // and apply, and since apply() unconditionally nulls out
  // imgNaturalSize/imgRenderedSize, the second apply wiped out the
  // measurements the first one's image had already loaded and sized
  // correctly -- with the image's src unchanged between the two, onLoad
  // never fires again to recompute them, so the page was stuck looking
  // unspaced until a real navigation away and back forced a fresh image
  // load. A plain ref (not state) survives the StrictMode remount in a
  // way a state flag wouldn't need to, and costs nothing on every other
  // (single-fire) mount.
  const autoOpenedRef = useRef(false);
  const onQueueLoadedRef = useRef<(items: typeof queue) => void>(() => undefined);

  useEffect(() => {
    if (!projectId) return;
    const loadQueue = () =>
      api.reviewQueue(projectId).then((items) => {
        setQueue(items);
        onQueueLoadedRef.current(items);
        // Opening the review queue should drop you straight into the
        // first available page instead of an empty screen -- nobody
        // actually wants to click the first queue item by hand every
        // time. Skips anything already leased by someone else so this
        // doesn't immediately bounce off a 409 and a notification on
        // the very first load. That includes pages open in this
        // reviewer's other windows: opening a second window never takes
        // a page from the first (clicking one does, see moveHere).
        if (!autoOpenedRef.current) {
          const first = items.find((item) => !item.leased_by);
          if (first) {
            autoOpenedRef.current = true;
            openPage(first.page_id);
          }
        }
      });
    loadQueue();
    // Keeps the greyed-out "reserved" state in the queue sidebar
    // reasonably live -- this is purely cosmetic (see acquirePageLease's
    // own atomic check for what actually prevents a collision, and its
    // refusal of a page that's already been reviewed), so a 30s poll is
    // plenty, plus a refresh whenever this window comes back to the
    // front. Pages reviewed in this reviewer's other windows in the same
    // browser drop out immediately (the "reviewed" message).
    onReturnRef.current = loadQueue;
    const interval = setInterval(loadQueue, 30_000);
    return () => {
      clearInterval(interval);
      onReturnRef.current = () => undefined;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [projectId]);

  // The words just before and after this page (read-only context, see
  // NeighborLine). Fetched once any saves still on their way have landed
  // -- most often the page just left, whose last line may have just been
  // edited (a removed page number, say) -- so it shows as it is now.
  const [neighbors, setNeighbors] = useState<{ pageId: string; around: PageNeighbors } | null>(null);
  useEffect(() => {
    if (!projectId || !current) return;
    const pageId = current.page_id;
    let stale = false;
    saver
      .flush()
      .then(() => api.pageNeighbors(projectId, pageId))
      .then((around) => {
        if (!stale && around) setNeighbors({ pageId, around });
      })
      .catch(() => undefined); // context only: if it can't load, the bands just stay empty
    return () => {
      stale = true;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [projectId, current?.page_id]);
  const around = neighbors && current && neighbors.pageId === current.page_id ? neighbors.around : undefined;

  // Boxed pictures on this page (see PictureBoxEditor): how many, for the
  // button, and whether the drawing window is open.
  const [pictureCount, setPictureCount] = useState<{ pageId: string; n: number } | null>(null);
  const [boxing, setBoxing] = useState(false);
  useEffect(() => {
    if (!projectId || !current) return;
    const pageId = current.page_id;
    setBoxing(false);
    api
      .listPictures(projectId, pageId)
      .then((list) => setPictureCount({ pageId, n: list.length }))
      .catch(() => undefined);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [projectId, current?.page_id]);
  const picturesHere = pictureCount && current && pictureCount.pageId === current.page_id ? pictureCount.n : 0;

  // A one-shot measurement in onLoad used to set imgRenderedSize --
  // confirmed wrong in practice: a dynamically-sized flex layout isn't
  // always done settling by that instant, silently offsetting every
  // overlay box by the same wrong factor. A ResizeObserver instead keeps
  // tracking the element's *actual* rendered size for as long as the
  // image is mounted, correcting itself if the layout shifts after the
  // initial paint (e.g. the queue rail's hover overlay opening, if it
  // ever affects layout width -- it doesn't today since it's absolutely
  // positioned, but this stays correct regardless).
  useEffect(() => {
    const el = imgRef.current;
    if (!el) return;
    const observer = new ResizeObserver(() => {
      setImgRenderedSize({ w: el.clientWidth, h: el.clientHeight });
    });
    observer.observe(el);
    return () => observer.disconnect();
  }, [current?.page_id]);

  // Persists line text immediately (without marking the page reviewed)
  // -- confirmed a real gap: editing a non-flagged word only updated
  // local state until the explicit "Save & mark reviewed" button was
  // clicked, so navigating to another page first silently discarded
  // the edit. A replacement picked in a flag's popover is saved the same
  // way (resolveFlagGroup) -- resolveFlag itself only records the
  // decision on the flag, not the line's text.
  //
  // Goes through PageTextSaver (one request at a time, newest version
  // wins, failures surfaced and retried) rather than a bare PUT -- see
  // its header comment for the out-of-order/silent-failure bug that
  // replaced (audit 2026-12-15 #17). A page already lost to another
  // reviewer isn't saved at all: every attempt would just bounce.
  const autosaveLines = (projectId: string, pageId: string, lns: typeof lines, markReviewed = false) => {
    if (lostPageRef.current?.pageId === pageId) return;
    saverRef.current!.enqueue(projectId, pageId, {
      lines: lns.map((l) => ({ n: l.n, text: l.text, new_paragraph: l.new_paragraph })),
      markReviewed,
    });
  };

  // Releases a page's lease only once its own pending saves have landed
  // -- releasing first left a gap where another reviewer could take the
  // page and the last save would bounce off their lease. Skipped if this
  // reviewer has come back to the same page in the meantime (it's theirs
  // again), unless the screen itself has gone.
  const unmountedRef = useRef(false);
  // The page this screen is on or is opening right now -- what "come back
  // to the same page" means below. Not currentRef: that still shows the
  // page being left until the next one has loaded, so with no save
  // pending (flush resolving at once) every page switch skipped its
  // release and left the old page reserved until LEASE_TTL.
  const wantedPageIdRef = useRef<string | null>(null);
  const releaseAfterSaves = (pid: string, pageId: string) => {
    saverRef.current!.flush(pageId).then(() => {
      if (!unmountedRef.current && wantedPageIdRef.current === pageId) return;
      api
        .releasePageLease(pid, pageId)
        // A window of this reviewer that lost this page to this one
        // takes it back (see tryResume).
        .then(() => ReviewChannel.announce(REVIEW_WINDOW_ID, { type: "released", pageId }))
        .catch(() => undefined);
    });
  };

  // Shared by every review-screen mutation's error path: a 409 means the
  // page's lease is someone else's now, which locks the page (see
  // lostPage) instead of a one-off toast.
  const reportMutationError = (pageId: string, err: Error, prefix?: string) => {
    if (isLeaseConflict(err)) onLeaseLostRef.current(pageId, err.message, conflictCode(err), true);
    else notifications.show({ message: prefix ? `${prefix}: ${err.message}` : err.message, color: "red" });
  };

  // The line currently being edited is uncontrolled (see Line's TextInput)
  // -- its latest text lives only in the DOM input, not in `lines` state,
  // until commitLineEdit runs. Anything that saves "the current text"
  // while a line might still be mid-edit (switching pages, unmounting)
  // has to fold that live DOM value back in first, or it'd save stale
  // pre-edit text and silently drop whatever was just typed.
  const linesWithLiveEdit = (lns: typeof lines, editingN: number | null) => {
    const liveText = editingN !== null ? liveEditTextRef.current : null;
    if (liveText === null) return lns;
    return lns.map((l) => (l.n === editingN ? { ...l, text: liveText } : l));
  };

  useEffect(() => {
    // Reset on (re)mount: StrictMode's simulated unmount/remount runs
    // the cleanup below once before the real mount.
    unmountedRef.current = false;
    return () => {
      unmountedRef.current = true;
      if (editingLineNRef.current !== null && currentRef.current && projectIdRef.current) {
        autosaveLines(
          projectIdRef.current,
          currentRef.current.page_id,
          linesWithLiveEdit(linesRef.current, editingLineNRef.current)
        );
      }
      // Releases the lease on whatever page was open when this screen
      // unmounts (navigating to a different part of the app entirely --
      // openPage itself handles releasing when switching pages while
      // staying on this screen). Immediately frees the page for someone
      // else rather than leaving it greyed out for up to LEASE_TTL --
      // once that page's last save has landed (see releaseAfterSaves).
      if (currentRef.current && projectIdRef.current) {
        releaseAfterSaves(projectIdRef.current, currentRef.current.page_id);
      }
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  // Closing or reloading the tab with a save still pending or retrying
  // gets the browser's own "leave site?" prompt instead of losing it.
  useEffect(() => {
    const warnIfUnsaved = (e: BeforeUnloadEvent) => {
      if (!saverRef.current?.hasUnsaved()) return;
      e.preventDefault();
      e.returnValue = "";
    };
    window.addEventListener("beforeunload", warnIfUnsaved);
    return () => window.removeEventListener("beforeunload", warnIfUnsaved);
  }, []);

  // Backstop for an actual tab close/reload, where the unmount cleanup
  // above never gets to run at all -- sendBeacon is the browser's
  // guaranteed-attempted fire-and-forget mechanism for exactly this
  // moment (same reasoning as useActivityHeartbeat's own beacon path).
  // Deliberately on `pagehide`, not `visibilitychange`: switching tabs
  // to glance at something else is not "navigating away" and must not
  // release a lease still being actively used.
  useEffect(() => {
    const releaseOnHide = () => {
      if (currentRef.current && projectIdRef.current) {
        const pageId = currentRef.current.page_id;
        api.releasePageLeaseBeacon(projectIdRef.current, pageId);
        if (lostPageRef.current?.pageId !== pageId) ReviewChannel.announce(REVIEW_WINDOW_ID, { type: "released", pageId });
      }
    };
    window.addEventListener("pagehide", releaseOnHide);
    return () => window.removeEventListener("pagehide", releaseOnHide);
  }, []);

  // Shows a freshly loaded page (after acquiring its lease).
  const applyPage = (p: ReviewPage) => {
    // The image's own src only changes (and so only re-fires onLoad)
    // when the page actually changes -- resetting these for a second
    // apply of the *same* page would leave them null with nothing left
    // to repopulate them, since the browser won't refire onLoad for an
    // unchanged src. See the StrictMode double-invoke comment above.
    if (currentRef.current?.page_id !== p.page_id) {
      setImgNaturalSize(null);
      setImgRenderedSize(null);
    }
    setCurrent(p);
    // A fresh lease was just acquired for p (see openPage/tryResume), so
    // whatever page was lost is no longer the one on screen.
    lostPageRef.current = null;
    setLostPage(null);
    // Every save from here is based on this copy of the text.
    saverRef.current!.setVersion(p.page_id, p.text_version);
    setLines(p.lines);
    setFlags(p.flags);
    setLineLayout(computeLineLayouts(p.lines, p.flags));
    setDateMarkers(p.date_markers ?? []);
    setDateCandidates(p.date_candidates ?? []);
    setDismissedCandidateLines(new Set());
    setEditingLineN(null);
    setActiveFlagId(null);
  };

  // Every page shown here must be leased to this window first --
  // acquiring is what actually prevents two reviewers (or two windows of
  // one reviewer) from landing on the same page (see acquire_lease's
  // atomic UPDATE), not anything client-side. `triedPageIds` tracks pages
  // already rejected in this one call chain so a queue full of leased
  // pages fails closed (one notification) instead of recursing forever.
  // `explicit`: the reviewer clicked this page (rather than the screen
  // picking the next one), so a page open in their other window is moved
  // here instead of skipped. `takeOver`: that move's own acquire.
  const openPage = (
    pageId: string,
    triedPageIds: Set<string> = new Set(),
    opts: { explicit?: boolean; takeOver?: boolean } = {}
  ) => {
    if (!projectId) return;
    const previous = currentRef.current;
    if (editingLineN !== null && current) {
      autosaveLines(projectId, current.page_id, linesWithLiveEdit(lines, editingLineN));
    }
    const apply = applyPage;
    const loadPage = (latest: { text_version?: string | null; review_version?: string | null } | undefined) => {
      // Coming back to a page whose last saves are still going: wait for
      // them, or the copy loaded below would predate them.
      const s = saverRef.current!;
      const hadUnsaved = s.hasUnsaved(pageId);
      (hadUnsaved ? waitForSaves(s, pageId) : Promise.resolve()).then(() => {
        // Already prefetched (see pageCacheRef above) -- apply it straight
        // from memory, no network wait at all, as long as it's still what
        // the page looks like now (the review_version acquire just
        // returned covers its text, flags and dates): a copy prefetched
        // before someone else edited the text, resolved a flag or
        // confirmed a date would otherwise be shown -- and the first save
        // from stale text refused. Dropped
        // from the cache the instant it's looked at: this page's own data
        // can change (a flag gets resolved, text gets edited) after
        // landing on it, so a *second* visit later must never silently
        // serve this now-stale snapshot.
        const cached = pageCacheRef.current.get(pageId);
        pageCacheRef.current.delete(pageId);
        const stillCurrent =
          cached &&
          (cached.review_version && latest?.review_version
            ? cached.review_version === latest.review_version
            : (cached.text_version ?? null) === (latest?.text_version ?? null));
        if (cached && stillCurrent && !hadUnsaved) {
          apply(cached);
          return;
        }
        api.getPage(projectId, pageId).then(apply);
      });
    };
    api
      .acquirePageLease(projectId, pageId, opts.takeOver ?? false)
      .then((res) => {
        wantedPageIdRef.current = pageId;
        // Any other window of this reviewer still showing this page (in
        // this browser) locks right now -- see utils/reviewChannel.ts.
        channelRef.current?.post({ type: "taken", pageId });
        // Only release the page we're actually leaving once the new
        // page's lease is confirmed ours, and its own last save has
        // landed (releaseAfterSaves) -- nothing here waits on it or
        // blocks the switch on its result.
        if (previous && previous.page_id !== pageId) {
          releaseAfterSaves(projectId, previous.page_id);
        }
        loadPage(res ?? undefined);
      })
      .catch((err: Error) => {
        const code = conflictCode(err);
        if (code === "lease_held_by_you" && opts.explicit) {
          moveHere(pageId);
          return;
        }
        if (code === "not_awaiting_review") {
          // Reviewed in another window since this queue was loaded.
          setQueue((prev) => prev.filter((item) => item.page_id !== pageId));
          pageCacheRef.current.delete(pageId);
        }
        notifications.show({ message: err.message, color: "orange" });
        const tried = new Set(triedPageIds).add(pageId);
        const next = queueRef.current.find((item) => !tried.has(item.page_id));
        if (next) openPage(next.page_id, tried);
        else notifications.show({ message: "No other unreserved pages left in the queue.", color: "orange" });
      });
  };

  // Clicking a page that's open in another of this reviewer's windows
  // moves it here: that window (if it's in this browser) saves
  // everything it has, lets go and locks, and this one opens the page
  // with those edits. With no answer (it's on another device or
  // browser, or already gone) this window just takes the page; if that
  // window is still open somewhere, it locks the moment it's used again,
  // and anything it hadn't saved stays there to copy.
  const moveHere = (pageId: string) => {
    const channel = channelRef.current;
    const handoff = channel ? channel.requestHandoff(pageId) : Promise.resolve({ kind: "no-answer" as const });
    handoff.then((result) => {
      if (result.kind === "refused") {
        notifications.show({
          message: `Your other window couldn't save its changes to page ${pageId.slice(0, 8)} yet${
            result.message ? ` (${result.message})` : ""
          }, so it's still open there. Finish up in that window first.`,
          color: "orange",
          autoClose: false,
        });
        return;
      }
      // The latest render's openPage, not this one's: by now the page on
      // screen (and its lines) may have moved on.
      openPageRef.current(pageId, new Set(), { takeOver: true });
    });
  };
  const openPageRef = useRef(openPage);
  openPageRef.current = openPage;

  // From here down: handlers passed as props to the memoized `Line`
  // component (see its own definition below) are wrapped in
  // `useCallback` with an EMPTY dependency array, reading current
  // project/page/lines/dateMarkers state via the refs above instead of
  // closing over it directly. This is what actually makes memoization
  // work: a React.memo'd component only skips re-rendering if ALL of
  // its props are reference-equal to last time, and a plain inline
  // function recreated every render (the original shape of every one
  // of these) would fail that check for literally every line, every
  // render, regardless of whether that line's own data changed.
  // Confirmed via profiler (2026-12-15) as the real cause of "clicking
  // anything re-renders the whole page": the cost wasn't the fuzzy-
  // match code at all, it was Mantine's own per-component style-prop
  // extraction running for every line's components on every render.
  const confirmDateMarker = useCallback((lineN: number, iso: string, rawText: string | null) => {
    const projectId = projectIdRef.current;
    const current = currentRef.current;
    if (!projectId || !current) return;
    api
      .createDateMarker(projectId, current.page_id, lineN, iso, rawText ?? undefined)
      .then((marker) => {
        setDateMarkers((prev) => [...prev.filter((m) => m.line_n !== lineN), marker]);
      })
      .catch((err: Error) => reportMutationError(current.page_id, err));
  }, []);

  const removeDateMarker = useCallback((markerId: string) => {
    const projectId = projectIdRef.current;
    const current = currentRef.current;
    if (!projectId || !current) return;
    api
      .deleteDateMarker(projectId, current.page_id, markerId)
      .then(() => {
        setDateMarkers((prev) => prev.filter((m) => m.id !== markerId));
      })
      .catch((err: Error) => reportMutationError(current.page_id, err));
  }, []);

  // Inserts a blank line between two existing ones (or before the first /
  // after the last) at a fractional `n` -- for the real case this is for:
  // a date that was clearly on the page (top margin, a mid-page aside)
  // but never made it into the transcription at all, so there's no line
  // to attach a candidate/marker to until a human adds one. Saved through
  // the same full-array PUT .../text every other line edit already uses
  // (see autosaveLines) -- no separate "insert" endpoint needed.
  const insertLineBefore = useCallback((beforeN: number) => {
    const projectId = projectIdRef.current;
    const current = currentRef.current;
    const lines = linesRef.current;
    if (!projectId || !current) return;
    const sorted = [...lines].sort((a, b) => a.n - b.n);
    const idx = sorted.findIndex((l) => l.n === beforeN);
    const prevN = idx > 0 ? sorted[idx - 1].n : null;
    const newN = prevN !== null ? (prevN + beforeN) / 2 : beforeN - 0.5;
    const newLine: ReviewLine = { n: newN, text: "", new_paragraph: false, y: null, inserted: true };
    const next = [...lines, newLine].sort((a, b) => a.n - b.n);
    setLines(next);
    autosaveLines(projectId, current.page_id, next);
    setEditingLineN(newN);
  }, []);

  // Only ever offered for a human-inserted line (never a real transcribed
  // one -- that would be discarding the model's own output, not undoing an
  // edit) -- for the mistaken-double-insert case: tapping "+ date"/"+↑"
  // twice leaves two blank inserted lines stacked on each other with
  // nothing to tell them apart, and until now there was no way back out
  // short of leaving one permanently blank.
  const removeLine = useCallback((n: number) => {
    const projectId = projectIdRef.current;
    const current = currentRef.current;
    const lines = linesRef.current;
    if (!projectId || !current) return;
    const next = lines.filter((l) => l.n !== n);
    setLines(next);
    autosaveLines(projectId, current.page_id, next);
    if (editingLineNRef.current === n) setEditingLineN(null);
    // A confirmed date on this exact line is now orphaned -- same failure
    // mode as the earlier `check_weekday` bug (a flag anchored to a line
    // that no longer exists, invisible but still blocking Save), so clean
    // it up here rather than leave it stranded.
    const marker = dateMarkersRef.current.find((m) => m.line_n === n);
    if (marker) {
      api
        .deleteDateMarker(projectId, current.page_id, marker.id)
        .then(() => {
          setDateMarkers((prev) => prev.filter((m) => m.id !== marker.id));
        })
        .catch((err: Error) => reportMutationError(current.page_id, err));
    }
  }, []);

  // Every open flag and every still-unaddressed date candidate (not yet
  // confirmed into a marker, and not dismissed as "not actually a date")
  // has to be dealt with before a page can be marked reviewed -- the
  // whole point of flags/candidates is that they're the things a human
  // is supposed to look at, so "reviewed" shouldn't mean "I clicked
  // save" while some are still sitting there unaddressed.
  const openFlags = flags.filter((f) => f.status === "open" && f.text !== "");
  const lineNs = new Set(lines.map((l) => l.n));
  const orphanFlags = groupOverlappingFlags(openFlags.filter((f) => !lineNs.has(f.line)));
  const unaddressedDateCandidates = dateCandidates.filter(
    (c) => !dismissedCandidateLines.has(c.line_n) && !dateMarkers.some((m) => m.line_n === c.line_n)
  );
  const canMarkReviewed = openFlags.length === 0 && unaddressedDateCandidates.length === 0;
  const pageLost = !!current && lostPage?.pageId === current.page_id;

  const save = () => {
    if (!projectId || !current || !canMarkReviewed) return;
    if (lostPage?.pageId === current.page_id) return;
    const savedPageId = current.page_id;

    // Moves on immediately -- `canMarkReviewed` is the real gate (every
    // open flag/candidate resolved), and that's already fully decided
    // client-side by this point. The actual PUT isn't waited on: a
    // human waiting on its round-trip before being allowed to see the
    // next page was the single biggest perceived-latency hit on this
    // screen. It goes through the same ordered save queue as autosave
    // (so no earlier autosave can land after it and overwrite it), and
    // the page's lease is only released once it has landed. A failure
    // shows in the save-status indicator rather than vanishing.
    autosaveLines(projectId, savedPageId, lines, true);
    // This reviewer's other windows (same browser) drop it from their
    // queues now rather than on their next refresh.
    channelRef.current?.post({ type: "reviewed", pageId: savedPageId });

    // Finishing a page should drop straight into the next one in
    // the queue -- the one that actually follows it in sidebar
    // order, not just "whatever's first" (remaining[0] was always
    // the *first* item of the filtered queue, which only happened
    // to be the next one when the page being saved was already at
    // the front). Wraps to the start if the saved page was last.
    const nextId = nextPageIdAfter(savedPageId);
    setQueue((prev) => prev.filter((item) => item.page_id !== savedPageId));
    if (nextId) {
      openPage(nextId);
    } else {
      // The end of the queue: nothing comes next to release this one.
      setCurrent(null);
      wantedPageIdRef.current = null;
      releaseAfterSaves(projectId, savedPageId);
    }
  };

  // Someone else holds this page's lease now (a 409 from a save, a
  // flag/date change, or the lease refresh). The page on screen goes
  // read-only with a banner; whatever was being typed is folded into the
  // visible text so it can still be copied out. A page already left
  // behind (e.g. a mark-reviewed save landing after moving on) just gets
  // a notification that stays until dismissed.
  onLeaseLostRef.current = (pageId: string, message: string, code?: string, changeRejected = false) => {
    lockPage({ pageId, message, kind: lostKindFor(code) }, changeRejected);
  };

  // Puts the page on screen into the read-only "lost" state (see
  // LostPage); for a page already left behind, a notification instead.
  const lockPage = (lost: LostPage, changeRejected = false) => {
    if (currentRef.current?.page_id === lost.pageId) {
      if (lostPageRef.current?.pageId === lost.pageId) return; // already locked, keep the first reason
      // Nothing on screen is unsaved unless a change was just refused, a
      // save is still queued, or a line is mid-edit (folded in below).
      lost = {
        ...lost,
        saved: lost.saved ?? (!changeRejected && !saverRef.current!.hasUnsaved(lost.pageId) && editingLineNRef.current === null),
      };
      if (editingLineNRef.current !== null) {
        setLines(linesWithLiveEdit(linesRef.current, editingLineNRef.current));
        setEditingLineN(null);
      }
      setActiveFlagId(null);
      setLangTagPrompt(null);
      // Set the ref now, not on the next render: the idle exit checks it
      // straight after its final save settles.
      lostPageRef.current = lost;
      setLostPage(lost);
    } else {
      notifications.show({
        title: `Page ${lost.pageId.slice(0, 8)} wasn't saved`,
        message: lost.message,
        color: "red",
        autoClose: false,
      });
    }
  };

  // From this reviewer's other windows in the same browser (see
  // utils/reviewChannel.ts).
  onChannelMessageRef.current = (msg: ReviewMessage) => {
    const channel = channelRef.current;
    if (msg.type === "reviewed") {
      setQueue((prev) => prev.filter((item) => item.page_id !== msg.pageId));
      pageCacheRef.current.delete(msg.pageId);
      markLostPageReviewed(msg.pageId, "This page was marked reviewed in another window.");
    } else if (msg.type === "released") {
      setTimeout(() => tryResumeRef.current(msg.pageId), RESUME_DELAY_MS);
    } else if (msg.type === "taken") {
      pageCacheRef.current.delete(msg.pageId);
      if (currentRef.current?.page_id === msg.pageId) {
        lockPage({
          pageId: msg.pageId,
          kind: "moved",
          message: "You opened this page in another window, so it's read-only here.",
        });
      }
    } else if (msg.type === "handoff-request" && channel) {
      const pid = projectIdRef.current;
      const s = saverRef.current!;
      const onScreen = currentRef.current?.page_id === msg.pageId && lostPageRef.current?.pageId !== msg.pageId;
      // Also answers for a page just left with saves still going, so the
      // new window doesn't take it before they land.
      if (!pid || !(onScreen || s.hasUnsaved(msg.pageId))) return;
      channel.post({ type: "handoff-ack", pageId: msg.pageId, to: msg.from });
      if (onScreen && editingLineNRef.current !== null) {
        const lns = linesWithLiveEdit(linesRef.current, editingLineNRef.current);
        setLines(lns);
        setEditingLineN(null);
        autosaveLines(pid, msg.pageId, lns);
      }
      waitForSaves(s, msg.pageId).then(async () => {
        if (s.hasUnsaved(msg.pageId) || s.hasFailed(msg.pageId) || lostPageRef.current?.pageId === msg.pageId) {
          channel.post({
            type: "handoff-done",
            pageId: msg.pageId,
            to: msg.from,
            ok: false,
            message: "some changes there haven't saved",
          });
          return;
        }
        if (onScreen) {
          lockPage({
            pageId: msg.pageId,
            kind: "moved",
            saved: true,
            message: "You opened this page in another window, so it's read-only here.",
          });
          await api.releasePageLease(pid, msg.pageId).catch(() => undefined);
        }
        channel.post({ type: "handoff-done", pageId: msg.pageId, to: msg.from, ok: true });
      });
    }
  };

  // A stale page ("changed somewhere else"): load the latest copy.
  const reloadLostPage = () => {
    if (current) openPage(current.page_id);
  };

  // A page this window lost (to another of the reviewer's windows, or to
  // another reviewer) that's free again: take it back, load the latest
  // saved text and unlock -- automatically when nothing on screen is
  // unsaved, otherwise only when asked ("Reload and continue"), since
  // that replaces what's shown. Automatic only while this window is
  // visible: a background tab waits until it's looked at again (the queue
  // refresh on return finds the page free), rather than grabbing pages
  // nobody is looking at. Triggered by a "released" message from a window
  // in this browser, or by a queue refresh showing the page free.
  const resumingRef = useRef(false);
  const tryResumeRef = useRef<(pageId: string, manual?: boolean) => void>(() => undefined);
  tryResumeRef.current = (pageId: string, manual = false) => {
    const pid = projectIdRef.current;
    const lost = lostPageRef.current;
    if (!pid || !lost || lost.pageId !== pageId || currentRef.current?.page_id !== pageId) return;
    if (lost.kind !== "moved" && lost.kind !== "taken") return;
    if (!manual) {
      if (!lost.saved) {
        if (!lost.freeAgain) {
          const updated = { ...lost, freeAgain: true };
          lostPageRef.current = updated;
          setLostPage(updated);
        }
        return;
      }
      if (document.visibilityState !== "visible") return;
    }
    if (resumingRef.current) return;
    resumingRef.current = true;
    api
      .acquirePageLease(pid, pageId)
      .then(() => api.getPage(pid, pageId))
      .then((p) => {
        // Moved on, or the page changed hands again, meanwhile.
        if (lostPageRef.current?.pageId !== pageId || currentRef.current?.page_id !== pageId) return;
        wantedPageIdRef.current = pageId;
        channelRef.current?.post({ type: "taken", pageId });
        lastActivityAtRef.current = Date.now(); // a fresh start on it, not an instant idle exit
        applyPage(p);
        notifications.show({
          message: `Page ${pageId.slice(0, 8)} is free again, so it's back here with the latest saved text.`,
          color: "blue",
        });
      })
      .catch((err: Error) => {
        if (conflictCode(err) === "not_awaiting_review") markLostPageReviewed(pageId, err.message);
        else if (manual) notifications.show({ message: `Couldn't take the page back: ${err.message}`, color: "orange" });
        // otherwise it's still held elsewhere: stay locked, try again on the next release/refresh
      })
      .finally(() => {
        resumingRef.current = false;
      });
  };

  // The locked page was marked reviewed elsewhere: nothing to resume.
  const markLostPageReviewed = (pageId: string, message: string) => {
    const lost = lostPageRef.current;
    if (!lost || lost.pageId !== pageId || lost.kind === "reviewed") return;
    const updated: LostPage = { ...lost, kind: "reviewed", message, freeAgain: false };
    lostPageRef.current = updated;
    setLostPage(updated);
  };

  // After every queue load: if the page this window lost is free now, or
  // no longer waiting for review, act on it (see tryResume).
  onQueueLoadedRef.current = (items) => {
    const lost = lostPageRef.current;
    if (!lost || currentRef.current?.page_id !== lost.pageId) return;
    const item = items.find((i) => i.page_id === lost.pageId);
    if (!item) markLostPageReviewed(lost.pageId, "This page isn't waiting for review any more.");
    else if (!item.leased_by || item.leased_here) tryResumeRef.current(lost.pageId);
  };

  const copyMyVersion = () => {
    const text = linesRef.current.map((l) => l.text).join("\n");
    navigator.clipboard
      .writeText(text)
      .then(() => notifications.show({ message: "Copied your version of this page.", color: "green" }))
      .catch((err: Error) => notifications.show({ message: `Couldn't copy: ${err.message}`, color: "red" }));
  };

  const leaveLostPage = () => {
    if (!current) return;
    const lostId = current.page_id;
    const nextId = nextPageIdAfter(lostId);
    setQueue((prev) => prev.filter((item) => item.page_id !== lostId));
    if (nextId) openPage(nextId);
    else {
      setCurrent(null);
      setLostPage(null);
    }
  };

  // The idle exit (see IDLE_RELEASE_MS): finish any edit in progress,
  // wait briefly for saves to land, then go to the projects page -- the
  // unmount cleanup above releases the page. If something still couldn't
  // be saved, stay put instead: the save-status warning is the first
  // thing the reviewer should see when they come back, not a projects
  // list that hides it.
  const idleExitStartedRef = useRef(false);
  const exitForIdleRef = useRef<() => void>(() => undefined);
  exitForIdleRef.current = () => {
    const pid = projectIdRef.current;
    const page = currentRef.current;
    if (!pid || !page) return;
    idleExitStartedRef.current = true;
    if (editingLineNRef.current !== null) {
      const lns = linesWithLiveEdit(linesRef.current, editingLineNRef.current);
      setLines(lns);
      setEditingLineN(null);
      autosaveLines(pid, page.page_id, lns);
    }
    const s = saverRef.current!;
    const waited = new Promise<void>((resolve) => setTimeout(resolve, IDLE_FLUSH_WAIT_MS));
    Promise.race([s.flush(), waited]).then(() => {
      // The final save bounced off someone else's reservation (e.g. the
      // computer slept past LEASE_TTL and another reviewer took the page):
      // that text exists only here, so stay on the lost-page banner and
      // its "Copy my version" button rather than leaving and losing it.
      if (lostPageRef.current?.pageId === page.page_id) {
        idleExitStartedRef.current = false;
        return;
      }
      if (s.hasUnsaved() || s.hasFailed()) {
        idleExitStartedRef.current = false;
        lastActivityAtRef.current = Date.now(); // don't re-check for another full idle period
        notifications.show({
          title: "Still on this page",
          message: `You were idle for ${IDLE_MINUTES} minutes, but some changes haven't saved yet, so this page wasn't released. Check the save status before leaving.`,
          color: "red",
          autoClose: false,
        });
        return;
      }
      notifications.show({
        title: "Page released",
        message: `No activity for ${IDLE_MINUTES} minutes, so page ${page.page_id.slice(0, 8)} was released for other reviewers. Everything you changed was saved.`,
        color: "blue",
        autoClose: false,
      });
      navigate("/");
    });
  };

  useEffect(() => {
    const check = setInterval(() => {
      if (idleExitStartedRef.current || !currentRef.current) return;
      // A page lost to someone else stays up so its banner (and the
      // "Copy my version" button) isn't whisked away.
      if (lostPageRef.current?.pageId === currentRef.current.page_id) return;
      if (Date.now() - lastActivityAtRef.current < IDLE_RELEASE_MS) return;
      exitForIdleRef.current();
    }, IDLE_CHECK_MS);
    return () => clearInterval(check);
  }, []);

  // A structural toggle, not a text edit -- saves immediately rather
  // than waiting for the input to blur, same as insertLineBefore/
  // removeLine. The model sometimes guesses a paragraph break wrong in
  // either direction (inserts one that shouldn't be there, or misses
  // one that should), and there was previously no way to correct
  // either case -- new_paragraph was only ever shown read-only (the
  // indent cue), never editable.
  const toggleNewParagraph = useCallback((n: number) => {
    const projectId = projectIdRef.current;
    const current = currentRef.current;
    const lines = linesRef.current;
    if (!projectId || !current) return;
    const next = lines.map((l) => (l.n === n ? { ...l, new_paragraph: !l.new_paragraph } : l));
    setLines(next);
    autosaveLines(projectId, current.page_id, next);
  }, []);

  const resolveFlagGroup = useCallback((group: ReviewFlag[], replacement: string | null, lang?: string | null) => {
    const projectId = projectIdRef.current;
    const current = currentRef.current;
    if (!projectId || !current) return;
    const candidates = Array.from(new Set(group.flatMap((f) => [f.text, ...f.alts])));
    const groupIds = new Set(group.map((f) => f.id));
    const lineN = group[0].line;

    // Applies locally and dismisses the popover FIRST, then fires the
    // resolve calls in the background -- confirmed as a real
    // responsiveness gap: this used to wait on every resolve call's
    // round-trip (Promise.all(...).then(...)) before updating anything
    // at all, so the popover sat open for a beat after the human had
    // already made their choice. The resolve decision itself is already
    // fully determined client-side (which flags, which replacement,
    // which lang) -- nothing about applying it locally actually depends
    // on the server's response, only on the calls eventually succeeding.
    const updatedLines = linesRef.current.map((l) => {
      if (l.n !== lineN || replacement === null) return l;
      // Same fallback-through-candidates lookup as the inline
      // highlighting -- otherwise resolving a group whose anchor came
      // from one member's alt (not literally any member's own `text`)
      // was a silent no-op: split() never found a separator to split
      // on in the first place.
      const anchor = anchorTextForCandidates(l.text, candidates);
      if (anchor === null) return l;
      // Collapsing repeated spaces (and trimming the ends) matters
      // specifically for "Remove" on a struck-through word -- an empty
      // replacement otherwise leaves a double space (or a stray
      // leading/trailing one) right where the word used to be.
      const text = l.text.split(anchor).join(replacement).replace(/ {2,}/g, " ").trim();
      return { ...l, text };
    });
    const updatedFlags = flagsRef.current.map((f) =>
      groupIds.has(f.id) ? { ...f, status: "edited" as const, text: replacement ?? f.text, lang: lang === undefined ? f.lang : lang } : f
    );

    setLines(updatedLines);
    setFlags(updatedFlags);
    setActiveFlagId(null);
    // The resolve calls below only record the decision on each flag --
    // the line's text is only stored by a page-text save, so a
    // replacement has to be saved like any other edit, or leaving the
    // page before the next save loses it from the text.
    if (updatedLines.some((l, i) => l !== linesRef.current[i])) {
      autosaveLines(projectId, current.page_id, updatedLines);
    }
    // Recomputes ONLY this one line's layout -- every other line's
    // already-computed entry is untouched, by reference, so Line
    // instances for every other line see the exact same `layout` prop
    // they had before and skip re-rendering entirely (see Line below).
    patchLineLayout(lineN, updatedLines, updatedFlags);

    // One resolve call per underlying flag (each is its own Span server-
    // side, with its own alts to index into), but a single shared
    // replacement -- that's what actually fixes the "second flag on the
    // same word is stranded" problem: both spans get marked resolved by
    // the same human decision, instead of only the one the human
    // happened to click. `lang` (tagging the word as non-English) is
    // independent of `replacement` -- it rides along on every member's
    // resolve call either way.
    Promise.all(
      group.map((f) => {
        const isCustom = replacement !== null && !f.alts.includes(replacement);
        return api.resolveFlag(projectId, current.page_id, f.id, {
          acceptAlt: replacement !== null && !isCustom ? f.alts.indexOf(replacement) : undefined,
          customText: isCustom ? replacement : undefined,
          lang: lang ?? undefined,
          ...(lang === null ? { clearLang: true } : {}),
        });
      })
    ).catch((err: Error) => reportMutationError(current.page_id, err, "Failed to save that resolution"));
  }, []);

  const startEditingLine = useCallback((n: number, lineText: string, e: React.MouseEvent<HTMLElement>) => {
    pendingCursorPosRef.current = clickedCharIndex(e, lineText);
    liveEditTextRef.current = lineText;
    setEditingLineN(n);
  }, []);

  // Shared blur/Enter "done editing this line" logic -- the mid-tag-flow
  // skip (don't exit edit mode while the language dropdown for THIS
  // line is open) is checked by Line itself, against its own
  // `langTagText` prop, before this is ever called.
  const commitLineEdit = useCallback((n: number) => {
    const projectId = projectIdRef.current;
    const current = currentRef.current;
    // The box's live DOM value, not the (possibly stale, pre-edit)
    // `lines` state -- see linesWithLiveEdit's comment.
    const updatedLines = linesWithLiveEdit(linesRef.current, n);
    setEditingLineN(null);
    setLines(updatedLines);
    if (projectId && current) autosaveLines(projectId, current.page_id, updatedLines);
    patchLineLayout(n, updatedLines, flagsRef.current);
  }, []);

  const startLangTag = useCallback((n: number, text: string) => setLangTagPrompt({ lineN: n, text }), []);
  const dismissCandidate = useCallback((n: number) => setDismissedCandidateLines((prev) => new Set(prev).add(n)), []);

  const selectLangTag = useCallback((lineN: number, text: string, code: string) => {
    const projectId = projectIdRef.current;
    const current = currentRef.current;
    if (!projectId || !current) return;
    // Exits edit mode as part of this flow too, so the same live-DOM-value
    // flush applies -- otherwise text typed just before tagging a word
    // would be silently dropped.
    const updatedLines = linesWithLiveEdit(linesRef.current, lineN);
    api
      .createNonEnglishFlag(projectId, current.page_id, lineN, text, code)
      .then((flag) => {
        const updatedFlags = [...flagsRef.current, flag];
        setLines(updatedLines);
        setFlags(updatedFlags);
        autosaveLines(projectId, current.page_id, updatedLines);
        patchLineLayout(lineN, updatedLines, updatedFlags);
        setLangTagPrompt(null);
        setEditingLineN(null);
      })
      .catch((err: Error) => reportMutationError(current.page_id, err));
  }, []);

  // Ordinary responsive sizing, same as the image always had: the <img>
  // fills its column's width, and both axes' scale is read back off its
  // actual rendered size (always equal, since the browser preserves the
  // image's own aspect ratio).
  const scale = imgNaturalSize && imgRenderedSize ? imgRenderedSize.h / imgNaturalSize.h : null;
  const scaleX = imgNaturalSize && imgRenderedSize ? imgRenderedSize.w / imgNaturalSize.w : null;

  // The rendered pixel gap between consecutive lines, at whatever size the
  // image actually ended up -- shrinks the line text's font size when
  // that's tight, so a line is far less likely to need to wrap (and so
  // collide with the next one) in the first place.
  const pitchNatural = medianGap(lines.map((l) => l.y).filter((y): y is number => y !== null));
  const renderedPitch = pitchNatural !== null && scale !== null ? pitchNatural * scale : null;
  const fontSizePx =
    renderedPitch !== null
      ? Math.min(MAX_FONT_PX, Math.max(MIN_FONT_PX, Math.floor((renderedPitch - LINE_PADDING_BLOCK * 2) / LINE_HEIGHT_RATIO)))
      : MAX_FONT_PX;
  const pitch = renderedPitch ?? fontSizePx * LINE_HEIGHT_RATIO + LINE_PADDING_BLOCK * 2;
  const placement = neighborPlacement(
    lines.map((l) => (l.y !== null && scale !== null ? l.y * scale : null)),
    pitch,
    Boolean(around?.previous?.text)
  );

  if (!projectId) return null;

  // "Reserved" means leased by someone else (greyed out, can't be
  // opened). A page open in one of this reviewer's *other* windows isn't
  // greyed out: clicking it moves it here (see moveHere).
  const reservedByOthers = queue.filter((item) => !!item.leased_by && item.leased_by !== myUserId);

  const queueList = (
    <Stack gap={2}>
      {queue.map((item) => {
        const reserved = !!item.leased_by && item.leased_by !== myUserId;
        const inOtherWindow =
          !!item.leased_by && item.leased_by === myUserId && !item.leased_here && current?.page_id !== item.page_id;
        return (
          <NavLink
            key={item.page_id}
            label={
              // userSelect: "text" overrides NavLink's default (non-
              // selectable, so a drag-to-copy just reads as a click) --
              // the id is referenced elsewhere (bug reports, this chat),
              // so it needs to be copyable, not just clickable.
              <Text span style={{ userSelect: "text" }} onMouseDown={(e) => e.stopPropagation()}>
                {item.page_id.slice(0, 8)}
              </Text>
            }
            description={
              reserved ? `Reserved by ${item.leased_by_name}` : inOtherWindow ? "Open in your other window" : item.model ?? undefined
            }
            style={{
              borderLeft: `3px solid var(--mantine-color-${modelColor(item.model)}-6)`,
              opacity: reserved ? 0.5 : 1,
            }}
            disabled={reserved}
            rightSection={
              <Badge size="sm" color="yellow" variant="light">
                {item.open_flags}
              </Badge>
            }
            active={current?.page_id === item.page_id}
            onClick={() => openPage(item.page_id, undefined, { explicit: true })}
          />
        );
      })}
    </Stack>
  );

  return (
    <Group align="flex-start" gap="xl" wrap="nowrap">
      <Box
        w={220}
        // Sticks to the viewport instead of scrolling away with the page,
        // and fills all the way down to the bottom of the viewport
        // (minus the app header) instead of stopping at a fixed 600px --
        // the Title's own height comes out of this box's total via flex,
        // rather than being double-subtracted into a second guessed
        // constant (that mismatch was the ~100px dead gap at the bottom
        // of the list, confirmed live 2026-12-15).
        style={{
          flexShrink: 0,
          position: "sticky",
          top: 70,
          alignSelf: "flex-start",
          height: "calc(100vh - 86px)",
          display: "flex",
          flexDirection: "column",
        }}
        data-testid="queue-rail"
      >
        <Title order={4}>Queue ({queue.length})</Title>
        {reservedByOthers.length > 0 && (
          <Text size="xs" c="dimmed">
            {reservedByOthers.length} page{reservedByOthers.length === 1 ? "" : "s"} reserved by other reviewers
          </Text>
        )}
        <ScrollArea style={{ flex: 1 }}>{queueList}</ScrollArea>
      </Box>

      {current && (
        <Stack flex={1} gap="xs">
          {pageLost && lostPage && (
            // Sticks below the app header while scrolling a long page, so
            // the reason (and its buttons) never scroll out of view.
            <Alert
              color={lostPage.saved ? "blue" : "red"}
              title={LOST_TITLES[lostPage.kind]}
              data-testid="lost-page-banner"
              style={{ position: "sticky", top: 70, zIndex: 5, boxShadow: "var(--mantine-shadow-md)" }}
            >
              <Text size="sm">
                {lostPage.freeAgain
                  ? "It's free again now. Reloading brings in the latest saved text and replaces what's shown below, so copy anything you need first."
                  : lostPage.saved
                    ? `${lostPage.message} Everything you changed here was saved first.`
                    : lostPage.kind === "moved"
                      ? `${lostPage.message} Anything shown below that hadn't saved yet exists only in this window.`
                      : `${lostPage.message} It's read-only here. Your version is still shown below but hasn't been saved.`}
              </Text>
              <Group gap="xs" mt="xs">
                {!lostPage.saved && (
                  <Button size="xs" variant="light" color="red" onClick={copyMyVersion}>
                    Copy my version
                  </Button>
                )}
                {lostPage.freeAgain && (
                  <Button size="xs" onClick={() => tryResumeRef.current(lostPage.pageId, true)}>
                    Reload and continue
                  </Button>
                )}
                {lostPage.kind === "stale" ? (
                  <Button size="xs" onClick={reloadLostPage}>
                    Reload page
                  </Button>
                ) : (
                  <Button size="xs" onClick={leaveLostPage}>
                    Next page
                  </Button>
                )}
              </Group>
            </Alert>
          )}
          <Stack
            gap="xs"
            data-testid="page-content"
            style={{ transition: "opacity 200ms, filter 200ms", ...(pageLost ? LOCKED_STYLE : {}) }}
          >
          {current.model && (
            <Badge size="sm" variant="light" color={modelColor(current.model)} style={{ alignSelf: "flex-start" }}>
              Transcribed with {current.model}
              {current.engine ? ` (${current.engine})` : ""}
            </Badge>
          )}
          {/* A flag whose `line` doesn't match any of the page's current
              lines (e.g. one the model raised against a header/margin
              area it never actually included as a real transcribed
              line) would otherwise never render anywhere -- invisible,
              but still an open flag blocking Save (confirmed on a real
              page: a1968365's date flag, line 0, with no line 0 in its
              own transcription at all). Surfaced here instead so it's
              always resolvable. */}
          {orphanFlags.length > 0 && (
            <Group gap="xs" wrap="wrap">
              {orphanFlags.map((group) => (
                <FlagPopover
                  key={groupKey(group)}
                  flags={group}
                  label={
                    <>
                      &nbsp;⚠&nbsp;(unanchored) {Array.from(new Set(group.map((f) => f.text))).join(" / ")}&nbsp;
                    </>
                  }
                  isOpen={activeFlagId === groupKey(group)}
                  onOpenChange={(open) => setActiveFlagId(open ? groupKey(group) : null)}
                  onResolve={(replacement, lang) => resolveFlagGroup(group, replacement, lang)}
                  fontSizePx={fontSizePx}
                />
              ))}
            </Group>
          )}
          <Group align="flex-start" gap="xl" wrap="nowrap">
          <Box
            style={{
              flex: "0 0 45%",
              borderLeft: `3px solid var(--mantine-color-${modelColor(current.model)}-6)`,
              paddingLeft: 8,
            }}
          >
            {/* A separate, unpadded positioning context from the Box above:
                an absolutely-positioned child's containing block is its
                nearest positioned ancestor's *padding box*, but the <img>
                below (normal-flow content) starts after that ancestor's own
                padding too -- so if the overlays shared that padded Box as
                their positioned ancestor, every one of them would anchor
                `paddingLeft` short of where the image itself actually
                starts. Confirmed as a real, if subtle, left/top offset on a
                real page: the dashboard's flag box and the true OCR box
                were both basically on the right word, just not flush with
                it the way they should have been. */}
            <OriginalProblemAlert page={current} imageFailed={imgFailedFor === current.page_id} />
            {placement.shift > 0 && <Box h={placement.shift} />}
            <Box pos="relative">
              <img
                ref={imgRef}
                src={`/api/projects/${projectId}/pages/${current.page_id}/image`}
                alt="scan"
                onError={() => setImgFailedFor(current.page_id)}
                // No border/radius here: a border directly on the measured
                // <img> element eats into its own rendered box without the
                // absolutely-positioned overlay accounting for it, silently
                // offsetting every flag box by the border width.
                style={{ width: "100%", display: "block" }}
                onLoad={(e) => {
                  const el = e.currentTarget;
                  setImgNaturalSize({ w: el.naturalWidth, h: el.naturalHeight });
                  setImgRenderedSize({ w: el.clientWidth, h: el.clientHeight }); // first paint; the ResizeObserver above corrects it afterward if the layout shifts
                }}
              />
              {scale !== null &&
                scaleX !== null &&
                flags.map((f) =>
                  f.bbox ? (
                    // pointerEvents stays "none" below so this overlay never
                    // blocks clicking the text underneath -- which also means
                    // a title tooltip here would never actually show.
                    <Box
                      key={f.id}
                      pos="absolute"
                      style={{
                        left: f.bbox.x0 * scaleX,
                        top: f.bbox.y0 * scale,
                        width: (f.bbox.x1 - f.bbox.x0) * scaleX,
                        height: (f.bbox.y1 - f.bbox.y0) * scale,
                        border: `2px ${f.bbox_approx ? "dashed" : "solid"} var(--mantine-color-${
                          f.status !== "open"
                            ? f.lang
                              ? FLAG_COLOR.resolvedNonEnglish
                              : FLAG_COLOR.resolved
                            : activeFlagId === f.id
                              ? FLAG_COLOR.active
                              : FLAG_COLOR.open
                        }-6)`,
                        opacity: f.bbox_approx ? 0.6 : 1,
                        borderRadius: 2,
                        pointerEvents: "none",
                      }}
                    />
                  ) : null
                )}
            </Box>
          </Box>

          {/* Scrolls horizontally, not wrapping -- a line's text never
              wraps (see `whiteSpace: "nowrap"` below), so its row is
              always exactly one line tall regardless of content length,
              which is what keeps every row's position an exact multiple
              of the page's uniform line pitch. A line too long to fit
              the column's width just scrolls sideways instead of
              wrapping (or shifting any line's vertical position).
              Mantine's ScrollArea (type="always"), not plain
              `overflowX: "auto"` -- a bare CSS overflow scrollbar is an
              OS-controlled overlay on most platforms (invisible until
              you're actively scrolling, or hovering, depending on OS
              settings), which made the fact that a line could be
              scrolled at all easy to miss entirely. */}
          <ScrollArea type="always" scrollbars="x" style={{ flex: 1 }}>
          <Box
            pos="relative"
            style={{
              minHeight:
                imgRenderedSize || placement.after !== null
                  ? Math.max((imgRenderedSize?.h ?? 0) + placement.shift, (placement.after ?? 0) + pitch)
                  : undefined,
            }}
            data-testid="review-lines"
          >
            <NeighborLine neighbor={around?.previous} where="before" top={placement.before} fontSizePx={fontSizePx} />
            {lines.map((line) => {
              // Exactly the scaled anchor, nothing else added -- the
              // backend already guarantees every gap between lines is
              // identical (see pages_review.py's
              // _apply_even_spacing_cadence), and this is the one place
              // that has to not disturb that: no extra margin, no
              // content-driven adjustment. A line whose text needs more
              // room than its slot just overflows past it visually
              // rather than shifting its own (or any other line's)
              // position off the uniform grid.
              const top = line.y !== null && scale !== null ? line.y * scale + placement.shift : null;
              const isEditing = editingLineN === line.n;
              const lineMarker = dateMarkers.find((m) => m.line_n === line.n) ?? null;
              const lineCandidate =
                lineMarker || dismissedCandidateLines.has(line.n) ? null : dateCandidates.find((c) => c.line_n === line.n) ?? null;
              const layout = lineLayout.get(line.n);
              // Narrowed to "null unless this line's own popover is the
              // one that's open" -- NOT the raw activeFlagId -- so that
              // opening/closing a popover only changes this prop for the
              // (at most two) lines actually involved, not for all of
              // them. See Line's own comment for why that's the whole
              // point.
              const groupKeysOnThisLine = layout
                ? [...layout.segments.flatMap((s) => (s.group ? [groupKey(s.group)] : [])), ...layout.unlocated.map(groupKey)]
                : [];
              const activeGroupKey = activeFlagId !== null && groupKeysOnThisLine.includes(activeFlagId) ? activeFlagId : null;
              const langTagText = langTagPrompt?.lineN === line.n ? langTagPrompt.text : null;

              return (
                <Line
                  key={line.n}
                  line={line}
                  layout={layout}
                  isEditing={isEditing}
                  top={top}
                  fontSizePx={fontSizePx}
                  lineMarker={lineMarker}
                  lineCandidate={lineCandidate}
                  activeGroupKey={activeGroupKey}
                  langTagText={langTagText}
                  editingInputRef={editingInputRef}
                  liveEditTextRef={liveEditTextRef}
                  onSetActiveGroup={setActiveFlagId}
                  onResolveGroup={resolveFlagGroup}
                  onStartEdit={startEditingLine}
                  onCommitEdit={commitLineEdit}
                  onStartLangTag={startLangTag}
                  onSelectLangTag={selectLangTag}
                  onInsertBefore={insertLineBefore}
                  onToggleNewParagraph={toggleNewParagraph}
                  onRemoveLine={removeLine}
                  onConfirmDateMarker={confirmDateMarker}
                  onRemoveDateMarker={removeDateMarker}
                  onDismissCandidate={dismissCandidate}
                />
              );
            })}
            <NeighborLine neighbor={around?.next} where="after" top={placement.after} fontSizePx={fontSizePx} />
          </Box>
          </ScrollArea>
          </Group>
          </Stack>
        </Stack>
      )}

      {(current || saveState.status === "retrying" || saveState.status === "failed") && (
        <Group gap="sm" pos="fixed" bottom={24} right={24} wrap="nowrap">
          <SaveStatusIndicator state={saveState} onRetry={() => saver.retryNow()} />
          {current && (
            <Button
              variant="light"
              color="grape"
              onClick={() => setBoxing(true)}
              disabled={pageLost}
              title="Box a picture on this page, to show alongside its text in the reader and exports"
            >
              Pictures{picturesHere ? ` (${picturesHere})` : ""}
            </Button>
          )}
          {current && boxing && (
            <PictureBoxEditor
              projectId={projectId}
              pageId={current.page_id}
              opened={boxing}
              onClose={() => setBoxing(false)}
              onChanged={(list) => setPictureCount({ pageId: current.page_id, n: list.length })}
            />
          )}
          {current && (
            <Tooltip
              label={
                pageLost
                  ? "This page is read-only in this window"
                  : !canMarkReviewed
                    ? `Still open: ${openFlags.length} flagged word${openFlags.length === 1 ? "" : "s"}, ${unaddressedDateCandidates.length} date${unaddressedDateCandidates.length === 1 ? "" : "s"}`
                    : "Save & mark reviewed"
              }
              disabled={canMarkReviewed && !pageLost}
            >
              <Button onClick={save} disabled={!canMarkReviewed || pageLost}>
                Save &amp; mark reviewed
              </Button>
            </Tooltip>
          )}
        </Group>
      )}
    </Group>
  );
}
