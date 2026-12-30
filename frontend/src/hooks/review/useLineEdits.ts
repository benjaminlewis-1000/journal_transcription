import { useCallback } from "react";
import type { Dispatch, MutableRefObject, SetStateAction } from "react";
import { api, DateMarker, ReviewFlag, ReviewLine, ReviewPage } from "../../api/client";
import { clickedCharIndex } from "../../utils/caret";
import { anchorTextForCandidates } from "../../utils/flagLayout";

// The review screen's line edits: confirming and removing dates, inserting
// and removing lines, paragraph marks, resolving flags, tagging words as
// another language. Moved here unchanged from pages/TranscriptionReview.tsx
// (audit #50).

type Ref<T> = MutableRefObject<T>;
type Setter<T> = Dispatch<SetStateAction<T>>;

/** What the line edits read (through refs, so each handler can be the same
 * function every render -- see the note on the first one below) and
 * change, all the review screen's own. */
export type LineEditDeps = {
  projectIdRef: Ref<string | undefined>;
  currentRef: Ref<ReviewPage | null>;
  linesRef: Ref<ReviewLine[]>;
  flagsRef: Ref<ReviewFlag[]>;
  dateMarkersRef: Ref<DateMarker[]>;
  editingLineNRef: Ref<number | null>;
  liveEditTextRef: Ref<string | null>;
  pendingCursorPosRef: Ref<number | null>;
  setLines: Setter<ReviewLine[]>;
  setFlags: Setter<ReviewFlag[]>;
  setDateMarkers: Setter<DateMarker[]>;
  setEditingLineN: Setter<number | null>;
  setActiveFlagId: Setter<string | null>;
  setLangTagPrompt: Setter<{ lineN: number; text: string } | null>;
  setDismissedCandidateLines: Setter<Set<number>>;
  autosaveLines: (projectId: string, pageId: string, lns: ReviewLine[], markReviewed?: boolean) => void;
  patchLineLayout: (lineN: number, lns: ReviewLine[], flgs: ReviewFlag[]) => void;
  reportMutationError: (pageId: string, err: Error, prefix?: string) => void;
  linesWithLiveEdit: (lns: ReviewLine[], editingN: number | null) => ReviewLine[];
};

export function useLineEdits(deps: LineEditDeps) {
  const {
    projectIdRef, currentRef, linesRef, flagsRef, dateMarkersRef, editingLineNRef, liveEditTextRef, pendingCursorPosRef, setLines, setFlags, setDateMarkers, setEditingLineN, setActiveFlagId, setLangTagPrompt, setDismissedCandidateLines, autosaveLines, patchLineLayout, reportMutationError, linesWithLiveEdit,
  } = deps;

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

  // Inserts a blank line between two existing ones (or before the first;
  // below the last is insertLineAfter) at a fractional `n` -- for the real
  // case this is for:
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
    // The box's words start as the new line's own (none), as
    // startEditingLine's do. Left as they were, they were the last edited
    // line's, and a new line left without typing was saved with them.
    liveEditTextRef.current = "";
    setEditingLineN(newN);
  }, []);

  // A blank line under `afterN` (on a page with no lines, `null`: its first
  // line), opened for typing. For writing the transcription missed below
  // a line, such as faint pencil at the end of a page, or anywhere on a page
  // it found no writing on; insertLineBefore covers above the first line
  // and between two. Below the last line it takes a number between that
  // line's and the next whole number, never a whole number itself: the
  // transcription numbers its own lines 1, 2, 3, and a line the screen
  // added has to stay one it added, removable (see removeLine).
  const insertLineAfter = useCallback((afterN: number | null) => {
    const projectId = projectIdRef.current;
    const current = currentRef.current;
    const lines = linesRef.current;
    if (!projectId || !current) return;
    let newN: number;
    if (afterN === null) {
      if (lines.length > 0) return;
      newN = 1;
    } else {
      const nextN = lines.reduce<number | null>((next, l) => (l.n > afterN && (next === null || l.n < next) ? l.n : next), null);
      newN = nextN !== null ? (afterN + nextN) / 2 : (afterN + Math.floor(afterN) + 1) / 2;
    }
    const newLine: ReviewLine = { n: newN, text: "", new_paragraph: false, y: null, inserted: true };
    const next = [...lines, newLine].sort((a, b) => a.n - b.n);
    setLines(next);
    autosaveLines(projectId, current.page_id, next);
    liveEditTextRef.current = ""; // see insertLineBefore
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

  return { confirmDateMarker, removeDateMarker, insertLineBefore, insertLineAfter, removeLine, toggleNewParagraph, resolveFlagGroup, startEditingLine, commitLineEdit, startLangTag, dismissCandidate, selectLangTag };
}
