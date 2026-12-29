import { useEffect, useRef, useState } from "react";
import { api, IngestStatus } from "../api/client";

const POLL_INTERVAL_MS = 1_000;

/** Whether this browser tab has yet to ask for `projectId`'s check on
 * opening (and notes that it now has). sessionStorage lasts as long as
 * the tab does, reloads included, so a reload or coming back to the page
 * doesn't ask again; a new tab does. If the tab's storage can't be used
 * (blocked, a private window), it asks every time -- the server skips a
 * check that succeeded in the last 10 minutes anyway. */
function firstOpenInThisTab(projectId: string): boolean {
  const key = `ingest-checked-on-open:${projectId}`;
  try {
    if (sessionStorage.getItem(key)) return false;
    sessionStorage.setItem(key, "1");
  } catch {
    // can't remember it: ask
  }
  return true;
}

/** Fetches the project's current ingest status once on mount (in case
 * one's already running -- e.g. triggered by the background auto-
 * discovery watcher, or from before a page reload) and keeps polling if
 * so; exposes `trigger()` to start a new one. Stops polling once a run
 * is done/failed rather than polling forever.
 *
 * `checkOnOpen`: the first time this tab shows the project, ask for a
 * check first (audit #45: Drive is otherwise checked once a day), unless
 * one succeeded in the last 10 minutes; the status shown is then that
 * check's.
 */
export function useIngestStatus(projectId: string, { checkOnOpen = false }: { checkOnOpen?: boolean } = {}) {
  const [status, setStatus] = useState<IngestStatus | null>(null);
  const timeoutRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const stoppedRef = useRef(false);

  const scheduleNextPoll = () => {
    if (stoppedRef.current) return;
    if (timeoutRef.current) clearTimeout(timeoutRef.current); // one chain of polls, never two
    timeoutRef.current = setTimeout(poll, POLL_INTERVAL_MS);
  };

  const poll = () => {
    api.ingestStatus(projectId).then((s) => {
      setStatus(s);
      if (s && s.status === "running") scheduleNextPoll();
    });
  };

  useEffect(() => {
    stoppedRef.current = false;
    if (checkOnOpen && firstOpenInThisTab(projectId)) {
      api.triggerIngest(projectId, { ifNotRecent: true }).then(poll, poll);
    } else {
      poll();
    }
    return () => {
      stoppedRef.current = true;
      if (timeoutRef.current) clearTimeout(timeoutRef.current);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [projectId]);

  const trigger = () => {
    api.triggerIngest(projectId).then(poll);
  };

  return { status, trigger };
}
