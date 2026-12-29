import { Box, Group, Modal, Text } from "@mantine/core";
import { useMediaQuery } from "@mantine/hooks";
import { notifications } from "@mantine/notifications";
import { useEffect, useRef, useState } from "react";
import { api, PictureBox } from "../api/client";
import { useBackCloses } from "../hooks/useBackCloses";
import { PHONE_QUERY } from "./review/PhoneReview";
import { LatestValueSender } from "../utils/latestValueSender";

// Drawing boxed pictures on a page's picture (backend PagePicture): drag on
// the page to draw a box, drag a box to move it, drag a corner to resize
// it. Free-form -- nothing snaps to OCR's word boxes. Each box is shown
// right after the last line it reaches, alongside the text (in the reader
// and every export). Boxes are in the picture's own pixels; a change is
// saved when the mouse is let go, one save at a time per box, newest wins.

type Corner = "nw" | "ne" | "sw" | "se";
export type Drag =
  | { kind: "new"; id: string; fromX: number; fromY: number }
  | { kind: "move"; id: string; fromX: number; fromY: number; orig: PictureBox }
  | { kind: "resize"; id: string; corner: Corner; fromX: number; fromY: number; orig: PictureBox };

// Smaller than this (picture pixels) on either side is a slip of the
// mouse, not a picture -- the same limit the server applies.
export const MIN_SIDE = 8;

const clamp = (value: number, low: number, high: number) => Math.max(low, Math.min(high, value));

// The box a drag has made so far, with the pointer at (x, y) in picture
// pixels, always kept inside the picture.
export function dragTo(drag: Drag, x: number, y: number, size: { w: number; h: number }): PictureBox {
  const px = clamp(Math.round(x), 0, size.w);
  const py = clamp(Math.round(y), 0, size.h);
  if (drag.kind === "new") {
    return { id: drag.id, x0: Math.min(drag.fromX, px), y0: Math.min(drag.fromY, py), x1: Math.max(drag.fromX, px), y1: Math.max(drag.fromY, py) };
  }
  const { orig } = drag;
  if (drag.kind === "move") {
    const dx = clamp(px - drag.fromX, -orig.x0, size.w - orig.x1);
    const dy = clamp(py - drag.fromY, -orig.y0, size.h - orig.y1);
    return { ...orig, x0: orig.x0 + dx, y0: orig.y0 + dy, x1: orig.x1 + dx, y1: orig.y1 + dy };
  }
  // The corner moves as far as the pointer has, not to the pointer: a
  // finger grabs it from a little way off (its grab area is bigger than
  // the square shown), and it mustn't jump there.
  const dx = Math.round(x) - drag.fromX;
  const dy = Math.round(y) - drag.fromY;
  const across = (edge: number) => clamp(edge + dx, 0, size.w);
  const down = (edge: number) => clamp(edge + dy, 0, size.h);
  const left = drag.corner === "nw" || drag.corner === "sw" ? across(orig.x0) : orig.x0;
  const right = drag.corner === "ne" || drag.corner === "se" ? across(orig.x1) : orig.x1;
  const top = drag.corner === "nw" || drag.corner === "ne" ? down(orig.y0) : orig.y0;
  const bottom = drag.corner === "sw" || drag.corner === "se" ? down(orig.y1) : orig.y1;
  return { ...orig, x0: Math.min(left, right), y0: Math.min(top, bottom), x1: Math.max(left, right), y1: Math.max(top, bottom) };
}

// A finger-sized grab area round each corner on a touch screen (CSS px).
export const TOUCH_GRAB = 40;
export const COARSE_POINTER = "(pointer: coarse)";

const CORNERS: Corner[] = ["nw", "ne", "sw", "se"];
const CORNER_CURSOR: Record<Corner, string> = { nw: "nwse-resize", se: "nwse-resize", ne: "nesw-resize", sw: "nesw-resize" };

function newId(): string {
  return typeof crypto !== "undefined" && "randomUUID" in crypto ? crypto.randomUUID() : `box-${Date.now()}-${Math.random().toString(36).slice(2)}`;
}

