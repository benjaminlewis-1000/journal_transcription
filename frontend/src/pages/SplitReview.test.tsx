import { MantineProvider } from "@mantine/core";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";
import SplitReview from "./SplitReview";
import { api, SplitQueueItem } from "../api/client";
import { notifications } from "@mantine/notifications";
import { theme } from "../theme";

vi.mock("../api/client");
vi.mock("../hooks/useActivityHeartbeat", () => ({ useActivityHeartbeat: () => undefined }));
vi.mock("@mantine/notifications", () => ({ notifications: { show: vi.fn() } }));

const ITEMS: SplitQueueItem[] = [
  { scan_id: "s1", notebook_id: "nb1", notebook_label: "nb", filename: "page_0001.jpg", kind: "spread", split_x: 1000, split_x_bottom: null, score: 0.9, width: 2000, rotation: 0, page_id: null, deferred: false },
  { scan_id: "s2", notebook_id: "nb1", notebook_label: "nb", filename: "page_0002.jpg", kind: "spread", split_x: 950, split_x_bottom: null, score: 0.3, width: 2000, rotation: 0, page_id: null, deferred: false },
];

function renderSplitReview() {
  return render(
    <MantineProvider theme={theme}>
      <MemoryRouter initialEntries={["/projects/p1/split"]}>
        <Routes>
          <Route path="/projects/:projectId/split" element={<SplitReview />} />
        </Routes>
      </MemoryRouter>
    </MantineProvider>
  );
}

