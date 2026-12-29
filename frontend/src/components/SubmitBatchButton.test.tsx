import { fireEvent, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import SubmitBatchButton from "./SubmitBatchButton";
import { api } from "../api/client";
import { renderWithProviders } from "../test/renderWithProviders";

vi.mock("../api/client");
vi.mock("@mantine/notifications", () => ({ notifications: { show: vi.fn() } }));

/** The window going out of view (another tab, the phone's screen off) or
 * coming back. `showAgain` undoes it for the next test. */
function setVisibility(state: "visible" | "hidden") {
  Object.defineProperty(document, "visibilityState", { configurable: true, get: () => state });
  fireEvent(document, new Event("visibilitychange"));
}
const showAgain = () => Reflect.deleteProperty(document, "visibilityState");

describe("SubmitBatchButton", () => {
  it("shows the counts and a disabled button while transcription is disabled, instead of vanishing entirely", async () => {
    // Confirmed as a real gap: this used to render nothing at all while
    // disabled, which hid exactly the information an admin needs to see
    // *before* flipping transcription on (how many pages are actually
    // sitting there ready to go).
    vi.mocked(api.readyCount).mockResolvedValue({ ready: 25, deferred: 0, reviewed_ready: 25, min_pages: 20, transcription_enabled: false });

    renderWithProviders(<SubmitBatchButton projectId="p1" />);

    expect(await screen.findByText(/25 pages reviewed/)).toBeInTheDocument();
    expect(await screen.findByText(/won't submit until it's on/i)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /submit batch/i })).toBeDisabled();
  });

  it("renders nothing when there are no ready pages", async () => {
    vi.mocked(api.readyCount).mockResolvedValue({ ready: 0, deferred: 0, reviewed_ready: 0, min_pages: 20, transcription_enabled: true });

    renderWithProviders(<SubmitBatchButton projectId="p1" />);

    await waitFor(() => expect(api.readyCount).toHaveBeenCalled());
    expect(screen.queryByRole("button")).not.toBeInTheDocument();
  });

  it("shows an explanatory note instead of a submit button when pages are ready but unreviewed", async () => {
    vi.mocked(api.readyCount).mockResolvedValue({ ready: 25, deferred: 0, reviewed_ready: 0, min_pages: 20, transcription_enabled: true });

    renderWithProviders(<SubmitBatchButton projectId="p1" />);

    expect(await screen.findByText(/none reviewed yet/i)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /submit batch/i })).not.toBeInTheDocument();
  });

  it("submits directly when above the threshold", async () => {
    vi.mocked(api.readyCount).mockResolvedValue({ ready: 25, deferred: 0, reviewed_ready: 25, min_pages: 20, transcription_enabled: true });
    vi.mocked(api.submitBatch).mockResolvedValue({ batches: ["b1"], pages: 25 });

    const user = userEvent.setup();
    renderWithProviders(<SubmitBatchButton projectId="p1" />);

    await screen.findByText(/25 pages reviewed/);
    await user.click(screen.getByRole("button", { name: /submit batch/i }));

    await waitFor(() => expect(api.submitBatch).toHaveBeenCalledWith("p1", { force: false }));
    expect(screen.queryByText(/may not be an efficient batch/)).not.toBeInTheDocument();
  });

  it("shows the claude -p response shape distinctly from a batch submit", async () => {
    vi.mocked(api.readyCount).mockResolvedValue({ ready: 3, deferred: 0, reviewed_ready: 3, min_pages: 20, transcription_enabled: true });
    vi.mocked(api.submitBatch).mockResolvedValue({ done: 2, skipped: 1, pages: 3, usage_limit_hit: true });
    const { notifications } = await import("@mantine/notifications");

    const user = userEvent.setup();
    renderWithProviders(<SubmitBatchButton projectId="p1" />);

    await screen.findByText(/3 pages reviewed/);
    await user.click(screen.getByRole("button", { name: /submit batch/i }));

    await waitFor(() =>
      expect(notifications.show).toHaveBeenCalledWith(
        expect.objectContaining({ message: expect.stringContaining("Transcribed 2/3 pages via claude -p, 1 skipped (stopped early: hit Pro usage limit)") })
      )
    );
  });

  it("says the claude -p pages are being sent, as the button now answers before they go", async () => {
    vi.mocked(api.readyCount).mockResolvedValue({ ready: 3, deferred: 0, reviewed_ready: 3, min_pages: 20, transcription_enabled: true });
    vi.mocked(api.submitBatch).mockResolvedValue({ sending: 3, engine: "cli" });
    const { notifications } = await import("@mantine/notifications");

    const user = userEvent.setup();
    renderWithProviders(<SubmitBatchButton projectId="p1" />);

    await screen.findByText(/3 pages reviewed/);
    await user.click(screen.getByRole("button", { name: /submit batch/i }));

    await waitFor(() =>
      expect(notifications.show).toHaveBeenCalledWith(
        expect.objectContaining({ message: "Sending 3 pages via claude -p, one at a time. The count here goes down as each one finishes." })
      )
    );
  });

  it("polls the ready count periodically instead of only fetching once on mount", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    vi.mocked(api.readyCount).mockResolvedValue({ ready: 25, deferred: 0, reviewed_ready: 25, min_pages: 20, transcription_enabled: true });

    renderWithProviders(<SubmitBatchButton projectId="p1" />);
    await vi.waitFor(() => expect(api.readyCount).toHaveBeenCalledTimes(1));

    await vi.advanceTimersByTimeAsync(15_000);
    expect(api.readyCount).toHaveBeenCalledTimes(2);

    await vi.advanceTimersByTimeAsync(15_000);
    expect(api.readyCount).toHaveBeenCalledTimes(3);

    vi.useRealTimers();
  });

  it("doesn't poll while the window is out of view, and catches up once on coming back", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    vi.mocked(api.readyCount).mockResolvedValue({ ready: 25, deferred: 0, reviewed_ready: 25, min_pages: 20, transcription_enabled: true });
    try {
      const { unmount } = renderWithProviders(<SubmitBatchButton projectId="p1" />);
      await vi.waitFor(() => expect(api.readyCount).toHaveBeenCalledTimes(1));

      setVisibility("hidden");
      await vi.advanceTimersByTimeAsync(60_000);
      expect(api.readyCount).toHaveBeenCalledTimes(1);

      setVisibility("visible");
      expect(api.readyCount).toHaveBeenCalledTimes(2);
      await vi.advanceTimersByTimeAsync(15_000);
      expect(api.readyCount).toHaveBeenCalledTimes(3);

      // Gone from the screen: neither the timer nor coming back fetches.
      unmount();
      setVisibility("hidden");
      setVisibility("visible");
      await vi.advanceTimersByTimeAsync(30_000);
      expect(api.readyCount).toHaveBeenCalledTimes(3);
    } finally {
      showAgain();
      vi.useRealTimers();
    }
  });

  it("notes deferred pages alongside the normal ready count instead of silently dropping them", async () => {
    vi.mocked(api.readyCount).mockResolvedValue({ ready: 25, deferred: 2, reviewed_ready: 25, min_pages: 20, transcription_enabled: true });

    renderWithProviders(<SubmitBatchButton projectId="p1" />);

    expect(await screen.findByText(/25 pages reviewed/)).toBeInTheDocument();
    expect(await screen.findByText(/2 deferred pages excluded/)).toBeInTheDocument();
  });

  it("shows only the deferred note when every ready page is deferred", async () => {
    vi.mocked(api.readyCount).mockResolvedValue({ ready: 0, deferred: 1, reviewed_ready: 0, min_pages: 20, transcription_enabled: true });

    renderWithProviders(<SubmitBatchButton projectId="p1" />);

    expect(await screen.findByText(/1 deferred page excluded/)).toBeInTheDocument();
    expect(screen.queryByRole("button")).not.toBeInTheDocument();
  });

  it("shows a warning and a force option when the batch is held", async () => {
    vi.mocked(api.readyCount).mockResolvedValue({ ready: 3, deferred: 0, reviewed_ready: 3, min_pages: 20, transcription_enabled: true });
    vi.mocked(api.submitBatch).mockResolvedValue({ batches: [], pages: 3, held: true, min_pages: 20 });

    const user = userEvent.setup();
    renderWithProviders(<SubmitBatchButton projectId="p1" />);

    await screen.findByText(/3 pages reviewed/);
    await user.click(screen.getByRole("button", { name: /submit batch/i }));

    expect(await screen.findByText(/may not be an efficient batch/)).toBeInTheDocument();

    vi.mocked(api.submitBatch).mockResolvedValue({ batches: ["b1"], pages: 3 });
    await user.click(screen.getByRole("button", { name: /submit anyway/i }));

    await waitFor(() => expect(api.submitBatch).toHaveBeenCalledWith("p1", { force: true }));
  });
});