export default function PictureBoxEditor({
  projectId,
  pageId,
  opened,
  onClose,
  onChanged,
}: {
  projectId: string;
  pageId: string;
  opened: boolean;
  onClose: () => void;
  onChanged?: (boxes: PictureBox[]) => void;
}) {
  // A phone, or any touch screen: full screen, and corners a finger can grab.
  const small = useMediaQuery(PHONE_QUERY, undefined, { getInitialValueInEffect: false });
  const coarse = useMediaQuery(COARSE_POINTER, undefined, { getInitialValueInEffect: false });
  const touch = Boolean(small || coarse);
  const grab = touch ? TOUCH_GRAB : 12;
  const [boxes, setBoxes] = useState<PictureBox[]>([]);
  const [draft, setDraft] = useState<PictureBox | null>(null);
  const [size, setSize] = useState<{ w: number; h: number } | null>(null);
  const dragRef = useRef<Drag | null>(null);
  const draftRef = useRef<PictureBox | null>(null);
  const imgRef = useRef<HTMLImageElement | null>(null);
  const overlayRef = useRef<HTMLDivElement | null>(null);
  const onServer = useRef(new Set<string>()); // boxes the server has (create vs update)
  const where = useRef({ projectId, pageId });
  where.current = { projectId, pageId };

  const reload = () =>
    api.listPictures(where.current.projectId, where.current.pageId).then((list) => {
      onServer.current = new Set(list.map((b) => b.id));
      setBoxes(list);
      onChanged?.(list);
    });

  const senderRef = useRef<LatestValueSender<PictureBox> | null>(null);
  if (senderRef.current === null) {
    senderRef.current = new LatestValueSender<PictureBox>(
      (id, box) =>
        onServer.current.has(id)
          ? api.updatePicture(where.current.projectId, where.current.pageId, box)
          : api.createPicture(where.current.projectId, where.current.pageId, box).then(() => {
              onServer.current.add(id);
            }),
      (_id, err) => {
        notifications.show({ color: "red", message: `Couldn't save the picture box: ${(err as Error).message}` });
        reload();
      }
    );
  }
  const sender = senderRef.current;

  useEffect(() => {
    if (opened) reload();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [opened, projectId, pageId]);

  // The pointer's position in picture pixels.
  const toPicture = (e: React.PointerEvent): { x: number; y: number } | null => {
    const img = imgRef.current;
    if (!img || !size) return null;
    const rect = img.getBoundingClientRect();
    if (!rect.width || !rect.height) return null;
    return { x: ((e.clientX - rect.left) * size.w) / rect.width, y: ((e.clientY - rect.top) * size.h) / rect.height };
  };

  const begin = (e: React.PointerEvent, drag: (at: { x: number; y: number }) => Drag) => {
    const at = toPicture(e);
    if (!at) return;
    e.preventDefault();
    e.stopPropagation();
    overlayRef.current?.setPointerCapture?.(e.pointerId);
    dragRef.current = drag(at);
    // A move or resize starts from the box as it is: a click alone changes nothing.
    const first = dragRef.current.kind === "new" ? dragTo(dragRef.current, at.x, at.y, size!) : dragRef.current.orig;
    draftRef.current = first;
    setDraft(first);
  };

  const onMove = (e: React.PointerEvent) => {
    const drag = dragRef.current;
    const at = toPicture(e);
    if (!drag || !at || !size) return;
    const box = dragTo(drag, at.x, at.y, size);
    draftRef.current = box;
    setDraft(box);
  };

  const onUp = () => {
    const drag = dragRef.current;
    const box = draftRef.current;
    dragRef.current = null;
    draftRef.current = null;
    setDraft(null);
    if (!drag || !box) return;
    // Too small: a click, not a new box -- or an existing box squashed
    // flat, which then stays as it was. Unchanged: nothing to save.
    if (box.x1 - box.x0 < MIN_SIDE || box.y1 - box.y0 < MIN_SIDE) return;
    if (drag.kind !== "new" && ["x0", "y0", "x1", "y1"].every((k) => box[k as keyof PictureBox] === drag.orig[k as keyof PictureBox])) return;
    const next = drag.kind === "new" ? [...boxes, box] : boxes.map((b) => (b.id === box.id ? box : b));
    setBoxes(next);
    onChanged?.(next);
    sender.set(box.id, box);
  };

  const remove = (id: string) => {
    const next = boxes.filter((b) => b.id !== id);
    setBoxes(next);
    onChanged?.(next);
    sender.settled(id).then(() => {
      if (!onServer.current.has(id)) return;
      api
        .deletePicture(where.current.projectId, where.current.pageId, id)
        .then(() => onServer.current.delete(id))
        .catch((err: Error) => {
          notifications.show({ color: "red", message: `Couldn't delete the picture box: ${err.message}` });
          reload();
        });
    });
  };

  // Waits for the last save before closing, so whoever reloads next sees it.
  const close = () => {
    Promise.all(boxes.map((b) => sender.settled(b.id))).finally(onClose);
  };
  // On a phone or tablet, back closes it (see useBackCloses).
  useBackCloses(opened && touch, close);

  const pct = (value: number, of: number) => `${(value / of) * 100}%`;
  const shown = draft ? [...boxes.filter((b) => b.id !== draft.id), draft] : boxes;

  return (
    <Modal opened={opened} onClose={close} size="auto" fullScreen={touch} title="Pictures on this page">
      <Text size="sm" c="dimmed" mb="xs">
        {touch ? "Drag a finger across the page" : "Drag on the page"} to box a picture; drag a box to move it, or a corner to
        resize it. It's shown right after the last line it reaches, alongside the text.
      </Text>
      <Box pos="relative" style={{ display: "inline-block", lineHeight: 0 }}>
        <img
          ref={imgRef}
          src={`/api/projects/${projectId}/pages/${pageId}/image`}
          alt="page"
          draggable={false}
          // On a phone, the whole page on one screen: a finger on it
          // draws, so it can't scroll the page.
          style={{ display: "block", maxWidth: "100%", maxHeight: touch ? "calc(100dvh - 190px)" : "75vh", userSelect: "none" }}
          onLoad={(e) => setSize({ w: e.currentTarget.naturalWidth, h: e.currentTarget.naturalHeight })}
        />
        {size && (
          <div
            ref={overlayRef}
            data-testid="picture-overlay"
            style={{ position: "absolute", inset: 0, cursor: "crosshair", touchAction: "none" }}
            onPointerDown={(e) => begin(e, (at) => ({ kind: "new", id: newId(), fromX: Math.round(at.x), fromY: Math.round(at.y) }))}
            onPointerMove={onMove}
            onPointerUp={onUp}
            onPointerCancel={onUp}
          >
            {shown.map((box) => (
              <div
                key={box.id}
                data-testid="picture-box"
                style={{
                  position: "absolute",
                  left: pct(box.x0, size.w),
                  top: pct(box.y0, size.h),
                  width: pct(box.x1 - box.x0, size.w),
                  height: pct(box.y1 - box.y0, size.h),
                  border: "2px solid var(--mantine-color-grape-6)",
                  background: "rgba(190, 75, 219, 0.08)",
                  cursor: "move",
                }}
                onPointerDown={(e) =>
                  begin(e, (at) => ({ kind: "move", id: box.id, fromX: Math.round(at.x), fromY: Math.round(at.y), orig: box }))
                }
              >
                {CORNERS.map((corner) => (
                  // The square shown is small; what a finger can grab
                  // around it is bigger on a touch screen.
                  <div
                    key={corner}
                    data-testid={`picture-corner-${corner}`}
                    style={{
                      position: "absolute",
                      width: grab,
                      height: grab,
                      display: "flex",
                      alignItems: "center",
                      justifyContent: "center",
                      left: corner.endsWith("w") ? -grab / 2 - 1 : undefined,
                      right: corner.endsWith("e") ? -grab / 2 - 1 : undefined,
                      top: corner.startsWith("n") ? -grab / 2 - 1 : undefined,
                      bottom: corner.startsWith("s") ? -grab / 2 - 1 : undefined,
                      cursor: CORNER_CURSOR[corner],
                    }}
                    onPointerDown={(e) =>
                      begin(e, (at) => ({ kind: "resize", id: box.id, corner, fromX: Math.round(at.x), fromY: Math.round(at.y), orig: box }))
                    }
                  >
                    <div style={{ width: 12, height: 12, flex: "none", background: "var(--mantine-color-grape-6)" }} />
                  </div>
                ))}
                <button
                  type="button"
                  aria-label="Delete this picture box"
                  title="Delete this picture box"
                  style={
                    touch
                      ? // Clear of the top right corner's grab area.
                        { position: "absolute", top: 4, right: grab / 2 + 4, width: 36, height: 36, fontSize: 22, lineHeight: 1, padding: 0, cursor: "pointer" }
                      : { position: "absolute", top: 2, right: 2, lineHeight: 1, padding: "0 4px", cursor: "pointer" }
                  }
                  onPointerDown={(e) => e.stopPropagation()}
                  onClick={() => remove(box.id)}
                >
                  ×
                </button>
              </div>
            ))}
          </div>
        )}
      </Box>
      <Group justify="space-between" mt="xs">
        <Text size="xs" c="dimmed">
          {boxes.length === 0 ? "No pictures on this page yet." : `${boxes.length} picture${boxes.length === 1 ? "" : "s"} on this page.`}
        </Text>
      </Group>
    </Modal>
  );
}
