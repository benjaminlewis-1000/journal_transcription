import { useEffect, useRef, useState } from "react";
import { api, IngestStatus } from "../api/client";

const POLL_INTERVAL_MS = 1_000;

/** Fetches the project's current ingest status once on mount (in case
 * one's already running -- e.g. triggered by the background auto-
 * discovery watcher, or from before a page reload) and keeps polling if
 * so; exposes `trigger()` to start a new one. Stops polling once a run
 * is done/failed rather than polling forever.
 */
export function useIngestStatus(projectId: string) {
  const [status, setStatus] = useState<IngestStatus | null>(null);
  const timeoutRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const stoppedRef = useRef(false);

  const scheduleNextPoll = () => {
    if (stoppedRef.current) return;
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
    poll();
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
