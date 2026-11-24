import { MantineProvider } from "@mantine/core";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";
import SplitReview from "./SplitReview";
import { api, SplitQueueItem } from "../api/client";
import { theme } from "../theme";

vi.mock("../api/client");
vi.mock("../hooks/useActivityHeartbeat", () => ({ useActivityHeartbeat: () => undefined }));

const ITEMS: SplitQueueItem[] = [
  { scan_id: "s1", filename: "page_0001.jpg", split_x: 1000, score: 0.9, width: 2000 },
  { scan_id: "s2", filename: "page_0002.jpg", split_x: 950, score: 0.3, width: 2000 },
];

function renderSplitReview() {
  return render(
    <MantineProvider theme={theme}>
      <MemoryRouter initialEntries={["/projects/p1/notebooks/nb1/split"]}>
        <Routes>
          <Route path="/projects/:projectId/notebooks/:notebookId/split" element={<SplitReview />} />
        </Routes>
      </MemoryRouter>
    </MantineProvider>
  );
}

describe("SplitReview", () => {
  it("renders each scan's filename and score", async () => {
    vi.mocked(api.splitQueue).mockResolvedValue(ITEMS);

    renderSplitReview();

    await waitFor(() => expect(screen.getByText(/page_0001.jpg/)).toBeInTheDocument());
    expect(screen.getByText(/page_0002.jpg/)).toBeInTheDocument();
    expect(screen.getByText(/0.90/)).toBeInTheDocument();
  });

  it("approves the selected row on pressing A", async () => {
    vi.mocked(api.splitQueue).mockResolvedValue(ITEMS);
    vi.mocked(api.approveSplit).mockResolvedValue(undefined);

    renderSplitReview();
    await waitFor(() => expect(screen.getByText(/page_0001.jpg/)).toBeInTheDocument());

    window.dispatchEvent(new KeyboardEvent("keydown", { key: "a" }));

    await waitFor(() => expect(api.approveSplit).toHaveBeenCalledWith("p1", "s1"));
  });

  it("positions the split-line overlay using each scan's own width, not a fixed assumption", async () => {
    // Regression: the overlay used to divide by a hardcoded 2000px,
    // which only happened to be right by coincidence for some scans --
    // real scans range from ~2300 to ~3700px wide.
    const wideItem: SplitQueueItem = { scan_id: "s3", filename: "wide.jpg", split_x: 1840, score: 0.7, width: 3680 };
    vi.mocked(api.splitQueue).mockResolvedValue([wideItem]);

    const { container } = renderSplitReview();
    await waitFor(() => expect(screen.getByText(/wide.jpg/)).toBeInTheDocument());

    const overlay = container.querySelector('[style*="left"]') as HTMLElement;
    expect(overlay.style.left).toBe("50%"); // 1840/3680, not 1840/2000 (92%)
  });

  it("opens a larger view with the hotkey hint on double-click", async () => {
    vi.mocked(api.splitQueue).mockResolvedValue(ITEMS);
    const user = userEvent.setup();

    renderSplitReview();
    await waitFor(() => expect(screen.getByText(/page_0001.jpg/)).toBeInTheDocument());

    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    await user.dblClick(screen.getByAltText("page_0001.jpg"));

    const dialog = await screen.findByRole("dialog");
    expect(within(dialog).getByText(/approve selected/i)).toBeInTheDocument();
    expect(within(dialog).getAllByAltText("page_0001.jpg").length).toBeGreaterThan(0);
  });

  it("lets the admin mark a scan as not actually a spread from the expanded view", async () => {
    vi.mocked(api.splitQueue).mockResolvedValue(ITEMS);
    vi.mocked(api.fixLayout).mockResolvedValue({ ok: true, is_spread: false });
    const user = userEvent.setup();

    renderSplitReview();
    await waitFor(() => expect(screen.getByText(/page_0001.jpg/)).toBeInTheDocument());
    await user.dblClick(screen.getByAltText("page_0001.jpg"));

    const dialog = await screen.findByRole("dialog");
    await user.click(within(dialog).getByRole("button", { name: /isn't actually a spread/i }));

    expect(api.fixLayout).toHaveBeenCalledWith("p1", "s1", false);
    await waitFor(() => expect(api.splitQueue).toHaveBeenCalledTimes(2)); // reloaded after the change
  });
});
