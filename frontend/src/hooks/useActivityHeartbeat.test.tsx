import { render } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { useActivityHeartbeat } from "./useActivityHeartbeat";
import { api } from "../api/client";

vi.mock("../api/client");

function Probe({ projectId }: { projectId: string | null }) {
  useActivityHeartbeat(projectId);
  return null;
}

function fireActivityAndAdvance(ms: number) {
  window.dispatchEvent(new MouseEvent("mousemove"));
  vi.advanceTimersByTime(ms);
}

function setVisibility(state: "visible" | "hidden") {
  Object.defineProperty(document, "visibilityState", { value: state, configurable: true });
  document.dispatchEvent(new Event("visibilitychange"));
}

describe("useActivityHeartbeat", () => {
  beforeEach(() => {
    vi.useFakeTimers();
    vi.mocked(api.heartbeat).mockResolvedValue(undefined);
    vi.mocked(api.heartbeatBeacon).mockReturnValue(undefined);
    setVisibility("visible");
  });

  afterEach(() => {
    vi.useRealTimers();
    setVisibility("visible");
  });

  it("sends a heartbeat with the project id when there's been activity", () => {
    render(<Probe projectId="p1" />);
    fireActivityAndAdvance(30_000);

    expect(api.heartbeat).toHaveBeenCalledWith("p1");
  });

  it("sends a heartbeat with null (admin tasks) when projectId is null, not skipping it", () => {
    render(<Probe projectId={null} />);
    fireActivityAndAdvance(30_000);

    expect(api.heartbeat).toHaveBeenCalledWith(null);
  });

  it("sends no heartbeat at all without any activity", () => {
    render(<Probe projectId="p1" />);
    vi.advanceTimersByTime(30_000);

    expect(api.heartbeat).not.toHaveBeenCalled();
  });

  it("sends a beacon heartbeat immediately when the tab hides before the 30s tick -- a visit shorter than 30s still counts", () => {
    render(<Probe projectId="p1" />);
    window.dispatchEvent(new MouseEvent("mousemove"));
    vi.advanceTimersByTime(5_000); // well under the 30s interval

    setVisibility("hidden");

    expect(api.heartbeatBeacon).toHaveBeenCalledWith("p1");
    expect(api.heartbeat).not.toHaveBeenCalled(); // the 30s interval itself never fired
  });

  it("sends a beacon heartbeat on pagehide too", () => {
    render(<Probe projectId="p1" />);
    window.dispatchEvent(new MouseEvent("mousemove"));
    vi.advanceTimersByTime(5_000);

    window.dispatchEvent(new Event("pagehide"));

    expect(api.heartbeatBeacon).toHaveBeenCalledWith("p1");
  });

  it("does not send a beacon heartbeat on hide if there was no activity to report", () => {
    render(<Probe projectId="p1" />);
    setVisibility("hidden");

    expect(api.heartbeatBeacon).not.toHaveBeenCalled();
  });

  it("does not double-send once the beacon heartbeat already reported the activity", () => {
    render(<Probe projectId="p1" />);
    window.dispatchEvent(new MouseEvent("mousemove"));
    vi.advanceTimersByTime(5_000);
    setVisibility("hidden");
    expect(api.heartbeatBeacon).toHaveBeenCalledTimes(1);

    setVisibility("visible");
    vi.advanceTimersByTime(30_000); // no new activity since the beacon fired

    expect(api.heartbeat).not.toHaveBeenCalled();
    expect(api.heartbeatBeacon).toHaveBeenCalledTimes(1);
  });
});
