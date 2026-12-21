import { Box, Button, Card, Group, Kbd, LoadingOverlay, Modal, Stack, Text, Title } from "@mantine/core";
import { useMediaQuery } from "@mantine/hooks";
import { notifications } from "@mantine/notifications";
import { IconCheck } from "@tabler/icons-react";
import { useWindowVirtualizer } from "@tanstack/react-virtual";
import { memo, useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import { useParams } from "react-router-dom";
import { api, SplitQueueItem } from "../api/client";
import { originalProblemLabel } from "../components/OriginalProblemAlert";
import { useActivityHeartbeat } from "../hooks/useActivityHeartbeat";
import { LatestValueSender } from "../utils/latestValueSender";

// A spine tilted more than this fraction of the image's width between
// its top and bottom handle is almost certainly a bad drag, not a
// deliberately-corrected un-trued-up photo -- confirmed live: an
// accidental approval with the bottom handle dragged most of the way
// across the image went unnoticed until someone happened to look at
// that page much later. Warning at approve time (not drag time) is
// deliberate: a human mid-correction drags through all sorts of
// intermediate positions before landing on the right one.
const EXTREME_SKEW_FRACTION = 0.05;

interface RecentApproval {
  scanId: string;
  filename: string;
}

function scoreColor(score: number | null): string {
  if (score === null) return "gray";
  if (score >= 0.8) return "green";
  if (score >= 0.5) return "yellow";
  return "red";
}

/** Over a scan's picture when its original file is missing or changed
 * (or the picture failed to load), instead of a silently broken image. */
function ImageProblem({ problem, failed }: { problem: SplitQueueItem["original_problem"]; failed: boolean }) {
  const label = originalProblemLabel(problem) ?? (failed ? "Couldn't load the picture" : null);
  if (!label) return null;
  return (
    <Stack
      align="center"
      justify="center"
      gap={2}
      style={{ position: "absolute", inset: 0, background: "rgba(255,255,255,0.85)", pointerEvents: "none" }}
    >
      <Text size="sm" fw={600} c="red">
        {label}
      </Text>
      {problem && (
        <Text size="xs" c="dimmed" ta="center" px="xs">
          Can't be split or transcribed until it's restored -- see the admin banner.
        </Text>
      )}
    </Stack>
  );
}

/** Plain, non-interactive preview used by the grid cards -- always a
 * straight line at split_x, ignoring any diagonal tilt. A 160px thumbnail
 * is too small to usefully show or edit a tilt; that only happens in the
 * expanded SpineEditor below.
 */
function ScanImage({
  projectId,
  item,
  height,
  lazy = false,
  maxHeight,
}: {
  projectId: string;
  item: SplitQueueItem;
  height: number | string;
  lazy?: boolean;
  // Downscales server-side (see get_scan_image's max_height param) --
  // the grid passes a small value since its tiles are only ever shown
  // at 160px CSS height; without it, every tile downloaded the full
  // camera-resolution original, which was the real cost behind "split
  // review still loads everything" even with the grid itself window-
  // virtualized. Omitted for the expanded/spine-editing view below,
  // which wants full resolution.
  maxHeight?: number;
}) {
  // ?r= busts the browser cache on rotation -- the thumbnail is
  // rendered server-side per scan.rotation (see get_scan_image) at
  // this same URL, so without this the browser (mobile Safari
  // especially) just keeps showing the pre-rotation bytes.
  const src = `/api/projects/${projectId}/scans/${item.scan_id}/thumbnail?r=${item.rotation}${maxHeight ? `&max_height=${maxHeight}` : ""}`;
  // Keyed by src, so a tile reused for another scan starts clean.
  const [failedSrc, setFailedSrc] = useState<string | null>(null);
  return (
    <div style={{ position: "relative", background: "#eee", height }}>
      <img
        src={src}
        alt={item.filename}
        loading={lazy ? "lazy" : undefined}
        style={{ width: "100%", height: "100%", objectFit: "contain" }}
        onError={() => setFailedSrc(src)}
      />
      <ImageProblem problem={item.original_problem} failed={failedSrc === src} />
      {item.split_x !== null && item.width !== null && (
        <div
          style={{
            position: "absolute",
            top: 0,
            bottom: 0,
            left: `${(item.split_x / item.width) * 100}%`,
            width: 3,
            background: `var(--mantine-color-${scoreColor(item.score)}-6)`,
          }}
        />
      )}
    </div>
  );
}

const HANDLE_SIZE = 28; // touch-friendly; a mouse-sized 12px handle is hard to grab with a finger

/** The expanded, editable spine line: a straight line from (topX, 0) to
 * (bottomX, 1), with a drag handle at each end so a diagonal spine (an
 * un-trued-up photo) can be corrected without touching the detection
 * algorithm itself. A plain click anywhere else on the image snaps the
 * whole line straight to that x -- the common "just tell it where the
 * spine is" case.
 */
function SpineEditor({
  projectId,
  item,
  onChange,
}: {
  projectId: string;
  item: SplitQueueItem;
  onChange: (splitX: number, splitXBottom: number) => void;
}) {
  const containerRef = useRef<HTMLDivElement>(null);
  const [dragging, setDragging] = useState<"top" | "bottom" | null>(null);
  const [liveTopX, setLiveTopX] = useState(item.split_x);
  const [liveBottomX, setLiveBottomX] = useState(item.split_x_bottom ?? item.split_x);
  const [failedSrc, setFailedSrc] = useState<string | null>(null);

  useEffect(() => {
    setLiveTopX(item.split_x);
    setLiveBottomX(item.split_x_bottom ?? item.split_x);
  }, [item.scan_id, item.split_x, item.split_x_bottom]);

  const fractionFromClientX = (clientX: number): number => {
    const rect = containerRef.current?.getBoundingClientRect();
    if (!rect || rect.width === 0) return 0;
    return Math.min(1, Math.max(0, (clientX - rect.left) / rect.width));
  };

  useEffect(() => {
    if (!dragging || item.width === null) return;
    const move = (e: PointerEvent) => {
      const x = Math.round(fractionFromClientX(e.clientX) * item.width!);
      if (dragging === "top") setLiveTopX(x);
      else setLiveBottomX(x);
    };
    const up = (e: PointerEvent) => {
      const x = Math.round(fractionFromClientX(e.clientX) * item.width!);
      setDragging(null);
      if (dragging === "top") onChange(x, liveBottomX ?? x);
      else onChange(liveTopX ?? x, x);
    };
    window.addEventListener("pointermove", move);
    window.addEventListener("pointerup", up);
    return () => {
      window.removeEventListener("pointermove", move);
      window.removeEventListener("pointerup", up);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [dragging]);

  const handleContainerClick = (e: React.MouseEvent) => {
    if (dragging || item.width === null) return;
    const x = Math.round(fractionFromClientX(e.clientX) * item.width);
    setLiveTopX(x);
    setLiveBottomX(x);
    onChange(x, x);
  };

  if (item.width === null || liveTopX === null) return null;
  const topPct = (liveTopX / item.width) * 100;
  const bottomPct = ((liveBottomX ?? liveTopX) / item.width) * 100;
  const color = scoreColor(item.score);
  const src = `/api/projects/${projectId}/scans/${item.scan_id}/thumbnail?r=${item.rotation}`;
  const failed = failedSrc === src;

  return (
    <div
      ref={containerRef}
      onClick={handleContainerClick}
      style={{
        position: "relative",
        background: "#eee",
        cursor: "crosshair",
        touchAction: dragging ? "none" : undefined,
        // A picture that didn't load has no height of its own to show the message in.
        minHeight: failed || item.original_problem ? 200 : undefined,
      }}
    >
      <img
        src={src}
        alt={item.filename}
        draggable={false}
        style={{ width: "100%", height: "auto", display: "block" }}
        onError={() => setFailedSrc(src)}
      />
      <ImageProblem problem={item.original_problem} failed={failed} />
      <svg style={{ position: "absolute", top: 0, left: 0, width: "100%", height: "100%", pointerEvents: "none" }} preserveAspectRatio="none">
        <line
          x1={`${topPct}%`}
          y1="0%"
          x2={`${bottomPct}%`}
          y2="100%"
          stroke={`var(--mantine-color-${color}-6)`}
          strokeWidth={3}
          vectorEffect="non-scaling-stroke"
        />
      </svg>
      {(["top", "bottom"] as const).map((end) => (
        <div
          key={end}
          onPointerDown={(e) => {
            e.stopPropagation();
            e.currentTarget.setPointerCapture(e.pointerId);
            setDragging(end);
          }}
          style={{
            position: "absolute",
            left: `${end === "top" ? topPct : bottomPct}%`,
            top: end === "top" ? 0 : "100%",
            width: HANDLE_SIZE,
            height: HANDLE_SIZE,
            marginLeft: -HANDLE_SIZE / 2,
            marginTop: -HANDLE_SIZE / 2,
            borderRadius: "50%",
            background: `var(--mantine-color-${color}-6)`,
            border: "2px solid white",
            boxShadow: "0 1px 3px rgba(0,0,0,0.4)",
            cursor: "grab",
            touchAction: "none",
          }}
        />
      ))}
    </div>
  );
}

const GRID_ROW_HEIGHT = 220; // 160px thumbnail + caption line + Card padding/border, fixed so the virtualizer can size rows without measuring
const GRID_GAP = 16;

/** One grid tile, memoized so approving/selecting a page -- which changes
 * `items`'/`selected`'s identity on every row -- only actually re-renders
 * the one or two tiles whose own props (this item, or its selected-ness)
 * changed, instead of every tile in the (previously hundreds-long) grid
 * re-rendering and reflowing together. That reflow, competing with
 * however many thumbnails were still mid-decode, was the real source of
 * the reported lag -- confirmed by the fix being virtualization (below,
 * which also means most tiles aren't mounted at all) plus this.
 */
const GridTile = memo(function GridTile({
  projectId,
  item,
  isSelected,
  onSelect,
}: {
  projectId: string;
  item: SplitQueueItem;
  isSelected: boolean;
  onSelect: (scanId: string, expand: boolean) => void;
}) {
  return (
    <Card
      withBorder
      padding="xs"
      onClick={() => onSelect(item.scan_id, false)}
      onDoubleClick={() => onSelect(item.scan_id, true)}
      style={{
        cursor: "pointer",
        borderColor: isSelected ? "var(--mantine-color-indigo-6)" : undefined,
        borderWidth: isSelected ? 2 : 1,
      }}
    >
      <Card.Section>
        <ScanImage projectId={projectId} item={item} height={160} lazy maxHeight={400} />
      </Card.Section>
      <Text size="xs" c="dimmed" mt={4} truncate>
        {item.notebook_label} · {item.filename} · {item.kind} · score {item.score?.toFixed(2) ?? "–"}
      </Text>
    </Card>
  );
});

const HOTKEY_HINT = (
  <Text size="sm" c="dimmed">
    Shortcuts: <Kbd>A</Kbd> approve selected, <Kbd>↑</Kbd>/<Kbd>↓</Kbd> move, <Kbd>←</Kbd>/<Kbd>→</Kbd> nudge the split
    line.
  </Text>
);

export default function SplitReview() {
  const { projectId } = useParams();
  const [items, setItems] = useState<SplitQueueItem[]>([]);
  const [selected, setSelected] = useState(0);
  const [expanded, setExpanded] = useState(false);
  const [rotating, setRotating] = useState(false);
  const [skewConfirmItem, setSkewConfirmItem] = useState<SplitQueueItem | null>(null);
  // Session-only, not persisted -- a quick way back to "undo" an
  // approval from a few items/minutes ago, since the item itself
  // disappears from the grid above the instant it's approved (the
  // queue only ever lists still-pending scans).
  const [recentApprovals, setRecentApprovals] = useState<RecentApproval[]>([]);
  const isMobile = useMediaQuery("(max-width: 48em)");
  // Mirrors SimpleGrid's old `cols={{ base: 2, sm: 3, md: 4, lg: 5 }}` --
  // needed explicitly now since the virtualized grid below lays out rows
  // itself rather than handing that to SimpleGrid.
  const isSm = useMediaQuery("(min-width: 48em)");
  const isMd = useMediaQuery("(min-width: 62em)");
  const isLg = useMediaQuery("(min-width: 75em)");
  const cols = isLg ? 5 : isMd ? 4 : isSm ? 3 : 2;
  useActivityHeartbeat(projectId ?? null);

  // Split lines (audit #18). A move shows at once and is saved through
  // splitSaver: one save at a time per scan, newest line wins, so quick
  // presses add up and a slow reply can't put an older line back.
  // lineRef holds each scan's newest line, so a press builds on the one
  // before even if the screen hasn't redrawn in between. Anything the
  // server does with the line (approving cuts the pages there; rotating
  // or changing the layout re-scores it) waits until it's saved.
  const lineRef = useRef(new Map<string, { top: number; bottom: number | null }>());
  const filenameRef = useRef(new Map<string, string>());
  const projectIdRef = useRef(projectId);
  projectIdRef.current = projectId;
  const reloadRef = useRef<() => void>(() => undefined);
  const splitSaverRef = useRef<LatestValueSender<{ top: number; bottom: number | null }> | null>(null);
  if (splitSaverRef.current === null) {
    splitSaverRef.current = new LatestValueSender(
      (scanId, line) => api.fixSplit(projectIdRef.current as string, scanId, line.top, line.bottom),
      (scanId, err) => {
        lineRef.current.delete(scanId);
        notifications.show({
          message: `Couldn't save the split line for ${filenameRef.current.get(scanId) ?? "a scan"}: ${(err as Error).message}. It's back as the server has it.`,
          color: "red",
        });
        reloadRef.current();
      }
    );
  }
  const splitSaver = splitSaverRef.current;

  // Fresh items from the server, except a line still being saved: the
  // server doesn't have that one yet, and the screen shows what's coming.
  const withUnsavedLines = useCallback(
    (fresh: SplitQueueItem[]) => {
      for (const scanId of [...lineRef.current.keys()]) {
        if (!splitSaver.busy(scanId)) lineRef.current.delete(scanId);
      }
      return fresh.map((it) => {
        const line = lineRef.current.get(it.scan_id);
        return line ? { ...it, split_x: line.top, split_x_bottom: line.bottom } : it;
      });
    },
    [splitSaver]
  );

  const reload = useCallback(() => {
    if (!projectId) return;
    api.splitQueue(projectId).then((fresh) => setItems(withUnsavedLines(fresh)));
  }, [projectId, withUnsavedLines]);
  reloadRef.current = reload;

  // Keeps the modal pinned to the same scan across a reload (rotation
  // changes the scan's score/position in the sorted queue) instead of
  // silently showing whatever ends up at the old numeric index.
  const reloadKeepingSelection = useCallback((scanId: string) => {
    if (!projectId) return;
    api.splitQueue(projectId).then((fresh) => {
      setItems(withUnsavedLines(fresh));
      const idx = fresh.findIndex((it) => it.scan_id === scanId);
      if (idx === -1) setExpanded(false);
      else setSelected(idx);
    });
  }, [projectId, withUnsavedLines]);

  useEffect(reload, [reload]);

  // Updates the scan by id, never by its place in the list: approving the
  // one before it moves every scan up a place while a save is in flight.
  const moveLine = (item: SplitQueueItem, top: number, bottom: number | null) => {
    lineRef.current.set(item.scan_id, { top, bottom });
    filenameRef.current.set(item.scan_id, item.filename);
    setItems((prev) => prev.map((it) => (it.scan_id === item.scan_id ? { ...it, split_x: top, split_x_bottom: bottom } : it)));
    splitSaver.set(item.scan_id, { top, bottom });
  };

  const nudge = (delta: number) => {
    const item = items[selected];
    if (!item || item.split_x === null || !projectId) return;
    const line = lineRef.current.get(item.scan_id) ?? { top: item.split_x, bottom: item.split_x_bottom };
    moveLine(item, line.top + delta, line.bottom === null ? null : line.bottom + delta);
  };

  const setSpine = (splitX: number, splitXBottom: number) => {
    const item = items[selected];
    if (!item || !projectId) return;
    moveLine(item, splitX, splitXBottom === splitX ? null : splitXBottom);
  };

  const rotate = (delta: number) => {
    const item = items[selected];
    if (!item || !projectId || rotating) return;
    const newRotation = (item.rotation + delta + 360) % 360;
    setRotating(true);
    splitSaver.settled(item.scan_id).then((saved) => {
      if (!saved) return setRotating(false); // the error says why; the scan is reloaded
      api
        .fixRotation(projectId, item.scan_id, newRotation)
        .then(() => reloadKeepingSelection(item.scan_id))
        // Refused once a page has transcription or review work on it.
        .catch((err: Error) => notifications.show({ message: `Couldn't rotate ${item.filename}: ${err.message}`, color: "red" }))
        .finally(() => setRotating(false));
    });
  };

  const undoApproval = (scanId: string, filename: string) => {
    if (!projectId) return;
    api
      .unapproveSplit(projectId, scanId)
      .then(() => {
        setRecentApprovals((prev) => prev.filter((r) => r.scanId !== scanId));
        reload();
        notifications.show({ message: `Undid approval of ${filename}`, color: "green", icon: <IconCheck size={16} /> });
      })
      .catch((err: Error) => notifications.show({ message: err.message, color: "red" }));
  };

  // A spread's two Pages don't exist until approval, so "defer this
  // half" (a cover/doodle half-page) has to ride along on the approve
  // call itself -- these reset whenever the selection changes so a
  // stray toggle never silently carries over onto the next scan.
  const [deferLeft, setDeferLeft] = useState(false);
  const [deferRight, setDeferRight] = useState(false);
  useEffect(() => {
    setDeferLeft(false);
    setDeferRight(false);
  }, [selected]);

  // Guards against approving the same scan twice before React has had a
  // chance to re-render `items` without it -- confirmed live (2026-12-
  // 15) as the real cause of a batch of duplicated pages: a fast double-
  // press of the "a" shortcut (or a double-click/double-tap) can both
  // land while this closure still sees the same already-rendered item,
  // since the optimistic `setItems` below only *schedules* its removal
  // rather than removing it synchronously. A plain ref, checked and set
  // before anything else here, closes that window regardless of render
  // timing.
  const approvingScanIdsRef = useRef<Set<string>>(new Set());

  const doApprove = (item: SplitQueueItem) => {
    if (!projectId) return;
    if (approvingScanIdsRef.current.has(item.scan_id)) return;
    approvingScanIdsRef.current.add(item.scan_id);
    // Optimistic: the approval itself (creating pages, re-scoring,
    // etc.) happens server-side regardless, so there's no reason the
    // human has to sit watching that round trip before the next page
    // can show -- confirmed as a real, felt delay before this. Removing
    // the item locally, right here, is also exactly what lets the next
    // item slide into the same `selected` index with zero wait.
    setItems((prev) => prev.filter((it) => it.scan_id !== item.scan_id));
    // The approval cuts the pages at the line the server has, so it waits
    // for this scan's line to be saved (audit #18); if that failed, the
    // error says so and the scan comes back instead.
    if (!splitSaver.busy(item.scan_id)) {
      sendApproval(item); // nothing to wait for: sent at once, as before
      return;
    }
    splitSaver.settled(item.scan_id).then((saved) => {
      if (saved) sendApproval(item);
      else approvingScanIdsRef.current.delete(item.scan_id);
    });
  };

  const sendApproval = (item: SplitQueueItem) => {
    if (!projectId) return;
    setRecentApprovals((prev) => [{ scanId: item.scan_id, filename: item.filename }, ...prev].slice(0, 10));
    notifications.show({
      message: (
        <Group gap="xs" justify="space-between" wrap="nowrap">
          <Text size="sm">Approved {item.filename}</Text>
          <Button size="compact-xs" variant="white" color="green" onClick={() => undoApproval(item.scan_id, item.filename)}>
            Undo
          </Button>
        </Group>
      ),
      color: "green",
      autoClose: 8000,
    });
    const approve =
      item.kind === "single" ? api.approveSingle(projectId, item.scan_id) : api.approveSplit(projectId, item.scan_id, deferLeft, deferRight);
    approve
      .catch((err: Error) => {
        // The optimistic removal above was wrong -- it never actually
        // went through server-side, so put it back rather than silently
        // leaving it gone from the queue.
        notifications.show({ message: `Failed to approve ${item.filename}: ${err.message}`, color: "red" });
        reload();
      })
      .finally(() => {
        approvingScanIdsRef.current.delete(item.scan_id);
      });
  };

  const approveSelectedRow = () => {
    const item = items[selected];
    if (!item) return;
    if (item.kind === "spread" && item.split_x !== null && item.width) {
      const skew = Math.abs((item.split_x_bottom ?? item.split_x) - item.split_x);
      if (skew / item.width > EXTREME_SKEW_FRACTION) {
        setSkewConfirmItem(item);
        return;
      }
    }
    doApprove(item);
  };

  const deferSingle = () => {
    const item = items[selected];
    if (!item || !projectId || !item.page_id) return;
    // Optimistic, same reasoning as doApprove above -- leaves split
    // review entirely (see the backend endpoint), and removing it here
    // rather than waiting on the request is what lets the next item
    // slide into the same `selected` index immediately.
    setItems((prev) => prev.filter((it) => it.scan_id !== item.scan_id));
    api.deferPage(projectId, item.page_id, true).catch((err: Error) => {
      notifications.show({ message: `Failed to defer: ${err.message}`, color: "red" });
      reload();
    });
  };

  // Changing the layout re-scores the split, so a line still being saved
  // would land on top of the new one: it waits.
  const fixLayout = (isSpread: boolean) => {
    const item = items[selected];
    if (!item || !projectId) return;
    splitSaver.settled(item.scan_id).then((saved) => {
      if (!saved) return;
      api.fixLayout(projectId, item.scan_id, isSpread).then(() => {
        setExpanded(false);
        reload();
      });
    });
  };
  const markNotASpread = () => fixLayout(false);
  const markIsASpread = () => fixLayout(true);

  // Replaced every render, so a key press always acts on the list as it's
  // drawn right now. The listener itself is attached once: re-attaching
  // it in an effect keyed on [items, selected] left a gap after every
  // change -- between the redraw and the effect running -- where a press
  // reached the previous closure and its stale list (a press right after
  // the list loaded did nothing; a fast second press after an approve
  // acted on the old list).
  const onKeyRef = useRef<(e: KeyboardEvent) => void>(() => undefined);
  onKeyRef.current = (e: KeyboardEvent) => {
    // Without this, the browser's own default arrow-key behavior
    // (scrolling, or moving a text caret if focus/caret-browsing
    // landed on any text node) fires alongside ours -- visibly a
    // stray cursor sweeping across the page image, on top of our
    // own split-line movement.
    if (["ArrowDown", "ArrowUp", "ArrowLeft", "ArrowRight"].includes(e.key)) e.preventDefault();
    if (e.key === "a" || e.key === "A") approveSelectedRow();
    if (e.key === "ArrowDown") setSelected((s) => Math.min(s + 1, items.length - 1));
    if (e.key === "ArrowUp") setSelected((s) => Math.max(s - 1, 0));
    if (e.key === "ArrowLeft") nudge(-5);
    if (e.key === "ArrowRight") nudge(5);
  };
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => onKeyRef.current(e);
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);

  // Warms the browser's own image cache for whatever's coming up next --
  // the full-resolution image the expanded view will actually request
  // (not the small grid thumbnail), since approving/deferring/arrowing
  // down lands there next. Without this, advancing to the next page
  // meant waiting on *that* image's own fetch+decode on top of the
  // approve call itself. Same URL the expanded ScanImage/SpineEditor
  // below build, so it's a straight cache hit once it's actually shown.
  useEffect(() => {
    if (!projectId) return;
    const next = items[selected + 1];
    if (!next) return;
    const img = new Image();
    img.src = `/api/projects/${projectId}/scans/${next.scan_id}/thumbnail?r=${next.rotation}`;
  }, [projectId, items, selected]);

  const onTileSelect = useCallback(
    (scanId: string, expand: boolean) => {
      const idx = items.findIndex((it) => it.scan_id === scanId);
      if (idx === -1) return;
      setSelected(idx);
      if (expand || isMobile) setExpanded(true);
    },
    [items, isMobile],
  );

  const rowCount = Math.ceil(items.length / cols);
  const gridParentRef = useRef<HTMLDivElement>(null);
  const gridOffsetRef = useRef(0);
  useLayoutEffect(() => {
    gridOffsetRef.current = gridParentRef.current?.offsetTop ?? 0;
  });
  const rowVirtualizer = useWindowVirtualizer({
    count: rowCount,
    estimateSize: () => GRID_ROW_HEIGHT + GRID_GAP,
    overscan: 3,
    scrollMargin: gridOffsetRef.current,
  });
  const virtualRows = rowVirtualizer.getVirtualItems();

  if (!projectId) return null;

  const selectedItem = items[selected];

  return (
    <Stack gap="md">
      <Title order={2}>Split review</Title>
      <Text size="sm" c="dimmed">
        Sorted worst score first. {isMobile ? "Tap" : "Double-click"} a page to inspect it larger.
      </Text>
      {!isMobile && HOTKEY_HINT}
      {recentApprovals.length > 0 && (
        <Card withBorder padding="xs">
          <Text size="xs" c="dimmed" mb={4}>
            Recently approved -- undo one if it was a mistake:
          </Text>
          <Group gap="xs" wrap="wrap">
            {recentApprovals.map((r) => (
              <Button key={r.scanId} size="compact-xs" variant="default" onClick={() => undoApproval(r.scanId, r.filename)}>
                Undo {r.filename}
              </Button>
            ))}
          </Group>
        </Card>
      )}
      {/* Window-virtualized: with potentially hundreds of pages in the
          queue, mounting every tile's <img> at once (no windowing, no
          lazy-loading) meant hundreds of concurrent thumbnail
          requests/decodes, and any state change (approving one page)
          re-rendered and reflowed the entire grid while many of those
          decodes were still in flight -- the real source of the reported
          lag. Only rows actually in or near the viewport are mounted now. */}
      <div ref={gridParentRef} style={{ position: "relative", height: rowVirtualizer.getTotalSize() }}>
        {virtualRows.map((virtualRow) => {
          const rowStart = virtualRow.index * cols;
          const rowItems = items.slice(rowStart, rowStart + cols);
          return (
            <div
              key={virtualRow.key}
              style={{
                position: "absolute",
                top: 0,
                left: 0,
                width: "100%",
                height: GRID_ROW_HEIGHT, // leaves GRID_GAP of empty space below, baked into estimateSize, before the next translated row
                transform: `translateY(${virtualRow.start - rowVirtualizer.options.scrollMargin}px)`,
                display: "grid",
                gridTemplateColumns: `repeat(${cols}, 1fr)`,
                gap: GRID_GAP,
                alignItems: "start",
              }}
            >
              {rowItems.map((item, colIdx) => (
                <GridTile
                  key={item.scan_id}
                  projectId={projectId}
                  item={item}
                  isSelected={rowStart + colIdx === selected}
                  onSelect={onTileSelect}
                />
              ))}
            </div>
          );
        })}
      </div>

      <Modal
        opened={expanded}
        onClose={() => setExpanded(false)}
        size="xl"
        fullScreen={isMobile}
        title={selectedItem ? `${selectedItem.notebook_label} · ${selectedItem.filename}` : undefined}
      >
        <Stack gap="sm">
          {!isMobile && HOTKEY_HINT}
          <Box pos="relative">
            <LoadingOverlay visible={rotating} overlayProps={{ radius: "sm", blur: 1 }} />
            {selectedItem?.kind === "spread" && selectedItem.split_x !== null ? (
              <SpineEditor projectId={projectId} item={selectedItem} onChange={setSpine} />
            ) : (
              selectedItem && <ScanImage projectId={projectId} item={selectedItem} height={isMobile ? 420 : 700} />
            )}
          </Box>
          <Text size="xs" c="dimmed">
            {selectedItem?.kind} · score {selectedItem?.score?.toFixed(2) ?? "–"}
            {selectedItem?.kind === "spread" ? " · drag the top/bottom handles for a tilted spine, or tap elsewhere to snap it straight" : ""}
          </Text>
          <Group gap="xs" wrap="wrap">
            <Button size="xs" onClick={approveSelectedRow}>
              Approve (A)
            </Button>
            <Button variant="default" size="xs" onClick={() => rotate(-90)} loading={rotating}>
              ⟲ Rotate
            </Button>
            <Button variant="default" size="xs" onClick={() => rotate(90)} loading={rotating}>
              ⟳ Rotate
            </Button>
            {selectedItem?.kind === "spread" ? (
              <Button variant="default" size="xs" onClick={markNotASpread}>
                This isn't actually a spread
              </Button>
            ) : (
              <Button variant="default" size="xs" onClick={markIsASpread}>
                Actually this is a spread
              </Button>
            )}
          </Group>
          {selectedItem?.kind === "spread" ? (
            // A spread's Pages don't exist until approval -- defer-left/
            // defer-right ride along on the next Approve click instead of
            // acting immediately, unlike a single's toggle below.
            <Group gap="xs">
              <Text size="xs" c="dimmed">
                Defer from transcription (cover/doodle, shown as an image only):
              </Text>
              <Button
                variant={deferLeft ? "filled" : "default"}
                color="orange"
                size="xs"
                onClick={() => setDeferLeft((v) => !v)}
              >
                Left {deferLeft ? "✓" : ""}
              </Button>
              <Button
                variant={deferRight ? "filled" : "default"}
                color="orange"
                size="xs"
                onClick={() => setDeferRight((v) => !v)}
              >
                Right {deferRight ? "✓" : ""}
              </Button>
            </Group>
          ) : (
            // Deferring leaves the queue entirely (see toggleDeferSingle /
            // the backend's defer endpoint), so a deferred single is never
            // actually seen here again -- this is only ever the "not yet
            // deferred" state in practice. Managing an already-deferred
            // page (undoing it, toggling its export image) lives on the
            // Deferred Pages screen instead.
            selectedItem?.page_id && (
              <Button variant="default" color="orange" size="xs" onClick={deferSingle}>
                Defer from transcription (cover/doodle)
              </Button>
            )
          )}
        </Stack>
      </Modal>

      <Modal opened={skewConfirmItem !== null} onClose={() => setSkewConfirmItem(null)} title="Very skewed split line" size="sm">
        <Stack gap="sm">
          <Text size="sm">
            {skewConfirmItem?.filename}'s split line is tilted more than {Math.round(EXTREME_SKEW_FRACTION * 100)}% of the
            image's width between its top and bottom -- that usually means a handle got dragged by mistake rather than a
            deliberately corrected photo. Approve it anyway?
          </Text>
          <Group gap="xs" justify="flex-end">
            <Button variant="default" size="xs" onClick={() => setSkewConfirmItem(null)}>
              Cancel, let me fix it
            </Button>
            <Button
              color="red"
              size="xs"
              onClick={() => {
                if (skewConfirmItem) doApprove(skewConfirmItem);
                setSkewConfirmItem(null);
              }}
            >
              Approve anyway
            </Button>
          </Group>
        </Stack>
      </Modal>
    </Stack>
  );
}
