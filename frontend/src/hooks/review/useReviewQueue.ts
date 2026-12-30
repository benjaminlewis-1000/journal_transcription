import { useEffect, useRef, useState } from "react";
import { api } from "../../api/client";
import type { QueueItem } from "../../components/review/QueueList";

// The review screen's queue: the pages waiting for review, in reading order,
// fetched when the screen opens and again while it's on screen. Moved here
// from pages/TranscriptionReview.tsx (audit #50). Which page the screen
// opens isn't decided from it: the server says (api.reviewNext).

// How often the queue is fetched again while it's on screen (see
// keepQueueFresh).
export const QUEUE_REFRESH_MS = 30_000;

/** The queue, who's looking at it (to grey out pages reserved by others),
 * and the refs the screen uses to act on each fetch: `loadQueueRef` fetches
 * it again, `onQueueLoadedRef` hears every fetch. */
export function useReviewQueue(projectId: string | undefined) {
  const [queue, setQueue] = useState<QueueItem[]>([]);
  const [myUserId, setMyUserId] = useState<string | null>(null);
  useEffect(() => {
    api.me().then((me) => setMyUserId(me.id));
  }, []);
  const loadQueueRef = useRef<() => void>(() => undefined);
  const onQueueLoadedRef = useRef<(items: QueueItem[]) => void>(() => undefined);

  useEffect(() => {
    if (!projectId) return;
    const loadQueue = () =>
      api.reviewQueue(projectId).then((items) => {
        setQueue(items);
        onQueueLoadedRef.current(items);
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

  return { queue, setQueue, myUserId, loadQueueRef, onQueueLoadedRef };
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
