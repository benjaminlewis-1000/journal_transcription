import { render, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { useIngestStatus } from "./useIngestStatus";
import { api } from "../api/client";

vi.mock("../api/client");

function Probe({ projectId, checkOnOpen }: { projectId: string; checkOnOpen?: boolean }) {
  const { status, trigger } = useIngestStatus(projectId, { checkOnOpen });
  return (
    <div>
      <div data-testid="status">{status ? `${status.status}:${status.phase}` : "none"}</div>
      <button onClick={trigger}>trigger</button>
    </div>
  );
}

describe("useIngestStatus", () => {
  beforeEach(() => sessionStorage.clear());

  it("checks for an already-running ingest on mount and keeps polling it to completion", async () => {
    vi.mocked(api.ingestStatus)
      .mockResolvedValueOnce({
        id: "r1",
        status: "running",
        phase: "listing",
        total_files: null,
        processed_files: 0,
        added_count: 0,
      changed_files: [],
        error: null,
        started_at: "x",
        finished_at: null,
      })
      .mockResolvedValue({
        id: "r1",
        status: "done",
        phase: "done",
        total_files: 2,
        processed_files: 2,
        added_count: 2,
      changed_files: [],
        error: null,
        started_at: "x",
        finished_at: "y",
      });

    const { getByTestId } = render(<Probe projectId="p1" />);

    await waitFor(() => expect(getByTestId("status").textContent).toBe("running:listing"));
    await waitFor(() => expect(getByTestId("status").textContent).toBe("done:done"), { timeout: 2000 });
  });

  it("stops polling once the run is done, instead of polling forever", async () => {
    vi.mocked(api.ingestStatus).mockResolvedValue({
      id: "r1",
      status: "done",
      phase: "done",
      total_files: 1,
      processed_files: 1,
      added_count: 1,
      changed_files: [],
      error: null,
      started_at: "x",
      finished_at: "y",
    });

    render(<Probe projectId="p1" />);
    await waitFor(() => expect(api.ingestStatus).toHaveBeenCalledTimes(1));

    await new Promise((r) => setTimeout(r, 1500)); // longer than one poll interval

    expect(api.ingestStatus).toHaveBeenCalledTimes(1); // no further polling after "done"
  });

  it("trigger() starts a new ingest and begins polling for it", async () => {
    vi.mocked(api.ingestStatus).mockResolvedValue(null); // nothing running yet
    vi.mocked(api.triggerIngest).mockResolvedValue({ ingest_run_id: "r1" });

    const { getByText, getByTestId } = render(<Probe projectId="p1" />);
    await waitFor(() => expect(getByTestId("status").textContent).toBe("none"));

    vi.mocked(api.ingestStatus).mockResolvedValue({
      id: "r1",
      status: "running",
      phase: "adding",
      total_files: 4,
      processed_files: 1,
      added_count: 0,
      changed_files: [],
      error: null,
      started_at: "x",
      finished_at: null,
    });
    getByText("trigger").click();

    expect(api.triggerIngest).toHaveBeenCalledWith("p1");
    await waitFor(() => expect(getByTestId("status").textContent).toBe("running:adding"));
  });

  // --- checkOnOpen (audit #45) ---

  it("with checkOnOpen, asks for a check the first time this tab shows the project, then shows it", async () => {
    vi.mocked(api.triggerIngest).mockResolvedValue({ ingest_run_id: "r2" });
    vi.mocked(api.ingestStatus).mockResolvedValue({
      id: "r2",
      status: "done",
      phase: "done",
      total_files: 2,
      processed_files: 2,
      added_count: 0,
      changed_files: [],
      error: null,
      started_at: "x",
      finished_at: "y",
    });

    const { getByTestId } = render(<Probe projectId="p1" checkOnOpen />);

    await waitFor(() => expect(getByTestId("status").textContent).toBe("done:done"));
    expect(api.triggerIngest).toHaveBeenCalledWith("p1", { ifNotRecent: true });
    expect(api.triggerIngest).toHaveBeenCalledTimes(1);
  });

  it("asks only once per tab for a project, and separately for another", async () => {
    vi.mocked(api.triggerIngest).mockResolvedValue({ ingest_run_id: "r2", skipped: true });
    vi.mocked(api.ingestStatus).mockResolvedValue(null);

    render(<Probe projectId="p1" checkOnOpen />).unmount();
    render(<Probe projectId="p1" checkOnOpen />).unmount();
    render(<Probe projectId="p2" checkOnOpen />).unmount();

    await waitFor(() => expect(api.triggerIngest).toHaveBeenCalledTimes(2));
    expect(vi.mocked(api.triggerIngest).mock.calls.map((c) => c[0])).toEqual(["p1", "p2"]);
  });

  it("still asks when the tab's storage can't be used (the server skips a recent check)", async () => {
    vi.mocked(api.triggerIngest).mockResolvedValue({ ingest_run_id: "r2", skipped: true });
    vi.mocked(api.ingestStatus).mockResolvedValue(null);
    const blocked = vi.spyOn(Storage.prototype, "getItem").mockImplementation(() => {
      throw new DOMException("blocked", "SecurityError");
    });
    try {
      render(<Probe projectId="p1" checkOnOpen />);
      await waitFor(() => expect(api.triggerIngest).toHaveBeenCalledWith("p1", { ifNotRecent: true }));
    } finally {
      blocked.mockRestore();
    }
  });

  it("without checkOnOpen, only reads the status", async () => {
    vi.mocked(api.ingestStatus).mockResolvedValue(null);

    render(<Probe projectId="p1" />);

    await waitFor(() => expect(api.ingestStatus).toHaveBeenCalledTimes(1));
    expect(api.triggerIngest).not.toHaveBeenCalled();
  });
});
