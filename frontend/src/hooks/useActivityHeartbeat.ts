import { useEffect, useRef } from "react";
import { api } from "../api/client";

const HEARTBEAT_INTERVAL_MS = 30_000;

/** Sends a heartbeat every 30s while there's been mouse/key/scroll/touch
 * activity and the tab is visible, PLUS one final heartbeat right away
 * when the tab is hidden/closed if there's been activity the 30s timer
 * hasn't reported yet -- without this, a visit shorter than 30s (open a
 * tab, glance at it, leave) sends no heartbeat at all and that time is
 * invisible to the usage report, not just imprecise. No activity means
 * no heartbeat either way — see app/routers/activity.py for the
 * server-side session logic.
 *
 * `projectId` is null for admin tasks (Admin panel / Settings), not
 * mid-loading-state -- every caller is itself gated on a matched route or
 * an always-mounted admin page, so there's no "not ready yet" case here
 * to guard against. A null project id still tracks, just without one.
 */
export function useActivityHeartbeat(projectId: string | null) {
  const hasActivity = useRef(false);

  useEffect(() => {
    const mark = () => {
      hasActivity.current = true;
    };
    const events = ["mousemove", "mousedown", "keydown", "scroll", "touchstart"];
    events.forEach((e) => window.addEventListener(e, mark, { passive: true }));
    return () => events.forEach((e) => window.removeEventListener(e, mark));
  }, []);

  useEffect(() => {
    const interval = setInterval(() => {
      if (hasActivity.current && document.visibilityState === "visible") {
        hasActivity.current = false;
        api.heartbeat(projectId).catch(() => undefined);
      }
    }, HEARTBEAT_INTERVAL_MS);

    // sendBeacon-based, not the normal fetch above -- a regular request
    // can get killed mid-flight when the tab actually closes, where
    // sendBeacon is browsers' guaranteed fire-and-forget mechanism for
    // exactly this moment. visibilitychange covers switching away from
    // the tab (far more common than a real unload); pagehide covers
    // closing it outright. Either one firing clears hasActivity so the
    // other doesn't send a duplicate for the same stretch of time.
    const sendFinalHeartbeatIfActive = () => {
      if (hasActivity.current) {
        hasActivity.current = false;
        api.heartbeatBeacon(projectId);
      }
    };
    const onVisibilityChange = () => {
      if (document.visibilityState === "hidden") sendFinalHeartbeatIfActive();
    };
    document.addEventListener("visibilitychange", onVisibilityChange);
    window.addEventListener("pagehide", sendFinalHeartbeatIfActive);

    return () => {
      clearInterval(interval);
      document.removeEventListener("visibilitychange", onVisibilityChange);
      window.removeEventListener("pagehide", sendFinalHeartbeatIfActive);
    };
  }, [projectId]);
}
