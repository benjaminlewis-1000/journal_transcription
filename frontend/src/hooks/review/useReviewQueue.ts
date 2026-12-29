import { useEffect, useRef, useState } from "react";
import { api } from "../../api/client";
import type { QueueItem } from "../../components/review/QueueList";

// The review screen's queue: the pages waiting for review, fetched when the
// screen opens (dropping straight into the first free one) and again while
// it's on screen. Moved here from pages/TranscriptionReview.tsx (audit #50).

// How often the queue is fetched again while it's on screen (see
// keepQueueFresh).
export const QUEUE_REFRESH_MS = 30_000;

/** The queue, who's looking at it (to grey out pages reserved by others),
 * and the refs the screen uses to act on each fetch: `loadQueueRef` fetches
 * it again, `onQueueLoadedRef` hears every fetch, `openFirstRef` opens the
 * first free page after the first one. */
export function useReviewQueue(projectId: string | undefined) {
  const [queue, setQueue] = useState<QueueItem[]>([]);
  const [myUserId, setMyUserId] = useState<string | null>(null);
  useEffect(() => {
    api.me().then((me) => setMyUserId(me.id));
  }, []);
  const queueRef = useRef(queue);
  queueRef.current = queue;
  const loadQueueRef = useRef<() => void>(() => undefined);
  const openFirstRef = useRef<(pageId: string) => void>(() => undefined);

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
  const onQueueLoadedRef = useRef<(items: QueueItem[]) => void>(() => undefined);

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
            openFirstRef.current(first.page_id);
          }
        }
      });
    loadQueue();
    // Fetched again while it's on screen (see keepQueueFresh) and whenever
    // this window comes back to the front.
    loadQueueRef.current = loadQueue;
    return () => {
      loadQueueRef.current = () => undefined;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [projectId]);

  return { queue, setQueue, queueRef, myUserId, loadQueueRef, onQueueLoadedRef, openFirstRef };
}

/** Fetches the queue again every QUEUE_REFRESH_MS while `keepFresh` and
 * the window is in view (the screen decides when: see keepQueueFresh). */
export function useKeepQueueFresh(projectId: string | undefined, keepQueueFresh: boolean, loadQueueRef: { current: () => void }) {
  useEffect(() => {
    if (!projectId || !keepQueueFresh) return;
    const interval = setInterval(() => {
      if (document.visibilityState === "visible") loadQueueRef.current();
    }, QUEUE_REFRESH_MS);
    return () => clearInterval(interval);
  }, [projectId, keepQueueFresh]);
}
