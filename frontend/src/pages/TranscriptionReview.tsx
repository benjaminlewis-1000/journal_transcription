import { Alert, Badge, Box, Button, Group, Stack, Text, Title } from "@mantine/core";
import { notifications } from "@mantine/notifications";
import { useCallback, useEffect, useRef, useState } from "react";
import { useMediaQuery } from "@mantine/hooks";
import { useNavigate, useParams } from "react-router-dom";
import {
  api,
  DateCandidate,
  DateMarker,
  NextReviewPage,
  REVIEW_WINDOW_ID,
  ReviewFlag,
  ReviewLine,
  ReviewPage,
} from "../api/client";
import { OriginalProblemAlert } from "../components/OriginalProblemAlert";
import DesktopReview from "../components/review/DesktopReview";
import PhoneReview, { PHONE_QUERY } from "../components/review/PhoneReview";
import PictureBoxEditor from "../components/PictureBoxEditor";
import { modelColor, placeLabel, QueueList } from "../components/review/QueueList";
import SaveStatusIndicator from "../components/review/SaveStatusIndicator";
import { useActivityHeartbeat } from "../hooks/useActivityHeartbeat";
import { useLineEdits } from "../hooks/review/useLineEdits";
import { useKeepQueueFresh, useReviewQueue } from "../hooks/review/useReviewQueue";
import { useMeasuredHeight } from "../hooks/useMeasuredHeight";
import { usePageImageSize } from "../hooks/review/usePageImageSize";
import { usePageNeighbors } from "../hooks/review/usePageNeighbors";
import { usePictureCount } from "../hooks/review/usePictureCount";
import { computeLineLayouts, groupOverlappingFlags, layoutLineFlags, LineLayout } from "../utils/flagLayout";
import { LINE_HEIGHT_RATIO, LINE_PADDING_BLOCK, MAX_FONT_PX, medianGap, MIN_FONT_PX, neighborPlacement } from "../utils/lineSpacing";
import { conflictCode, isLeaseConflict, PageTextSaver, SaverCallbacks, SaveStatus } from "../utils/pageTextSaver";
import { ReviewChannel, ReviewMessage } from "../utils/reviewChannel";

// After a "released" message, how long to wait before taking the page
// back: a tab-close release goes by sendBeacon and may land just after
// its message does.
const RESUME_DELAY_MS = 300;

// How many pages in a row the screen tries to open by itself (each refused
// because someone took it first) before giving up and saying so.
const MAX_AUTO_TRIES = 5;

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

// A page the screen picked by itself: where it carries on from (null: the
// reviewer's own place), what to do if nothing else is free, and the
// server's answer, to say where it went (see goToNext).
type AutoPick = { from: string | null; onEnd: () => void; next: NextReviewPage };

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


// The queue's box: filling the rest of a column (the side panel, the
// phone's drawer), or on the phone's screen by itself, most of its height.
// Kept here, not written inline, so they stay the same object every render.
const QUEUE_FILL: React.CSSProperties = { flex: 1, minHeight: 0 };
const QUEUE_ALONE: React.CSSProperties = { height: "calc(100dvh - 150px)" };

