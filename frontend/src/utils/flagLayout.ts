import type { ReviewFlag, ReviewLine } from "../api/client";

// Where each flagged word sits in its line's text, and which flags share
// the same words -- for the review screen's computer and phone layouts
// alike. Moved here unchanged from pages/TranscriptionReview.tsx (audit
// #50); the copy of fuzzyAnchorTextFor that nothing called was dropped,
// its note kept on the function that does the work.

/** One line's text cut into plain and flagged pieces, plus the flag groups
 * whose words couldn't be found in it (see layoutLineFlags). */
export type LineLayout = { segments: { text: string; group: ReviewFlag[] | null }[]; unlocated: ReviewFlag[][] };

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
export function anchorTextForCandidates(lineText: string, candidates: string[]): string | null {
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

/** Exact-match fallback for when a flag's own spelling (text, or every
 * alt) disagrees with the line's actual spelling -- confirmed on a real
 * page: flag text "Elisabete" (alts ["Elisabete", "Elizabeth"]), line
 * read "Elizabete" -- none of the three match verbatim. Scans the
 * line's words for the closest one by edit distance to flag.text or any
 * alt, within a threshold loose enough to catch a one/two-letter spelling
 * slip but not loose enough to misfire on an unrelated short word.
 */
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
export function groupOverlappingFlags(lineFlags: ReviewFlag[]): ReviewFlag[][] {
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

export function groupKey(group: ReviewFlag[]): string {
  return group.map((f) => f.id).join("+");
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
export function layoutLineFlags(
  lineText: string,
  lineFlags: ReviewFlag[]
): LineLayout {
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
      // Words lying wholly inside words already flagged are about those
      // same words: one group, one highlight showing both reasons, one
      // choice settling both. Resolving replaces the group's longest
      // words found in the line (anchorTextForCandidates), which are the
      // outer flag's -- the very words highlighted. Confirmed live on
      // 626fcd61 (2026-12-28): "Because" and "Because he acted totally"
      // weren't grouped by their boxes (the phrase's was a bad estimate,
      // two lines down), so "Because" showed as ⚠ not found in a line
      // plainly holding it. Words only partly overlapping still can't
      // share one highlight (neither flag's words would be the ones
      // replaced), so they stay listed after the line.
      const outer = kept[kept.length - 1];
      if (outer && m.end <= outer.end) {
        outer.group = [...outer.group, ...m.group];
      } else {
        unlocated.push(m.group);
      }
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

/** Every flagged line's layout, worked out once per page load (see the
 * review screen's lineLayout state). */
export const computeLineLayouts = (lns: ReviewLine[], flgs: ReviewFlag[]): Map<number, LineLayout> => {
  const map = new Map<number, LineLayout>();
  for (const line of lns) {
    const lineFlags = flgs.filter((f) => f.line === line.n && f.text !== "");
    if (lineFlags.length) map.set(line.n, layoutLineFlags(line.text, lineFlags));
  }
  return map;
};
