import { useEffect, useRef } from "react";

// Back closes what's open: Android's back gesture or button, an iPhone's
// swipe from the edge, or the browser's own back button closes the panel
// on top (a drawer, a sheet, a full-screen view) instead of leaving the
// screen under it.
//
// Each open panel adds a step to the browser's history, at the same
// address, marked with the panels open there. Back lands on a step
// without the last one, so it closes. A panel closed any other way (its
// ×, a choice, a tap outside it) takes its step back off, so back never
// lands on a step that does nothing. A step with no mark has nothing
// open: the screen as it was, or another page the app went to.
//
// History moves one way at a time: while a move of ours is under way,
// nothing else is added or taken off, and once it lands everything is
// checked again. Only marked steps are ever gone back over, so this
// can't step off the screen it's on.

const KEY = "openPanels";

type Panel = { id: string; close: () => void };

// The panels open now, the first opened first.
const open: Panel[] = [];
// A history.go() of ours that hasn't landed yet.
let moving = false;
let checkQueued = false;
// How long a panel that closed itself leaves its step before taking it
// off, in case a back of the user's own is on its way: a mouse's back
// button takes the focus from a line being typed (which finishes it,
// closing its editor) before the browser goes back, and the two moves
// together went back off the screen. A back arriving meanwhile takes the
// step off itself.
export const STEP_OFF_MS = 300;
let stepOffTimer: ReturnType<typeof setTimeout> | null = null;
let made = 0;
// Ids unique to this load, so a step left from before a reload can't be
// taken for a panel open now.
const loadId = Math.random().toString(36).slice(2, 8);

/** The panels open on the step the browser is on (none on a step without
 * the mark). */
function marked(): string[] {
  const ids = (window.history.state as Record<string, unknown> | null)?.[KEY];
  return Array.isArray(ids) ? ids : [];
}

const step = (ids: string[]) => ({ ...(window.history.state ?? {}), [KEY]: ids });

/** Brings history in line with the panels open: back over the steps of
 * panels since closed, then a step for each panel opened since. A panel
 * opened as another closed (a line's menu giving way to its editor) takes
 * over the closed one's step instead of going back and adding one: Chrome
 * skips, on back, a step that a page added without being tapped first,
 * and the move back would come between the tap and the new step. */
function check(waited = false) {
  if (moving) return; // checked again when it lands
  const here = marked();
  const want = open.map((p) => p.id);
  let same = 0;
  while (same < here.length && same < want.length && here[same] === want[same]) same++;
  const gone = here.length - same;
  const added = want.length - same;
  const goBack = added > 0 ? gone - 1 : gone;
  if (goBack > 0) {
    if (added === 0 && !waited) {
      if (stepOffTimer === null) {
        stepOffTimer = setTimeout(() => {
          stepOffTimer = null;
          check(true);
        }, STEP_OFF_MS);
      }
      return;
    }
    moving = true;
    window.history.go(-goBack);
    return;
  }
  if (added === 0) return;
  // Going back to the screen as it is now, not to where it was scrolled
  // when the panel opened (a line gone to from the whole page, say).
  window.history.scrollRestoration = "manual";
  let from = same;
  if (gone === 1) window.history.replaceState(step(want.slice(0, ++from)), "");
  for (let i = from; i < want.length; i++) window.history.pushState(step(want.slice(0, i + 1)), "");
}

/** Once the effects of a render have all run, so a panel closing and
 * another opening at once (a line's menu giving way to its editor) come
 * to one move. */
function checkSoon() {
  if (checkQueued) return;
  checkQueued = true;
  queueMicrotask(() => {
    checkQueued = false;
    check();
  });
}

window.addEventListener("popstate", () => {
  const ours = moving;
  moving = false;
  if (!ours) {
    // Back (or forward): close the panels the step it landed on doesn't
    // have, the last opened first.
    const here = new Set(marked());
    for (let i = open.length - 1; i >= 0; i--) {
      if (!here.has(open[i].id)) open.splice(i, 1)[0].close();
    }
  }
  check();
});

/** Back closes this panel while `opened` (see the top of this file). */
export function useBackCloses(opened: boolean, close: () => void) {
  const closeRef = useRef(close);
  closeRef.current = close;
  useEffect(() => {
    if (!opened) return;
    const panel: Panel = { id: `${loadId}-${++made}`, close: () => closeRef.current() };
    open.push(panel);
    checkSoon();
    return () => {
      // Still in the list: closed some other way than back.
      const at = open.indexOf(panel);
      if (at !== -1) open.splice(at, 1);
      checkSoon();
    };
  }, [opened]);
}

/** For tests: whether history has caught up with the panels open. */
export function backClosesSettled() {
  return !moving && !checkQueued && stepOffTimer === null && marked().join() === open.map((p) => p.id).join();
}
