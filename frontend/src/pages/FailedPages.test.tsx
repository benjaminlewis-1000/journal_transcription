import { MantineProvider } from "@mantine/core";
import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { notifications } from "@mantine/notifications";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";
import FailedPages from "./FailedPages";
import { api, FailedPageItem } from "../api/client";
import { theme } from "../theme";

vi.mock("../api/client");
vi.mock("@mantine/notifications", () => ({ notifications: { show: vi.fn() } }));

function renderFailedPages() {
  return render(
    <MantineProvider theme={theme}>
      <MemoryRouter initialEntries={["/projects/p1/failed"]}>
        <Routes>
          <Route path="/projects/:projectId/failed" element={<FailedPages />} />
        </Routes>
      </MemoryRouter>
    </MantineProvider>
  );
}

const ITEMS: FailedPageItem[] = [
  { page_id: "pg1", kind: "transcription", notebook_id: "nb1", notebook_label: "Journal 1", seq: 3, attempts: 3, last_error: "model response wasn't valid JSON" },
  { page_id: "pg2", kind: "transcription", notebook_id: "nb1", notebook_label: "Journal 1", seq: 9, attempts: 3, last_error: null },
];

describe("FailedPages", () => {
  it("lists each failed page's notebook, position, and last error", async () => {
    vi.mocked(api.failedPages).mockResolvedValue(ITEMS);

    renderFailedPages();

    await waitFor(() => expect(screen.getByText(/Journal 1 · page 4/)).toBeInTheDocument());
    expect(screen.getByText(/Journal 1 · page 10/)).toBeInTheDocument();
    expect(screen.getByText(/model response wasn't valid JSON/)).toBeInTheDocument();
    expect(screen.getByText(/no error detail recorded/i)).toBeInTheDocument();
  });

  it("shows an empty state once loaded with nothing failed", async () => {
    vi.mocked(api.failedPages).mockResolvedValue([]);

    renderFailedPages();

    await waitFor(() => expect(screen.getByText(/nothing failed/i)).toBeInTheDocument());
  });

  it("shows a missing-image note instead of a broken thumbnail when the file 404s", async () => {
    vi.mocked(api.failedPages).mockResolvedValue(ITEMS);

    renderFailedPages();
    await waitFor(() => expect(screen.getByText(/Journal 1 · page 4/)).toBeInTheDocument());

    const img = screen.getByAltText("Journal 1 page 4");
    act(() => {
      img.dispatchEvent(new Event("error"));
    });

    expect(await screen.findByText(/image file missing/i)).toBeInTheDocument();
    // The other page's thumbnail is unaffected.
    expect(screen.getByAltText("Journal 1 page 10")).toBeInTheDocument();
  });

  it("retries a failed page and reloads the list", async () => {
    vi.mocked(api.failedPages).mockResolvedValueOnce(ITEMS).mockResolvedValueOnce([ITEMS[1]]);
    vi.mocked(api.retryTranscription).mockResolvedValue({ ok: true });
    const user = userEvent.setup();

    renderFailedPages();
    await waitFor(() => expect(screen.getByText(/Journal 1 · page 4/)).toBeInTheDocument());

    const retryButtons = screen.getAllByRole("button", { name: /retry/i });
    await user.click(retryButtons[0]);

    expect(api.retryTranscription).toHaveBeenCalledWith("p1", "pg1");
    await waitFor(() => expect(api.failedPages).toHaveBeenCalledTimes(2));
    expect(notifications.show).toHaveBeenCalledWith(expect.objectContaining({ message: "Journal 1, page 4 queued for another attempt" }));
  });

  it("says which step gave up, and retries a Vision OCR failure as one", async () => {
    const vision: FailedPageItem = { ...ITEMS[0], kind: "vision", last_error: "Vision API error: bad image" };
    vi.mocked(api.failedPages).mockResolvedValue([vision, ITEMS[0]]);
    vi.mocked(api.retryVisionOcr).mockResolvedValue({ ok: true });
    vi.mocked(api.retryTranscription).mockClear();
    const user = userEvent.setup();

    renderFailedPages();
    await waitFor(() => expect(screen.getByText(/Vision OCR · 3 attempts/)).toBeInTheDocument());
    expect(screen.getByText(/Transcription · 3 attempts/)).toBeInTheDocument();

    await user.click(screen.getAllByRole("button", { name: /retry/i })[0]);

    expect(api.retryVisionOcr).toHaveBeenCalledWith("p1", "pg1");
    expect(api.retryTranscription).not.toHaveBeenCalled();
  });
});
