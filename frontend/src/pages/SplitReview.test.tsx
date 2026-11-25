import { MantineProvider } from "@mantine/core";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";
import SplitReview from "./SplitReview";
import { api, SplitQueueItem } from "../api/client";
import { theme } from "../theme";

vi.mock("../api/client");
vi.mock("../hooks/useActivityHeartbeat", () => ({ useActivityHeartbeat: () => undefined }));

const ITEMS: SplitQueueItem[] = [
  { scan_id: "s1", filename: "page_0001.jpg", kind: "spread", split_x: 1000, split_x_bottom: null, score: 0.9, width: 2000, rotation: 0 },
  { scan_id: "s2", filename: "page_0002.jpg", kind: "spread", split_x: 950, split_x_bottom: null, score: 0.3, width: 2000, rotation: 0 },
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
    const wideItem: SplitQueueItem = {
      scan_id: "s3",
      filename: "wide.jpg",
      kind: "spread",
      split_x: 1840,
      split_x_bottom: null,
      score: 0.7,
      width: 3680,
      rotation: 0,
    };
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

  it("approves a 'single' kind item via approveSingle, not approveSplit", async () => {
    const singleItem: SplitQueueItem = {
      scan_id: "s4",
      filename: "single.jpg",
      kind: "single",
      split_x: null,
      split_x_bottom: null,
      score: null,
      width: null,
      rotation: 0,
    };
    vi.mocked(api.splitQueue).mockResolvedValue([singleItem]);
    vi.mocked(api.approveSingle).mockResolvedValue({ ok: true });

    renderSplitReview();
    await waitFor(() => expect(screen.getByText(/single.jpg/)).toBeInTheDocument());

    window.dispatchEvent(new KeyboardEvent("keydown", { key: "a" }));

    await waitFor(() => expect(api.approveSingle).toHaveBeenCalledWith("p1", "s4"));
    expect(api.approveSplit).not.toHaveBeenCalled();
  });

  it("lets the admin mark a 'single' item as actually a spread from the expanded view", async () => {
    const singleItem: SplitQueueItem = {
      scan_id: "s4",
      filename: "single.jpg",
      kind: "single",
      split_x: null,
      split_x_bottom: null,
      score: null,
      width: null,
      rotation: 0,
    };
    vi.mocked(api.splitQueue).mockResolvedValue([singleItem]);
    vi.mocked(api.fixLayout).mockResolvedValue({ ok: true, is_spread: true });
    const user = userEvent.setup();

    renderSplitReview();
    await waitFor(() => expect(screen.getByText(/single.jpg/)).toBeInTheDocument());
    await user.dblClick(screen.getByAltText("single.jpg"));

    const dialog = await screen.findByRole("dialog");
    await user.click(within(dialog).getByRole("button", { name: /actually this is a spread/i }));

    expect(api.fixLayout).toHaveBeenCalledWith("p1", "s4", true);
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

  it("clicking the spine editor snaps a straight line to the click position", async () => {
    vi.mocked(api.splitQueue).mockResolvedValue(ITEMS);
    vi.mocked(api.fixSplit).mockResolvedValue(undefined);
    vi.spyOn(Element.prototype, "getBoundingClientRect").mockReturnValue({
      left: 0, top: 0, width: 2000, height: 1000, right: 2000, bottom: 1000, x: 0, y: 0, toJSON: () => {},
    } as DOMRect);
    const user = userEvent.setup();

    renderSplitReview();
    await waitFor(() => expect(screen.getByText(/page_0001.jpg/)).toBeInTheDocument());
    await user.dblClick(screen.getByAltText("page_0001.jpg"));
    const dialog = await screen.findByRole("dialog");

    const container = within(dialog).getByAltText("page_0001.jpg").parentElement as HTMLElement;
    fireEvent.click(container, { clientX: 400 });

    await waitFor(() => expect(api.fixSplit).toHaveBeenCalledWith("p1", "s1", 400, null));
  });

  it("dragging the top handle tilts the spine, leaving the bottom endpoint alone", async () => {
    vi.mocked(api.splitQueue).mockResolvedValue(ITEMS);
    vi.mocked(api.fixSplit).mockResolvedValue(undefined);
    vi.spyOn(Element.prototype, "getBoundingClientRect").mockReturnValue({
      left: 0, top: 0, width: 2000, height: 1000, right: 2000, bottom: 1000, x: 0, y: 0, toJSON: () => {},
    } as DOMRect);
    const user = userEvent.setup();

    renderSplitReview();
    await waitFor(() => expect(screen.getByText(/page_0001.jpg/)).toBeInTheDocument());
    await user.dblClick(screen.getByAltText("page_0001.jpg"));
    const dialog = await screen.findByRole("dialog");

    const container = within(dialog).getByAltText("page_0001.jpg").parentElement as HTMLElement;
    const topHandle = container.children[container.children.length - 2] as HTMLElement; // svg, then [top, bottom] handles

    // jsdom's PointerEvent constructor drops MouseEventInit fields like
    // clientX (confirmed independently) -- dispatching a plain MouseEvent
    // under the pointerdown/move/up type names still reaches these
    // listeners (they only read e.clientX) and actually carries the value.
    topHandle.setPointerCapture = vi.fn();
    fireEvent(topHandle, new MouseEvent("pointerdown", { clientX: 1000, bubbles: true }));
    fireEvent(window, new MouseEvent("pointermove", { clientX: 600, bubbles: true }));
    fireEvent(window, new MouseEvent("pointerup", { clientX: 600, bubbles: true }));

    await waitFor(() => expect(api.fixSplit).toHaveBeenCalledWith("p1", "s1", 600, 1000));
  });

  it("rotate buttons call fixRotation with the next 90-degree step", async () => {
    vi.mocked(api.splitQueue).mockResolvedValue(ITEMS);
    vi.mocked(api.fixRotation).mockResolvedValue({ ok: true, split_x: 1000, score: 0.9, is_spread: true });
    const user = userEvent.setup();

    renderSplitReview();
    await waitFor(() => expect(screen.getByText(/page_0001.jpg/)).toBeInTheDocument());
    await user.dblClick(screen.getByAltText("page_0001.jpg"));
    const dialog = await screen.findByRole("dialog");

    await user.click(within(dialog).getByRole("button", { name: /⟳ rotate/i }));

    expect(api.fixRotation).toHaveBeenCalledWith("p1", "s1", 90);
  });
});
