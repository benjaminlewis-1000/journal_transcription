import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import SubmitBatchButton from "./SubmitBatchButton";
import { api } from "../api/client";
import { renderWithProviders } from "../test/renderWithProviders";

vi.mock("../api/client");
vi.mock("@mantine/notifications", () => ({ notifications: { show: vi.fn() } }));

describe("SubmitBatchButton", () => {
  it("renders nothing while transcription is disabled", async () => {
    vi.mocked(api.readyCount).mockResolvedValue({ ready: 25, min_pages: 20, transcription_enabled: false });

    renderWithProviders(<SubmitBatchButton projectId="p1" />);

    await waitFor(() => expect(api.readyCount).toHaveBeenCalled());
    expect(screen.queryByRole("button")).not.toBeInTheDocument();
  });

  it("renders nothing when there are no ready pages", async () => {
    vi.mocked(api.readyCount).mockResolvedValue({ ready: 0, min_pages: 20, transcription_enabled: true });

    renderWithProviders(<SubmitBatchButton projectId="p1" />);

    await waitFor(() => expect(api.readyCount).toHaveBeenCalled());
    expect(screen.queryByRole("button")).not.toBeInTheDocument();
  });

  it("submits directly when above the threshold", async () => {
    vi.mocked(api.readyCount).mockResolvedValue({ ready: 25, min_pages: 20, transcription_enabled: true });
    vi.mocked(api.submitBatch).mockResolvedValue({ batches: ["b1"], pages: 25 });

    const user = userEvent.setup();
    renderWithProviders(<SubmitBatchButton projectId="p1" />);

    await screen.findByText(/25 pages ready/);
    await user.click(screen.getByRole("button", { name: /submit batch/i }));

    await waitFor(() => expect(api.submitBatch).toHaveBeenCalledWith("p1", { force: false }));
    expect(screen.queryByText(/may not be an efficient batch/)).not.toBeInTheDocument();
  });

  it("shows a warning and a force option when the batch is held", async () => {
    vi.mocked(api.readyCount).mockResolvedValue({ ready: 3, min_pages: 20, transcription_enabled: true });
    vi.mocked(api.submitBatch).mockResolvedValue({ batches: [], pages: 3, held: true, min_pages: 20 });

    const user = userEvent.setup();
    renderWithProviders(<SubmitBatchButton projectId="p1" />);

    await screen.findByText(/3 pages ready/);
    await user.click(screen.getByRole("button", { name: /submit batch/i }));

    expect(await screen.findByText(/may not be an efficient batch/)).toBeInTheDocument();

    vi.mocked(api.submitBatch).mockResolvedValue({ batches: ["b1"], pages: 3 });
    await user.click(screen.getByRole("button", { name: /submit anyway/i }));

    await waitFor(() => expect(api.submitBatch).toHaveBeenCalledWith("p1", { force: true }));
  });
});
