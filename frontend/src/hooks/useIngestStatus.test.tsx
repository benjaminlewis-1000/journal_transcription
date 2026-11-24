import { render, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { useIngestStatus } from "./useIngestStatus";
import { api } from "../api/client";

vi.mock("../api/client");

function Probe({ projectId }: { projectId: string }) {
  const { status, trigger } = useIngestStatus(projectId);
  return (
    <div>
      <div data-testid="status">{status ? `${status.status}:${status.phase}` : "none"}</div>
      <button onClick={trigger}>trigger</button>
    </div>
  );
}

describe("useIngestStatus", () => {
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
});