describe("SplitReview", () => {
  it("marks a scan whose original is missing instead of showing a broken picture", async () => {
    vi.mocked(api.splitQueue).mockResolvedValue([{ ...ITEMS[0], original_problem: "missing" }, ITEMS[1]]);

    renderSplitReview();

    expect((await screen.findAllByText("Original file missing")).length).toBeGreaterThan(0);
  });

  it("says so when a scan's picture fails to load", async () => {
    vi.mocked(api.splitQueue).mockResolvedValue(ITEMS);

    renderSplitReview();
    const [img] = await screen.findAllByAltText("page_0002.jpg");
    expect(screen.queryByText("Couldn't load the picture")).not.toBeInTheDocument();
    fireEvent.error(img);

    expect(await screen.findByText("Couldn't load the picture")).toBeInTheDocument();
  });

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

    await waitFor(() => expect(api.approveSplit).toHaveBeenCalledWith("p1", "s1", false, false));
  });

  it("doesn't re-attach its key listener when the selection or list changes", async () => {
    // Re-attaching it in an effect on every change left a gap (redraw
    // done, effect not yet run) where a key press reached the previous
    // closure and its stale list -- the "approve on A" test above failed
    // intermittently under load because of it, and in the app a fast
    // second press after an approve acted on the old list.
    const added = vi.spyOn(window, "addEventListener");
    // Only this screen's own shortcut listener (Mantine's popovers add
    // and remove Escape handlers of their own as things re-render).
    const ours = (fn: unknown) => /approveSelectedRow|onKeyRef/.test(String(fn));
    const keydownAdds = () => added.mock.calls.filter(([type, fn]) => type === "keydown" && ours(fn)).length;
    vi.mocked(api.splitQueue).mockResolvedValue(ITEMS);
    vi.mocked(api.approveSplit).mockResolvedValue(undefined);

    renderSplitReview();
    await waitFor(() => expect(screen.getByText(/page_0001.jpg/)).toBeInTheDocument());
    const before = keydownAdds();
    for (let i = 0; i < 3; i++) {
      window.dispatchEvent(new KeyboardEvent("keydown", { key: i % 2 ? "ArrowUp" : "ArrowDown" }));
      await new Promise((r) => setTimeout(r, 0));
    }
    window.dispatchEvent(new KeyboardEvent("keydown", { key: "a" }));
    await waitFor(() => expect(api.approveSplit).toHaveBeenCalled());

    expect(before).toBe(1);
    expect(keydownAdds() - before).toBe(0);
    added.mockRestore();
  });

  it("removes the approved item from the grid immediately, without waiting for the API call to resolve", async () => {
    // Confirmed real lag otherwise: the human had to sit watching the
    // approve round trip finish before the next page would even show.
    vi.mocked(api.splitQueue).mockResolvedValue(ITEMS);
    let resolveApprove!: () => void;
    vi.mocked(api.approveSplit).mockReturnValue(new Promise((resolve) => (resolveApprove = () => resolve(undefined))));

    renderSplitReview();
    await waitFor(() => expect(screen.getByText(/page_0001.jpg/)).toBeInTheDocument());

    window.dispatchEvent(new KeyboardEvent("keydown", { key: "a" }));

    // Gone from the grid right away, well before the pending API call
    // resolves -- not waiting on it at all. (Its filename still appears
    // in the "recently approved" undo strip, so check the grid tile's
    // own alt text specifically, not any text match.)
    await waitFor(() => expect(screen.queryByAltText("page_0001.jpg")).not.toBeInTheDocument());
    expect(screen.getByAltText("page_0002.jpg")).toBeInTheDocument();

    resolveApprove();
  });

  it("ignores a second approve for the same scan fired before the first one's optimistic removal has rendered", async () => {
    // Confirmed live (2026-12-15) as the real cause of a batch of
    // duplicated pages: a fast double-press of "a" (or a double-
    // click/double-tap) landed twice on the same still-rendered item
    // before React re-rendered `items` without it, so each press called
    // approveSplit independently for the same scan. Dispatching both
    // keydowns before the Promise from the first approve call resolves
    // (and before any `act`/await lets React flush a re-render)
    // reproduces that race directly.
    vi.mocked(api.splitQueue).mockResolvedValue(ITEMS);
    let resolveApprove!: () => void;
    vi.mocked(api.approveSplit).mockReturnValue(new Promise((resolve) => (resolveApprove = () => resolve(undefined))));

    renderSplitReview();
    await waitFor(() => expect(screen.getByText(/page_0001.jpg/)).toBeInTheDocument());

    window.dispatchEvent(new KeyboardEvent("keydown", { key: "a" }));
    window.dispatchEvent(new KeyboardEvent("keydown", { key: "a" }));

    expect(api.approveSplit).toHaveBeenCalledTimes(1);

    resolveApprove();
  });

  it("positions the split-line overlay using each scan's own width, not a fixed assumption", async () => {
    // Regression: the overlay used to divide by a hardcoded 2000px,
    // which only happened to be right by coincidence for some scans --
    // real scans range from ~2300 to ~3700px wide.
    const wideItem: SplitQueueItem = {
      scan_id: "s3",
      notebook_id: "nb1",
      notebook_label: "nb",
      filename: "wide.jpg",
      kind: "spread",
      split_x: 1840,
      split_x_bottom: null,
      score: 0.7,
      width: 3680,
      rotation: 0,
      page_id: null,
      deferred: false,
    };
    vi.mocked(api.splitQueue).mockResolvedValue([wideItem]);

    const { container } = renderSplitReview();
    await waitFor(() => expect(screen.getByText(/wide.jpg/)).toBeInTheDocument());

    // Scoped to the colored split-line div specifically -- the virtualized
    // grid's own row wrapper also sets an inline `left` (to 0), so a bare
    // `[style*="left"]` query can match that instead.
    const overlay = container.querySelector('[style*="background: var"]') as HTMLElement;
    expect(overlay.style.left).toBe("50%"); // 1840/3680, not 1840/2000 (92%)
  });

  it("only mounts tiles near the viewport, not the whole queue", async () => {
    // Regression: every tile in the queue used to mount an <img> at once
    // (no windowing), which meant hundreds of concurrent thumbnail
    // requests/decodes for a large queue. With virtualization, a page
    // far down a 300-item queue shouldn't be in the DOM at all yet.
    const manyItems: SplitQueueItem[] = Array.from({ length: 300 }, (_, i) => ({
      scan_id: `s${i}`,
      notebook_id: "nb1",
      notebook_label: "nb",
      filename: `page_${String(i).padStart(4, "0")}.jpg`,
      kind: "spread",
      split_x: 1000,
      split_x_bottom: null,
      score: 0.9,
      width: 2000,
      rotation: 0,
      page_id: null,
      deferred: false,
    }));
    vi.mocked(api.splitQueue).mockResolvedValue(manyItems);

    renderSplitReview();
    await waitFor(() => expect(screen.getByText(/page_0000.jpg/)).toBeInTheDocument());

    expect(screen.queryByText(/page_0299.jpg/)).not.toBeInTheDocument();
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
      notebook_id: "nb1",
      notebook_label: "nb",
      filename: "single.jpg",
      kind: "single",
      split_x: null,
      split_x_bottom: null,
      score: null,
      width: null,
      rotation: 0,
      page_id: null,
      deferred: false,
    };
    vi.mocked(api.splitQueue).mockResolvedValue([singleItem]);
    vi.mocked(api.approveSingle).mockResolvedValue({ ok: true });

    renderSplitReview();
    await waitFor(() => expect(screen.getByText(/single.jpg/)).toBeInTheDocument());

    window.dispatchEvent(new KeyboardEvent("keydown", { key: "a" }));

    await waitFor(() => expect(api.approveSingle).toHaveBeenCalledWith("p1", "s4"));
    expect(api.approveSplit).not.toHaveBeenCalled();
  });

  it("lets the admin defer a 'single' page (a cover/doodle) from the expanded view", async () => {
    const singleItem: SplitQueueItem = {
      scan_id: "s4",
      notebook_id: "nb1",
      notebook_label: "nb",
      filename: "cover.jpg",
      kind: "single",
      split_x: null,
      split_x_bottom: null,
      score: null,
      width: null,
      rotation: 0,
      page_id: "pg4",
      deferred: false,
    };
    vi.mocked(api.splitQueue).mockResolvedValue([singleItem]);
    vi.mocked(api.deferPage).mockResolvedValue({ ok: true, deferred: true, include_image: true });
    const user = userEvent.setup();

    renderSplitReview();
    await waitFor(() => expect(screen.getByText(/cover.jpg/)).toBeInTheDocument());
    await user.dblClick(screen.getByAltText("cover.jpg"));

    const dialog = await screen.findByRole("dialog");
    await user.click(within(dialog).getByRole("button", { name: /defer from transcription/i }));

    expect(api.deferPage).toHaveBeenCalledWith("p1", "pg4", true);
    // Optimistic -- removed from the list immediately, no reload needed
    // on success (see deferSingle).
    await waitFor(() => expect(screen.queryByText(/cover.jpg/)).not.toBeInTheDocument());
    expect(api.splitQueue).toHaveBeenCalledTimes(1);
  });

  it("includes defer-left/defer-right flags when approving a spread with either toggled on", async () => {
    vi.mocked(api.splitQueue).mockResolvedValue(ITEMS);
    vi.mocked(api.approveSplit).mockResolvedValue(undefined);
    const user = userEvent.setup();

    renderSplitReview();
    await waitFor(() => expect(screen.getByText(/page_0001.jpg/)).toBeInTheDocument());
    await user.dblClick(screen.getByAltText("page_0001.jpg"));

    const dialog = await screen.findByRole("dialog");
    await user.click(within(dialog).getByRole("button", { name: "Left" }));
    await user.click(within(dialog).getByRole("button", { name: /approve/i }));

    expect(api.approveSplit).toHaveBeenCalledWith("p1", "s1", true, false);
  });

  it("lets the admin mark a 'single' item as actually a spread from the expanded view", async () => {
    const singleItem: SplitQueueItem = {
      scan_id: "s4",
      notebook_id: "nb1",
      notebook_label: "nb",
      filename: "single.jpg",
      kind: "single",
      split_x: null,
      split_x_bottom: null,
      score: null,
      width: null,
      rotation: 0,
      page_id: null,
      deferred: false,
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

  it("approving a normal split shows a notification and adds an undo entry", async () => {
    vi.mocked(api.splitQueue).mockResolvedValue(ITEMS);
    vi.mocked(api.approveSplit).mockResolvedValue(undefined);

    renderSplitReview();
    await waitFor(() => expect(screen.getByText(/page_0001.jpg/)).toBeInTheDocument());

    window.dispatchEvent(new KeyboardEvent("keydown", { key: "a" }));

    await waitFor(() => expect(api.approveSplit).toHaveBeenCalledWith("p1", "s1", false, false));
    expect(vi.mocked(notifications.show)).toHaveBeenCalled();
    expect(await screen.findByRole("button", { name: /undo page_0001\.jpg/i })).toBeInTheDocument();
  });

  it("clicking Undo on a recently-approved entry calls unapproveSplit and refreshes the queue", async () => {
    vi.mocked(api.splitQueue).mockResolvedValue(ITEMS);
    vi.mocked(api.approveSplit).mockResolvedValue(undefined);
    vi.mocked(api.unapproveSplit).mockResolvedValue({ ok: true });
    const user = userEvent.setup();

    renderSplitReview();
    await waitFor(() => expect(screen.getByText(/page_0001.jpg/)).toBeInTheDocument());
    window.dispatchEvent(new KeyboardEvent("keydown", { key: "a" }));
    const undoButton = await screen.findByRole("button", { name: /undo page_0001\.jpg/i });

    await user.click(undoButton);

    expect(api.unapproveSplit).toHaveBeenCalledWith("p1", "s1");
    await waitFor(() => expect(screen.queryByRole("button", { name: /undo page_0001\.jpg/i })).not.toBeInTheDocument());
    // Approving is now optimistic (no reload on success -- see doApprove),
    // so only the initial load and the post-undo reload hit the API.
    await waitFor(() => expect(api.splitQueue).toHaveBeenCalledTimes(2));
  });

  it("warns before approving a split line that's tilted more than 5% of the image width", async () => {
    const skewedItem: SplitQueueItem = {
      scan_id: "s5",
      notebook_id: "nb1",
      notebook_label: "nb",
      filename: "skewed.jpg",
      kind: "spread",
      split_x: 1000,
      split_x_bottom: 1200, // 200/2000 = 10% of width
      score: 0.6,
      width: 2000,
      rotation: 0,
      page_id: null,
      deferred: false,
    };
    vi.mocked(api.splitQueue).mockResolvedValue([skewedItem]);
    vi.mocked(api.approveSplit).mockResolvedValue(undefined);

    renderSplitReview();
    await waitFor(() => expect(screen.getByText(/skewed.jpg/)).toBeInTheDocument());

    act(() => window.dispatchEvent(new KeyboardEvent("keydown", { key: "a" })));

    expect(await screen.findByText(/very skewed/i)).toBeInTheDocument();
    expect(api.approveSplit).not.toHaveBeenCalled();
  });

  it("approves anyway once confirmed past the skew warning", async () => {
    const skewedItem: SplitQueueItem = {
      scan_id: "s5",
      notebook_id: "nb1",
      notebook_label: "nb",
      filename: "skewed.jpg",
      kind: "spread",
      split_x: 1000,
      split_x_bottom: 1200,
      score: 0.6,
      width: 2000,
      rotation: 0,
      page_id: null,
      deferred: false,
    };
    vi.mocked(api.splitQueue).mockResolvedValue([skewedItem]);
    vi.mocked(api.approveSplit).mockResolvedValue(undefined);
    const user = userEvent.setup();

    renderSplitReview();
    await waitFor(() => expect(screen.getByText(/skewed.jpg/)).toBeInTheDocument());
    act(() => window.dispatchEvent(new KeyboardEvent("keydown", { key: "a" })));
    await screen.findByText(/very skewed/i);

    await user.click(screen.getByRole("button", { name: /approve anyway/i }));

    expect(api.approveSplit).toHaveBeenCalledWith("p1", "s5", false, false);
  });

  it("does not warn for a mild diagonal correction under the threshold", async () => {
    const mildItem: SplitQueueItem = {
      scan_id: "s6",
      notebook_id: "nb1",
      notebook_label: "nb",
      filename: "mild.jpg",
      kind: "spread",
      split_x: 1000,
      split_x_bottom: 1050, // 50/2000 = 2.5%, under the 5% threshold
      score: 0.8,
      width: 2000,
      rotation: 0,
      page_id: null,
      deferred: false,
    };
    vi.mocked(api.splitQueue).mockResolvedValue([mildItem]);
    vi.mocked(api.approveSplit).mockResolvedValue(undefined);

    renderSplitReview();
    await waitFor(() => expect(screen.getByText(/mild.jpg/)).toBeInTheDocument());

    window.dispatchEvent(new KeyboardEvent("keydown", { key: "a" }));

    await waitFor(() => expect(api.approveSplit).toHaveBeenCalledWith("p1", "s6", false, false));
    expect(screen.queryByText(/very skewed/i)).not.toBeInTheDocument();
  });

  it("warms the browser cache for the next item's full-resolution image", async () => {
    // So advancing to it (after approving, deferring, or arrowing down)
    // doesn't also have to wait on that image's own fetch+decode.
    vi.mocked(api.splitQueue).mockResolvedValue(ITEMS);
    const imageSrcs: string[] = [];
    const originalImage = window.Image;
    class TrackedImage {
      set src(value: string) {
        imageSrcs.push(value);
      }
    }
    // @ts-expect-error -- stand-in for the DOM Image constructor in jsdom
    window.Image = TrackedImage;

    try {
      renderSplitReview();
      await waitFor(() => expect(screen.getByText(/page_0001.jpg/)).toBeInTheDocument());

      await waitFor(() => expect(imageSrcs).toContain("/api/projects/p1/scans/s2/thumbnail?r=0"));
    } finally {
      window.Image = originalImage;
    }
  });
});

// Audit 2026-12-15 #18: moving the split line, and what has to wait for it.
describe("SplitReview split-line saves", () => {
  // A fixSplit call the test resolves (or rejects) by hand, to control
  // what's in flight when.
  function heldFixSplit() {
    const calls: { args: unknown[]; resolve: () => void; reject: (err: Error) => void }[] = [];
    vi.mocked(api.fixSplit).mockReset();
    vi.mocked(api.fixSplit).mockImplementation(
      (...args: unknown[]) =>
        new Promise((resolve, reject) => {
          calls.push({ args, resolve: () => resolve(undefined), reject });
        })
    );
    return calls;
  }

  const press = (key: string) => window.dispatchEvent(new KeyboardEvent("keydown", { key }));

  async function openQueue() {
    vi.mocked(api.splitQueue).mockReset();
    vi.mocked(api.splitQueue).mockResolvedValue(ITEMS);
    vi.mocked(api.approveSplit).mockReset();
    vi.mocked(api.approveSplit).mockResolvedValue(undefined);
    renderSplitReview();
    await waitFor(() => expect(screen.getByText(/page_0001.jpg/)).toBeInTheDocument());
  }

  it("adds up quick presses, one save at a time, and ends on the newest line", async () => {
    const calls = heldFixSplit();
    await openQueue();

    press("ArrowRight");
    press("ArrowRight");
    press("ArrowRight");

    expect(calls.map((c) => c.args)).toEqual([["p1", "s1", 1005, null]]); // one in flight
    await act(async () => calls[0].resolve());
    await waitFor(() => expect(calls).toHaveLength(2));
    expect(calls[1].args).toEqual(["p1", "s1", 1015, null]); // straight to the newest, skipping 1010
    await act(async () => calls[1].resolve());
    expect(calls).toHaveLength(2);
  });

  it("waits for the line to be saved before approving, so the pages are cut where it's shown", async () => {
    const calls = heldFixSplit();
    await openQueue();

    press("ArrowRight");
    press("a");
    await act(async () => undefined);
    expect(api.approveSplit).not.toHaveBeenCalled();

    await act(async () => calls[0].resolve());
    await waitFor(() => expect(api.approveSplit).toHaveBeenCalledWith("p1", "s1", false, false));
  });

  it("never lets a reply for one scan change the scan that slid into its place", async () => {
    const calls = heldFixSplit();
    await openQueue();

    press("ArrowRight"); // s1
    press("a"); // s1 leaves; s2 takes its place
    await act(async () => calls[0].resolve());
    await waitFor(() => expect(api.approveSplit).toHaveBeenCalled());
    press("ArrowRight"); // now s2

    await waitFor(() => expect(calls).toHaveLength(2));
    expect(calls[1].args).toEqual(["p1", "s2", 955, null]);
  });

  it("waits for the line to be saved before rotating, since rotating re-scores it", async () => {
    const calls = heldFixSplit();
    vi.mocked(api.fixRotation).mockReset();
    vi.mocked(api.fixRotation).mockResolvedValue({ ok: true, split_x: 1000, score: 0.9, is_spread: true });
    await openQueue();
    const user = userEvent.setup();
    await user.dblClick(screen.getByAltText("page_0001.jpg"));
    const dialog = await screen.findByRole("dialog");

    press("ArrowRight");
    await user.click(within(dialog).getByRole("button", { name: /⟳ rotate/i }));
    expect(api.fixRotation).not.toHaveBeenCalled();

    await act(async () => calls[0].resolve());
    await waitFor(() => expect(api.fixRotation).toHaveBeenCalledWith("p1", "s1", 90));
  });

  it("says so when a line can't be saved, puts the scan back as the server has it, and doesn't approve it", async () => {
    const calls = heldFixSplit();
    await openQueue();
    vi.mocked(notifications.show).mockClear();

    press("ArrowRight");
    press("a");
    await act(async () => calls[0].reject(Object.assign(new Error("This scan has already been approved."), { status: 409 })));

    await waitFor(() =>
      expect(notifications.show).toHaveBeenCalledWith(expect.objectContaining({ color: "red", message: expect.stringContaining("page_0001.jpg") }))
    );
    expect(api.approveSplit).not.toHaveBeenCalled();
    await waitFor(() => expect(api.splitQueue).toHaveBeenCalledTimes(2)); // reloaded
  });
});
