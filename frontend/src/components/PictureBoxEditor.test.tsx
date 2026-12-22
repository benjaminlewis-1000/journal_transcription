import { MantineProvider } from "@mantine/core";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import PictureBoxEditor, { dragTo } from "./PictureBoxEditor";
import { api, PictureBox } from "../api/client";
import { theme } from "../theme";

vi.mock("../api/client");
vi.mock("@mantine/notifications", () => ({ notifications: { show: vi.fn() } }));

// jsdom has no PointerEvent; React reads clientX/Y off whatever it gets.
beforeAll(() => {
  if (!("PointerEvent" in window)) {
    class PointerEventShim extends MouseEvent {
      pointerId: number;
      constructor(type: string, init: PointerEventInit = {}) {
        super(type, init);
        this.pointerId = init.pointerId ?? 1;
      }
    }
    (window as unknown as { PointerEvent: typeof PointerEventShim }).PointerEvent = PointerEventShim;
  }
});

const SIZE = { w: 800, h: 1000 };

describe("dragTo", () => {
  it("draws a new box between where the drag started and the pointer, either way round", () => {
    expect(dragTo({ kind: "new", id: "n", fromX: 300, fromY: 400 }, 100, 200, SIZE)).toEqual({ id: "n", x0: 100, y0: 200, x1: 300, y1: 400 });
  });

  it("moves a box by the pointer's travel but never off the picture", () => {
    const orig: PictureBox = { id: "b", x0: 100, y0: 100, x1: 300, y1: 200 };
    expect(dragTo({ kind: "move", id: "b", fromX: 150, fromY: 150, orig }, 200, 170, SIZE)).toEqual({ ...orig, x0: 150, y0: 120, x1: 350, y1: 220 });
    expect(dragTo({ kind: "move", id: "b", fromX: 150, fromY: 150, orig }, 2000, -500, SIZE)).toEqual({ ...orig, x0: 600, y0: 0, x1: 800, y1: 100 });
  });

  it("resizes from the dragged corner, the opposite one staying put", () => {
    const orig: PictureBox = { id: "b", x0: 100, y0: 100, x1: 300, y1: 200 };
    expect(dragTo({ kind: "resize", id: "b", corner: "se", orig }, 400, 260, SIZE)).toEqual({ ...orig, x1: 400, y1: 260 });
    expect(dragTo({ kind: "resize", id: "b", corner: "nw", orig }, 50, -20, SIZE)).toEqual({ ...orig, x0: 50, y0: 0 });
    // dragged past the opposite corner: the box flips rather than going negative
    expect(dragTo({ kind: "resize", id: "b", corner: "nw", orig }, 350, 250, SIZE)).toEqual({ ...orig, x0: 300, y0: 200, x1: 350, y1: 250 });
  });
});

describe("PictureBoxEditor", () => {
  beforeEach(() => {
    vi.mocked(api.listPictures).mockReset().mockResolvedValue([]);
    vi.mocked(api.createPicture).mockReset().mockImplementation((_p, _pg, box) => Promise.resolve(box));
    vi.mocked(api.updatePicture).mockReset().mockImplementation((_p, _pg, box) => Promise.resolve(box));
    vi.mocked(api.deletePicture).mockReset().mockResolvedValue({ ok: true });
  });

  // The page picture is 800 x 1000 pixels, shown at 400 x 500 on screen:
  // every screen pixel is two picture pixels.
  async function openEditor(boxes: PictureBox[] = []) {
    vi.mocked(api.listPictures).mockResolvedValue(boxes);
    const onClose = vi.fn();
    render(
      <MantineProvider theme={theme}>
        <PictureBoxEditor projectId="p1" pageId="pg1" opened onClose={onClose} />
      </MantineProvider>
    );
    const img = await screen.findByAltText("page");
    Object.defineProperty(img, "naturalWidth", { value: 800 });
    Object.defineProperty(img, "naturalHeight", { value: 1000 });
    img.getBoundingClientRect = () => ({ left: 0, top: 0, width: 400, height: 500, right: 400, bottom: 500, x: 0, y: 0, toJSON: () => ({}) });
    fireEvent.load(img);
    const overlay = await screen.findByTestId("picture-overlay");
    await waitFor(() => expect(api.listPictures).toHaveBeenCalled());
    return { overlay, onClose };
  }

  const drag = (from: Element, to: Element, [x0, y0]: number[], [x1, y1]: number[]) => {
    fireEvent.pointerDown(from, { clientX: x0, clientY: y0, pointerId: 1 });
    fireEvent.pointerMove(to, { clientX: x1, clientY: y1, pointerId: 1 });
    fireEvent.pointerUp(to, { clientX: x1, clientY: y1, pointerId: 1 });
  };

  it("draws a box where the mouse is dragged, in the picture's own pixels, and saves it", async () => {
    const { overlay } = await openEditor();

    act(() => drag(overlay, overlay, [25, 50], [175, 90]));

    await waitFor(() => expect(api.createPicture).toHaveBeenCalledTimes(1));
    const [, , box] = vi.mocked(api.createPicture).mock.calls[0];
    expect(box).toMatchObject({ x0: 50, y0: 100, x1: 350, y1: 180 });
    expect(box.id).toBeTruthy(); // made here, so a retried create can't make two
    expect(screen.getAllByTestId("picture-box")).toHaveLength(1);
  });

  it("ignores a click that doesn't draw anything", async () => {
    const { overlay } = await openEditor();

    act(() => drag(overlay, overlay, [25, 50], [26, 51]));

    expect(api.createPicture).not.toHaveBeenCalled();
    expect(screen.queryByTestId("picture-box")).toBeNull();
  });

  it("moves a box when it's dragged, and resizes it from a corner", async () => {
    const { overlay } = await openEditor([{ id: "b1", x0: 100, y0: 100, x1: 300, y1: 200 }]);
    const box = await screen.findByTestId("picture-box");

    act(() => drag(box, overlay, [100, 75], [110, 85])); // 10 screen px = 20 picture px each way
    await waitFor(() => expect(api.updatePicture).toHaveBeenCalledWith("p1", "pg1", { id: "b1", x0: 120, y0: 120, x1: 320, y1: 220 }));

    act(() => drag(screen.getByTestId("picture-corner-se"), overlay, [160, 110], [200, 150]));
    await waitFor(() => expect(api.updatePicture).toHaveBeenLastCalledWith("p1", "pg1", { id: "b1", x0: 120, y0: 120, x1: 400, y1: 300 }));
    expect(api.createPicture).not.toHaveBeenCalled();
  });

  it("deletes a box with its ×, without starting a drag", async () => {
    await openEditor([{ id: "b1", x0: 100, y0: 100, x1: 300, y1: 200 }]);

    fireEvent.click(await screen.findByRole("button", { name: "Delete this picture box" }));

    await waitFor(() => expect(api.deletePicture).toHaveBeenCalledWith("p1", "pg1", "b1"));
    expect(screen.queryByTestId("picture-box")).toBeNull();
    expect(api.updatePicture).not.toHaveBeenCalled();
  });
});
