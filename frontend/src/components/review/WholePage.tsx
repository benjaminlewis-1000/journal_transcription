import { ActionIcon, Group, Modal, Text } from "@mantine/core";
import { ReactNode, useEffect, useLayoutEffect, useRef, useState } from "react";
import type { ReviewFlag, ReviewLine } from "../../api/client";
import { PageBand } from "./PageBand";

// The whole page on a phone: its picture full screen, its flags boxed as
// on the computer. Pinch (or − / +) to zoom, drag to move around, tap a
// line to go to it.

// How far in it zooms: 1 is the page's width across the screen.
export const MAX_PAGE_ZOOM = 5;
// How much one press of − or + zooms.
export const ZOOM_STEP = 1.5;

export type PageView = { zoom: number; left: number; top: number };
// Where a pinch started: the view then, and the fingers (their midpoint
// from the view's top left corner, and how far apart they were).
export type PinchStart = PageView & { midX: number; midY: number; dist: number };

const clamp = (value: number, low: number, high: number) => Math.max(low, Math.min(high, value));

/** Where a pinch has got to: the zoom grows or shrinks with the fingers'
 * spread (kept between 1 and MAX_PAGE_ZOOM), and the view scrolls so the
 * spot that was between the fingers stays between them. */
export function pinchTo(start: PinchStart, now: { midX: number; midY: number; dist: number }): PageView {
  const zoom = clamp(start.zoom * (now.dist / start.dist), 1, MAX_PAGE_ZOOM);
  const grew = zoom / start.zoom;
  return {
    zoom,
    left: Math.max(0, (start.left + start.midX) * grew - now.midX),
    top: Math.max(0, (start.top + start.midY) * grew - now.midY),
  };
}

/** The line nearest a spot `y` down the page picture (its own pixels), by
 * the lines' saved places; null when no line has one. */
export function lineAt(y: number, lines: ReviewLine[], pitch: number): number | null {
  let nearest: number | null = null;
  let distance = Infinity;
  for (const line of lines) {
    if (line.y === null) continue;
    // A line's saved place is the top of a band one line spacing tall.
    const away = Math.abs(line.y + pitch / 2 - y);
    if (away < distance) {
      nearest = line.n;
      distance = away;
    }
  }
  return nearest;
}

export default function WholePage({
  opened,
  onClose,
  imageUrl,
  natural,
  pitch,
  lines,
  flags,
  activeFlagId,
  badge,
  onGoToLine,
}: {
  opened: boolean;
  onClose: () => void;
  imageUrl: string;
  natural: { w: number; h: number };
  pitch: number | null;
  lines: ReviewLine[];
  flags: ReviewFlag[];
  activeFlagId: string | null;
  badge: ReactNode;
  onGoToLine: (n: number) => void;
}) {
  const [view, setView] = useState<PageView>({ zoom: 1, left: 0, top: 0 });
  const viewRef = useRef(view);
  viewRef.current = view;
  // The element itself (not a ref): the modal puts it on the page a
  // render or two after it opens, and the pinch listeners wait for it.
  const [scroller, setScroller] = useState<HTMLDivElement | null>(null);

  useEffect(() => {
    if (opened) setView({ zoom: 1, left: 0, top: 0 });
  }, [opened]);
  // Scrolled after the new zoom is drawn, so the page is already its new size.
  useLayoutEffect(() => {
    if (!scroller) return;
    scroller.scrollLeft = view.left;
    scroller.scrollTop = view.top;
  }, [view, scroller]);

  // Pinching: two fingers zoom, here and not the browser's whole page
  // (touch-action below leaves only one-finger scrolling to the browser).
  // One finger scrolls as usual. Listeners of our own, because React's
  // touch listeners can't stop the browser's own handling. A move counts
  // only with two fingers down, and each new pair of fingers starts afresh.
  useEffect(() => {
    if (!scroller) return;
    let start: PinchStart | null = null;
    const fingers = (e: TouchEvent) => {
      const rect = scroller.getBoundingClientRect();
      const [a, b] = [e.touches[0], e.touches[1]];
      return {
        midX: (a.clientX + b.clientX) / 2 - rect.left,
        midY: (a.clientY + b.clientY) / 2 - rect.top,
        dist: Math.max(1, Math.hypot(a.clientX - b.clientX, a.clientY - b.clientY)),
      };
    };
    const onStart = (e: TouchEvent) => {
      if (e.touches.length === 2) start = { zoom: viewRef.current.zoom, left: scroller.scrollLeft, top: scroller.scrollTop, ...fingers(e) };
    };
    const onMove = (e: TouchEvent) => {
      if (!start || e.touches.length !== 2) return;
      e.preventDefault();
      setView(pinchTo(start, fingers(e)));
    };
    scroller.addEventListener("touchstart", onStart, { passive: true });
    scroller.addEventListener("touchmove", onMove, { passive: false });
    return () => {
      scroller.removeEventListener("touchstart", onStart);
      scroller.removeEventListener("touchmove", onMove);
    };
  }, [scroller]);

  // − and +: as a pinch about the middle of the screen.
  const zoomBy = (factor: number) => {
    if (!scroller) return;
    const midX = scroller.clientWidth / 2;
    const midY = scroller.clientHeight / 2;
    setView(pinchTo({ zoom: view.zoom, left: scroller.scrollLeft, top: scroller.scrollTop, midX, midY, dist: 1 }, { midX, midY, dist: factor }));
  };

  const goToTapped = (e: React.MouseEvent<HTMLDivElement>) => {
    const rect = e.currentTarget.getBoundingClientRect();
    if (!pitch || !rect.height) return;
    const n = lineAt(((e.clientY - rect.top) / rect.height) * natural.h, lines, pitch);
    if (n !== null) onGoToLine(n);
  };

  return (
    <Modal
      opened={opened}
      onClose={onClose}
      fullScreen
      title={
        <Group gap="xs" wrap="nowrap">
          <Text fw={500}>Whole page</Text>
          {badge}
        </Group>
      }
      styles={{
        content: { display: "flex", flexDirection: "column" },
        header: { gap: 8 },
        body: { flex: 1, minHeight: 0, display: "flex", flexDirection: "column", padding: 0 },
      }}
    >
      <Group justify="space-between" wrap="nowrap" px="md" pb={6} gap="xs">
        <Text size="xs" c="dimmed">
          Pinch to zoom. Tap a line to go to it.
        </Text>
        <Group gap={6} wrap="nowrap">
          <ActionIcon variant="default" size="lg" aria-label="Zoom out" disabled={view.zoom <= 1} onClick={() => zoomBy(1 / ZOOM_STEP)}>
            −
          </ActionIcon>
          <ActionIcon variant="default" size="lg" aria-label="Zoom in" disabled={view.zoom >= MAX_PAGE_ZOOM} onClick={() => zoomBy(ZOOM_STEP)}>
            +
          </ActionIcon>
        </Group>
      </Group>
      <div
        ref={setScroller}
        data-testid="whole-page-scroller"
        style={{ flex: 1, minHeight: 0, overflow: "auto", touchAction: "pan-x pan-y", overscrollBehavior: "contain" }}
      >
        <PageBand
          imageUrl={imageUrl}
          natural={natural}
          band={{ top: 0, height: natural.h }}
          flags={flags}
          activeFlagId={activeFlagId}
          zoom={view.zoom}
          testId="whole-page"
          boxTestId="whole-page-box"
          onClick={goToTapped}
        />
      </div>
    </Modal>
  );
}