export default function TranscriptionReview() {
  const { projectId } = useParams();
  const navigate = useNavigate();
  const { queue, setQueue, myUserId, loadQueueRef, onQueueLoadedRef } = useReviewQueue(projectId);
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
  const [lineLayout, setLineLayout] = useState<Map<number, LineLayout>>(new Map());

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
  // The page picture's natural and drawn sizes (see usePageImageSize).
  const { imgRef, imgNaturalSize, setImgNaturalSize, imgRenderedSize, setImgRenderedSize } = usePageImageSize(current?.page_id);
  // The page whose picture failed to load, if any -- keyed by page so
  // moving to another page needs no reset.
  const [imgFailedFor, setImgFailedFor] = useState<string | null>(null);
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
  const onSavedRef = useRef<NonNullable<SaverCallbacks["onSaved"]>>(() => undefined);
  const saverRef = useRef<PageTextSaver | null>(null);
  if (saverRef.current === null) {
    saverRef.current = new PageTextSaver(
      (pid, pageId, payload, baseVersion) => api.updatePageText(pid, pageId, payload.lines, payload.markReviewed, baseVersion),
      {
        onStatus: (status, detail) => setSaveState({ status, message: detail.message, pageId: detail.pageId }),
        onConflict: (pageId, message, code) => onLeaseLostRef.current(pageId, message, code, true),
        onSaved: (pageId, saved, latest) => onSavedRef.current(pageId, saved, latest),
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
  editingLineNRef.current = editingLineN;
  linesRef.current = lines;
  currentRef.current = current;
  projectIdRef.current = projectId;
  dateMarkersRef.current = dateMarkers;
  flagsRef.current = flags;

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
  useEffect(() => {
    let lastReturnAt = 0;
    const onReturn = () => {
      if (document.visibilityState !== "visible" || Date.now() - lastReturnAt < 2_000) return;
      lastReturnAt = Date.now();
      checkHoldRef.current();
      loadQueueRef.current();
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

  // The page "Save & mark reviewed" moves on to, asked of the server as
  // soon as a page opens (routers/pages.py's review_next, app/services/
  // review_order.py): the next one in reading order that nobody has open,
  // or, once this reviewer has caught up with someone else, the middle of
  // the longest stretch nobody is working on. Prefetched, so moving on
  // doesn't wait for it. Asked once per page: if someone takes that page
  // meanwhile, opening it is refused and the screen asks again.
  const nextRef = useRef<{ after: string; answer: Promise<NextReviewPage>; failed: boolean } | null>(null);
  useEffect(() => {
    if (!current || !projectId) return;
    const entry = { after: current.page_id, answer: api.reviewNext(projectId, current.page_id), failed: false };
    nextRef.current = entry;
    entry.answer.then(
      (next) => {
        if (next.page_id && nextRef.current === entry) prefetchPage(next.page_id);
      },
      () => {
        entry.failed = true; // asked again when it's needed
      }
    );
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [current?.page_id]);


  // The words just before and after this page (see usePageNeighbors).
  const around = usePageNeighbors(projectId, current?.page_id, saver);

  // Boxed pictures on this page (see PictureBoxEditor): how many, for the
  // button, and whether the drawing window is open.
  const { picturesHere, setPictureCount, boxing, setBoxing } = usePictureCount(projectId, current?.page_id);
  // A phone gets its own layout of this same screen (PhoneReview): the
  // same state, saves and locks, drawn a line at a time. Read on the
  // first render, so a phone never draws the computer layout first.
  const isPhone = useMediaQuery(PHONE_QUERY, undefined, { getInitialValueInEffect: false });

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
  // atomic UPDATE), not anything client-side. `explicit`: the reviewer
  // clicked this page, so a page open in their other window is moved here
  // instead of skipped. `takeOver`: that move's own acquire. `auto`: the
  // screen picked this page itself (see goToNext), so if someone got
  // there first it asks for another, passing over `triedPageIds`, instead
  // of stopping with a notification.
  const openPage = (
    pageId: string,
    triedPageIds: Set<string> = new Set(),
    opts: { explicit?: boolean; takeOver?: boolean; auto?: AutoPick } = {}
  ) => {
    if (!projectId) return;
    navigationRef.current++;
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
        firstPageRef.current = "found";
        if (opts.auto) announceMove(opts.auto.next);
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
        // Taken (or reviewed) since the screen picked it: ask for another.
        // Anything else -- a page clicked in the queue, or an error that
        // isn't a refusal -- says why and stays put.
        if (opts.auto && isLeaseConflict(err) && triedPageIds.size + 1 < MAX_AUTO_TRIES) {
          goToNext(opts.auto.from, opts.auto.onEnd, undefined, new Set(triedPageIds).add(pageId));
          return;
        }
        notifications.show({ message: err.message, color: "orange" });
      });
  };

  // Opens the page the server says comes after `from` (the page just
  // finished or left; null: this reviewer's own place, for the screen's
  // first page), or with nothing free, calls `onEnd`. `answer`: the answer
  // already asked for (nextRef). `tried`: pages refused on the way here.
  // Gives up if another page is opened meanwhile (a click in the queue).
  const navigationRef = useRef(0);
  const goToNext = (from: string | null, onEnd: () => void, answer?: Promise<NextReviewPage>, tried: Set<string> = new Set()) => {
    if (!projectId) return;
    const navigation = ++navigationRef.current;
    (answer ?? api.reviewNext(projectId, from, [...tried])).then(
      (next) => {
        if (navigationRef.current !== navigation) return;
        if (next.page_id && !tried.has(next.page_id)) {
          // The latest render's openPage: this one's may be from before
          // the page on screen changed.
          openPageRef.current(next.page_id, tried, { auto: { from, onEnd, next } });
          return;
        }
        if (tried.size) notifications.show({ message: "No other unreserved pages left in the queue.", color: "orange" });
        onEnd();
      },
      (err: Error) => {
        if (navigationRef.current !== navigation) return;
        notifications.show({ message: `Couldn't work out which page comes next: ${err.message}`, color: "orange" });
        onEnd();
      }
    );
  };

  // Says where the screen has gone when it isn't simply the next page.
  const announceMove = (next: NextReviewPage) => {
    const place = placeLabel(next.notebook_label, next.seq);
    if (!place || next.reason === "next" || !next.reason) return;
    notifications.show({
      title: next.reason === "caught_up" ? `On to ${place}` : `Starting at ${place}`,
      message:
        next.reason === "caught_up"
          ? "You caught up with another reviewer, so you've moved to the middle of the longest stretch nobody is working on."
          : "Someone else is reviewing this project too, so you're starting in the longest stretch nobody is working on.",
      color: "blue",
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
  // The screen's first page: the server's pick, after this reviewer's own
  // place, asked for on opening. With nothing free then (an empty queue, or
  // every page open elsewhere), asked again by each fetch of the queue that
  // shows a free page (onQueueLoadedRef), until one opens. Only one ask at a
  // time: under StrictMode the effect below runs twice on mount, and a
  // second open of the same page used to wipe out the first one's picture
  // measurements (confirmed live 2026-12-15; see applyPage). "found" for
  // good once a page is picked, so the end of the queue stays empty.
  const firstPageRef = useRef<"waiting" | "asking" | "found">("waiting");
  const findFirstPage = () => {
    if (firstPageRef.current !== "waiting" || currentRef.current) return;
    firstPageRef.current = "asking";
    goToNext(null, () => {
      if (firstPageRef.current === "asking") firstPageRef.current = "waiting";
    });
  };
  useEffect(() => {
    if (projectId) findFirstPage();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [projectId]);
  // Picking a page from the queue. The same function every render, so the
  // queue's rows aren't all drawn again whenever this screen is.
  const openFromQueue = useCallback((pageId: string) => openPageRef.current(pageId, undefined, { explicit: true }), []);

  // The line edits (dates, inserted lines, paragraphs, flags, language
  // tags) -- see useLineEdits, and the note there on why each is the same
  // function every render.
  const {
    confirmDateMarker, removeDateMarker, insertLineBefore, insertLineAfter, removeLine, toggleNewParagraph, resolveFlagGroup, startEditingLine, commitLineEdit, startLangTag, dismissCandidate, selectLangTag,
  } = useLineEdits({
    projectIdRef, currentRef, linesRef, flagsRef, dateMarkersRef, editingLineNRef, liveEditTextRef, pendingCursorPosRef, setLines, setFlags, setDateMarkers, setEditingLineN, setActiveFlagId, setLangTagPrompt, setDismissedCandidateLines, autosaveLines, patchLineLayout, reportMutationError, linesWithLiveEdit,
  });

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

  // Keeps the queue reasonably fresh while it's on screen: which pages are
  // reserved (greyed out), and how many are left. Purely cosmetic
  // (acquirePageLease's own atomic check is what prevents a collision, and
  // it refuses a page already reviewed), so every QUEUE_REFRESH_MS is
  // plenty, plus a refresh whenever this window comes back to the front;
  // pages reviewed in this reviewer's other windows in this browser drop
  // out at once (the "reviewed" message). Never while the window is
  // hidden. On a phone the queue is on screen only while its drawer is open
  // (or there's no page to show): each fetch is the whole queue (220 KB for
  // 1,500 pages), and fetching it in the background was nearly all the
  // data a phone used sitting on a page (30 MB an hour, measured
  // 2026-12-28). A locked page keeps it coming either way: that's how this
  // window sees the page free again (onQueueLoadedRef).
  const [phoneQueueOpen, setPhoneQueueOpen] = useState(false);
  const keepQueueFresh = !isPhone || !current || phoneQueueOpen || pageLost;
  useKeepQueueFresh(projectId, keepQueueFresh, loadQueueRef);
  // Opening the phone's queue fetches it then, so it isn't the list from
  // when the page opened.
  const onPhoneQueueOpenChange = useCallback((open: boolean) => {
    setPhoneQueueOpen(open);
    if (open) loadQueueRef.current();
  }, []);

  // The computer's save bar floats over the bottom right corner of the
  // page; the page leaves room under its end for it, so its last lines
  // (and the next page's first words) can be scrolled clear of the bar
  // instead of ending up underneath it. Measured, since a failed save's
  // message makes the bar taller.
  const [saveBarHeight, saveBarRef] = useMeasuredHeight<HTMLDivElement>();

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

    // Straight on to the page that follows it, already asked for and
    // prefetched when this one opened (see nextRef).
    setQueue((prev) => prev.filter((item) => item.page_id !== savedPageId));
    const asked = nextRef.current;
    goToNext(
      savedPageId,
      () => {
        // Nothing left that's free: nothing comes next to release this one.
        setCurrent(null);
        wantedPageIdRef.current = null;
        releaseAfterSaves(projectId, savedPageId);
      },
      asked && asked.after === savedPageId && !asked.failed ? asked.answer : undefined
    );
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

  // A save's answer brings the dates its lines show, so a date just typed
  // or fixed gets its suggestion without opening the page again. Only the
  // newest save's answer counts (an older one shows the lines as they
  // were), and only for the page that's on screen and staying there: while
  // one page gives way to another, currentRef still shows the old one and
  // wantedPageIdRef already names the new one, and an answer for either
  // would land on the wrong page. Set only when they changed, so lines
  // with a date aren't drawn again for nothing.
  onSavedRef.current = (pageId, saved, latest) => {
    const found = saved?.date_candidates;
    if (!found || !latest || wantedPageIdRef.current !== pageId || currentRef.current?.page_id !== pageId) return;
    setDateCandidates((shown) => (JSON.stringify(shown) === JSON.stringify(found) ? shown : found));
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
    if (firstPageRef.current === "waiting" && items.some((item) => !item.leased_by)) findFirstPage();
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

  // "Next page" on a lost page's banner. Asked again rather than using the
  // answer from when the page opened: whoever has the page now may be the
  // one this reviewer has caught up with.
  const leaveLostPage = () => {
    if (!current) return;
    const lostId = current.page_id;
    setQueue((prev) => prev.filter((item) => item.page_id !== lostId));
    goToNext(lostId, () => {
      setCurrent(null);
      setLostPage(null);
    });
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

  // Only the rows in view are drawn (see QueueList), in a box of its own:
  // the side panel's or the phone drawer's height, or the phone's screen
  // while its first page loads.
  const queueList = (style: React.CSSProperties) => (
    <QueueList items={queue} currentPageId={current?.page_id ?? null} myUserId={myUserId} onOpen={openFromQueue} style={style} />
  );

  // Shared by both layouts.
  const lostBanner =
    pageLost && lostPage ? (
      // Sticks below the app header while scrolling a long page, so
      // the reason (and its buttons) never scroll out of view.
      <Alert
        color={lostPage.saved ? "blue" : "red"}
        title={LOST_TITLES[lostPage.kind]}
        data-testid="lost-page-banner"
        style={{ position: "sticky", top: isPhone ? 100 : 70, zIndex: 5, boxShadow: "var(--mantine-shadow-md)" }}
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
    ) : null;
  const saveStatus = <SaveStatusIndicator state={saveState} onRetry={() => saver.retryNow()} />;
  const pictures = current && (
    <>
      <Button
        variant="light"
        color="grape"
        px={isPhone ? 12 : undefined}
        onClick={() => setBoxing(true)}
        disabled={pageLost}
        title="Box a picture on this page, to show alongside its text in the reader and exports"
      >
        Pictures{picturesHere ? ` (${picturesHere})` : ""}
      </Button>
      {boxing && (
        <PictureBoxEditor
          projectId={projectId}
          pageId={current.page_id}
          opened={boxing}
          onClose={() => setBoxing(false)}
          onChanged={(list) => setPictureCount({ pageId: current.page_id, n: list.length })}
        />
      )}
    </>
  );

  if (isPhone) {
    if (!current) {
      return (
        <Stack gap="xs" data-testid="phone-review-empty">
          <Title order={4}>Queue ({queue.length})</Title>
          {reservedByOthers.length > 0 && (
            <Text size="xs" c="dimmed">
              {reservedByOthers.length} page{reservedByOthers.length === 1 ? "" : "s"} reserved by other reviewers
            </Text>
          )}
          {queueList(QUEUE_ALONE)}
          {(saveState.status === "retrying" || saveState.status === "failed") && saveStatus}
        </Stack>
      );
    }
    return (
      <PhoneReview
        pageId={current.page_id}
        place={placeLabel(current.notebook_label, current.seq)}
        imageUrl={`/api/projects/${projectId}/pages/${current.page_id}/image`}
        natural={imgNaturalSize}
        pitch={pitchNatural}
        lines={lines}
        lineLayout={lineLayout}
        flags={flags}
        activeFlagId={activeFlagId}
        dateMarkers={dateMarkers}
        dateCandidates={dateCandidates}
        dismissedCandidateLines={dismissedCandidateLines}
        around={around}
        queue={{ count: queue.length, reservedByOthers: reservedByOthers.length, list: queueList(QUEUE_FILL) }}
        onQueueOpenChange={onPhoneQueueOpenChange}
        modelBadge={
          current.model && (
            <Badge size="sm" variant="light" color={modelColor(current.model)}>
              {current.model}
            </Badge>
          )
        }
        lostBanner={lostBanner}
        locked={pageLost}
        originalProblem={<OriginalProblemAlert page={current} imageFailed={imgFailedFor === current.page_id} />}
        orphanFlags={orphanFlags}
        openFlagCount={openFlags.length}
        openDateCount={unaddressedDateCandidates.length}
        canMarkReviewed={canMarkReviewed}
        saveStatus={saveStatus}
        pictures={pictures}
        onSave={save}
        onImageLoad={setImgNaturalSize}
        onImageError={() => setImgFailedFor(current.page_id)}
        onSetActiveGroup={setActiveFlagId}
        onResolveGroup={resolveFlagGroup}
        editingLineN={editingLineN}
        liveEditTextRef={liveEditTextRef}
        langTagPrompt={langTagPrompt}
        onStartEdit={startEditingLine}
        onCommitEdit={commitLineEdit}
        onStartLangTag={startLangTag}
        onSelectLangTag={selectLangTag}
        onCancelLangTag={() => setLangTagPrompt(null)}
        onInsertBefore={insertLineBefore}
        onInsertAfter={insertLineAfter}
        onToggleNewParagraph={toggleNewParagraph}
        onRemoveLine={removeLine}
        onConfirmDateMarker={confirmDateMarker}
        onRemoveDateMarker={removeDateMarker}
        onDismissCandidate={dismissCandidate}
      />
    );
  }

  return (
    <DesktopReview
      queue={queue}
      reservedByOthers={reservedByOthers}
      queueList={queueList(QUEUE_FILL)}
      projectId={projectId}
      current={current}
      lines={lines}
      flags={flags}
      lineLayout={lineLayout}
      dateMarkers={dateMarkers}
      dateCandidates={dateCandidates}
      dismissedCandidateLines={dismissedCandidateLines}
      around={around}
      orphanFlags={orphanFlags}
      openFlags={openFlags}
      unaddressedDateCandidates={unaddressedDateCandidates}
      canMarkReviewed={canMarkReviewed}
      pageLost={pageLost}
      lostBanner={lostBanner}
      activeFlagId={activeFlagId}
      setActiveFlagId={setActiveFlagId}
      editingLineN={editingLineN}
      langTagPrompt={langTagPrompt}
      editingInputRef={editingInputRef}
      liveEditTextRef={liveEditTextRef}
      resolveFlagGroup={resolveFlagGroup}
      startEditingLine={startEditingLine}
      commitLineEdit={commitLineEdit}
      startLangTag={startLangTag}
      selectLangTag={selectLangTag}
      insertLineBefore={insertLineBefore}
      insertLineAfter={insertLineAfter}
      toggleNewParagraph={toggleNewParagraph}
      removeLine={removeLine}
      confirmDateMarker={confirmDateMarker}
      removeDateMarker={removeDateMarker}
      dismissCandidate={dismissCandidate}
      imgRef={imgRef}
      imgFailedFor={imgFailedFor}
      setImgFailedFor={setImgFailedFor}
      setImgNaturalSize={setImgNaturalSize}
      setImgRenderedSize={setImgRenderedSize}
      imgRenderedSize={imgRenderedSize}
      scale={scale}
      scaleX={scaleX}
      fontSizePx={fontSizePx}
      pitch={pitch}
      placement={placement}
      saveBarRef={saveBarRef}
      saveBarHeight={saveBarHeight}
      saveState={saveState}
      saveStatus={saveStatus}
      pictures={pictures}
      save={save}
    />
  );
}
