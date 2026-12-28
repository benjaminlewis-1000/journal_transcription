import { Badge, Box, Button, Drawer, Group, Modal, Stack, Text } from "@mantine/core";
import { ReactNode, useState } from "react";
import type { DateCandidate, DateMarker, PageNeighbor, PageNeighbors, ReviewFlag, ReviewLine } from "../../api/client";
import { dateChipLook } from "./DateChoices";
import { FLAG_COLOR, flagGroupColor, flagShowsStruck } from "./FlagChoices";

/** The review screen switches to this layout below this width -- the
 * width the rest of the app (Mantine's "sm") treats as a phone. */
export const PHONE_QUERY = "(max-width: 48em)";

// How much of the page picture a line's strip shows, in line spacings:
// from a third of a spacing above where the line sits to just past where
// the next one starts, so tall letters and tails aren't cut off.
// (Neighbouring strips overlapping a little is fine.)
export const STRIP_ABOVE = 0.35;
export const STRIP_BELOW = 1.1;
// How much bigger a line's handwriting is shown when tapped.
export const ZOOM = 2.5;

type Box4 = { x0: number; y0: number; x1: number; y1: number };
export type LineLayout = { segments: { text: string; group: ReviewFlag[] | null }[]; unlocated: ReviewFlag[][] };

/** Where a line's strip sits on the page picture, in the picture's own
 * pixels: `top` and `height` of the band, cut the full width of the
 * page. */
export function stripBand(y: number, pitch: number) {
  // To a hundredth of a pixel, so the CSS made from it stays readable.
  const r = (v: number) => Math.round(v * 100) / 100;
  return { top: r(y - STRIP_ABOVE * pitch), height: r((STRIP_ABOVE + STRIP_BELOW) * pitch) };
}

/** A box on the page picture as percentages of a strip (left/width of
 * the page's width, top/height of the strip's height): the strip is
 * sized by CSS alone, so it needs no measuring and fits any screen. */
export function boxInStrip(box: Box4, band: { top: number; height: number }, pageWidth: number) {
  return {
    left: (box.x0 / pageWidth) * 100,
    top: ((box.y0 - band.top) / band.height) * 100,
    width: ((box.x1 - box.x0) / pageWidth) * 100,
    height: ((box.y1 - box.y0) / band.height) * 100,
  };
}

/** Where to scroll a zoomed line so its first open flag is in the middle
 * of the screen (0, its left end, when it has none with a box). */
export function zoomScrollFor(flags: ReviewFlag[], pageWidth: number, viewWidth: number, zoom = ZOOM): number {
  const flag = flags.find((f) => f.status === "open" && f.bbox) ?? null;
  if (!flag?.bbox || pageWidth <= 0) return 0;
  const middle = (flag.bbox.x0 + flag.bbox.x1) / 2 / pageWidth;
  return Math.max(0, middle * viewWidth * zoom - viewWidth / 2);
}

/** One line's band of the page picture, the page's full width scaled to
 * the strip's width (100%, or ZOOM times that inside a sideways scroller),
 * with each of the line's flags boxed as on the computer. */
function LineStrip({
  imageUrl,
  natural,
  y,
  pitch,
  flags,
  activeFlagId,
  zoom = 1,
  lineN,
}: {
  imageUrl: string;
  natural: { w: number; h: number };
  y: number;
  pitch: number;
  flags: ReviewFlag[];
  activeFlagId: string | null;
  zoom?: number;
  lineN: number;
}) {
  const band = stripBand(y, pitch);
  const activeIds = activeFlagId ? activeFlagId.split("+") : [];
  return (
    <Box
      pos="relative"
      data-testid={`strip-${lineN}${zoom > 1 ? "-zoomed" : ""}`}
      style={{
        width: `${zoom * 100}%`,
        aspectRatio: `${natural.w} / ${band.height}`,
        overflow: "hidden",
        borderRadius: 3,
        background: "var(--mantine-color-gray-1)",
      }}
    >
      <img
        src={imageUrl}
        alt=""
        draggable={false}
        style={{ position: "absolute", left: 0, width: "100%", top: `${(-band.top / band.height) * 100}%`, display: "block" }}
      />
      {flags.map((f) => {
        if (!f.bbox) return null;
        const at = boxInStrip(f.bbox, band, natural.w);
        const color =
          f.status !== "open"
            ? f.lang
              ? FLAG_COLOR.resolvedNonEnglish
              : FLAG_COLOR.resolved
            : activeIds.includes(f.id)
              ? FLAG_COLOR.active
              : FLAG_COLOR.open;
        return (
          <Box
            key={f.id}
            pos="absolute"
            data-testid={`strip-box-${f.id}`}
            style={{
              left: `${at.left}%`,
              top: `${at.top}%`,
              width: `${at.width}%`,
              height: `${at.height}%`,
              border: `2px ${f.bbox_approx ? "dashed" : "solid"} var(--mantine-color-${color}-6)`,
              opacity: f.bbox_approx ? 0.6 : 1,
              borderRadius: 2,
              pointerEvents: "none",
            }}
          />
        );
      })}
    </Box>
  );
}

/** A flagged word in a typed line, colored as on the computer. */
function FlagWord({ group, label, isOpen }: { group: ReviewFlag[]; label: ReactNode; isOpen: boolean }) {
  const color = flagGroupColor(group, isOpen);
  const struck = flagShowsStruck(group);
  return (
    <Text
      span
      inherit
      style={{
        backgroundColor: `var(--mantine-color-${color}-2)`,
        borderBottom: struck ? undefined : `2px solid var(--mantine-color-${color}-6)`,
        textDecoration: struck ? `line-through 2px var(--mantine-color-${color}-7)` : undefined,
        borderRadius: 2,
      }}
    >
      {label}
    </Text>
  );
}

const groupKey = (group: ReviewFlag[]) => group.map((f) => f.id).join("+");
const unlocatedLabel = (group: ReviewFlag[]) => ` ⚠ ${Array.from(new Set(group.map((f) => f.text))).join(" / ")} `;

const TEXT_STYLE: React.CSSProperties = {
  fontFamily: "monospace",
  // 16px: smaller text in a box makes an iPhone zoom the page when it's tapped.
  fontSize: 16,
  lineHeight: 1.45,
  whiteSpace: "pre-wrap",
  overflowWrap: "anywhere",
};

/** A typed line: its words, flagged ones highlighted, a ¶ where it starts
 * a paragraph, and its date chip if it has a date. */
function TypedLine({
  line,
  layout,
  activeFlagId,
  marker,
  candidate,
}: {
  line: ReviewLine;
  layout: LineLayout | undefined;
  activeFlagId: string | null;
  marker: DateMarker | null;
  candidate: DateCandidate | null;
}) {
  const date = marker || candidate ? dateChipLook(marker, candidate) : null;
  return (
    <Text component="div" style={TEXT_STYLE} data-testid={`typed-${line.n}`}>
      {line.new_paragraph && (
        <Text span inherit c="blue" title="Starts a new paragraph">
          ¶{" "}
        </Text>
      )}
      {layout
        ? layout.segments.map((seg, i) =>
            seg.group ? (
              <FlagWord key={groupKey(seg.group)} group={seg.group} label={seg.text} isOpen={activeFlagId === groupKey(seg.group)} />
            ) : (
              <span key={i}>{seg.text}</span>
            )
          )
        : line.text}
      {layout?.unlocated
        .filter((group) => group.some((f) => f.status === "open"))
        .map((group) => (
          <FlagWord key={groupKey(group)} group={group} label={unlocatedLabel(group)} isOpen={activeFlagId === groupKey(group)} />
        ))}
      {date && (
        <Badge ml={6} size="sm" variant={date.variant} color={date.color} style={{ verticalAlign: "middle" }}>
          📅 {date.label}
        </Badge>
      )}
    </Text>
  );
}

/** The end of the page before, or the start of the page after: there for
 * context, not part of this page. */
function Neighbor({ neighbor, where }: { neighbor: PageNeighbor | null | undefined; where: "before" | "after" }) {
  if (!neighbor || neighbor.source === "none" || !neighbor.text) return null;
  const words = where === "before" ? `${neighbor.cut ? "…" : ""}${neighbor.text}` : `${neighbor.text}${neighbor.cut ? "…" : ""}`;
  const note = neighbor.source === "transcribed" ? " (not reviewed yet)" : neighbor.source === "ocr" ? " (a rough reading, not transcribed yet)" : "";
  return (
    <Box my="sm" data-testid={`neighbor-${where}`}>
      <Text size="xs" c="dimmed">
        {where === "before" ? "End" : "Start"} of page {neighbor.page_seq}
        {note}
      </Text>
      <Text c="dimmed" fs="italic" style={TEXT_STYLE}>
        {words}
      </Text>
    </Box>
  );
}

export interface PhoneReviewProps {
  pageId: string;
  imageUrl: string;
  // The page picture's own size, once it has loaded (see onImageLoad).
  natural: { w: number; h: number } | null;
  // The page's line spacing on the picture, in its own pixels (null when
  // too few lines have a place on it to tell).
  pitch: number | null;
  lines: ReviewLine[];
  lineLayout: Map<number, LineLayout>;
  flags: ReviewFlag[];
  activeFlagId: string | null;
  dateMarkers: DateMarker[];
  dateCandidates: DateCandidate[];
  dismissedCandidateLines: Set<number>;
  around: PageNeighbors | undefined;
  queue: { count: number; reservedByOthers: number; list: ReactNode };
  modelBadge: ReactNode;
  // Why this window can't change the page any more, if it can't.
  lostBanner: ReactNode;
  locked: boolean;
  originalProblem: ReactNode;
  orphanFlags: ReviewFlag[][];
  openFlagCount: number;
  openDateCount: number;
  canMarkReviewed: boolean;
  saveStatus: ReactNode;
  pictures: ReactNode;
  onSave: () => void;
  onImageLoad: (natural: { w: number; h: number }) => void;
  onImageError: () => void;
}

const LOCKED_STYLE: React.CSSProperties = { pointerEvents: "none", opacity: 0.35, filter: "grayscale(1)" };

/** The review screen on a phone: each handwritten line, cut from the page
 * picture at the screen's full width, with its typed line under it, so
 * the whole page reads top to bottom and every comparison is one glance.
 * All the state and every save stay with TranscriptionReview; this only
 * draws them. */
export default function PhoneReview(props: PhoneReviewProps) {
  const { lines, flags, natural, pitch } = props;
  const [queueOpen, setQueueOpen] = useState(false);
  const [zoomLineN, setZoomLineN] = useState<number | null>(null);
  const zoomLine = lines.find((l) => l.n === zoomLineN) ?? null;

  const stillOpen = [
    props.openFlagCount ? `${props.openFlagCount} flagged word${props.openFlagCount === 1 ? "" : "s"}` : null,
    props.openDateCount ? `${props.openDateCount} date${props.openDateCount === 1 ? "" : "s"}` : null,
  ].filter(Boolean);

  const strip = (line: ReviewLine, zoom = 1) =>
    line.y !== null && natural && pitch ? (
      <LineStrip
        imageUrl={props.imageUrl}
        natural={natural}
        y={line.y}
        pitch={pitch}
        flags={flags.filter((f) => f.line === line.n)}
        activeFlagId={props.activeFlagId}
        zoom={zoom}
        lineN={line.n}
      />
    ) : null;

  const typed = (line: ReviewLine) => {
    const marker = props.dateMarkers.find((m) => m.line_n === line.n) ?? null;
    const candidate =
      marker || props.dismissedCandidateLines.has(line.n) ? null : props.dateCandidates.find((c) => c.line_n === line.n) ?? null;
    return (
      <TypedLine line={line} layout={props.lineLayout.get(line.n)} activeFlagId={props.activeFlagId} marker={marker} candidate={candidate} />
    );
  };

  return (
    <Box pb={140} data-testid="phone-review">
      {/* The page's own picture, never shown: only its size is needed to
          cut the strips. Keyed by page, so a new page always loads it again. */}
      <img
        key={props.pageId}
        src={props.imageUrl}
        alt=""
        style={{ display: "none" }}
        data-testid="page-image-probe"
        onLoad={(e) => props.onImageLoad({ w: e.currentTarget.naturalWidth, h: e.currentTarget.naturalHeight })}
        onError={props.onImageError}
      />

      <Group
        justify="space-between"
        wrap="nowrap"
        gap="xs"
        py={6}
        style={{ position: "sticky", top: 56, zIndex: 6, background: "var(--mantine-color-body)", borderBottom: "1px solid var(--mantine-color-gray-3)" }}
      >
        <Button variant="subtle" size="compact-md" px={4} onClick={() => setQueueOpen(true)}>
          ☰ Queue ({props.queue.count})
        </Button>
        {props.modelBadge}
      </Group>

      {props.lostBanner}

      <Box data-testid="page-content" style={{ transition: "opacity 200ms, filter 200ms", ...(props.locked ? LOCKED_STYLE : {}) }}>
        {props.originalProblem}
        {props.orphanFlags.length > 0 && (
          <Group gap="xs" my="xs">
            {props.orphanFlags.map((group) => (
              <Text key={groupKey(group)} style={TEXT_STYLE}>
                <FlagWord group={group} label={`⚠ (unanchored) ${Array.from(new Set(group.map((f) => f.text))).join(" / ")}`} isOpen={props.activeFlagId === groupKey(group)} />
              </Text>
            ))}
          </Group>
        )}
        <Neighbor neighbor={props.around?.previous} where="before" />
        <Stack gap={12} mt="xs">
          {lines.map((line) => (
            <Box key={line.n} data-testid={`phone-line-${line.n}`}>
              {line.y !== null && natural && pitch ? (
                <Box onClick={() => setZoomLineN(line.n)} style={{ cursor: "zoom-in" }} aria-label={`Zoom into line ${line.n}`}>
                  {strip(line)}
                </Box>
              ) : null}
              {typed(line)}
            </Box>
          ))}
        </Stack>
        <Neighbor neighbor={props.around?.next} where="after" />
      </Box>

      <Box
        pos="fixed"
        left={0}
        right={0}
        bottom={0}
        px="md"
        pt={8}
        style={{
          zIndex: 7,
          background: "var(--mantine-color-body)",
          borderTop: "1px solid var(--mantine-color-gray-3)",
          paddingBottom: "calc(10px + env(safe-area-inset-bottom))",
        }}
        data-testid="phone-bottom-bar"
      >
        <Group justify="space-between" wrap="nowrap" gap="xs">
          {props.saveStatus}
          <Group gap="xs" wrap="nowrap" ml="auto">
            {props.pictures}
            <Button onClick={props.onSave} disabled={!props.canMarkReviewed || props.locked}>
              Save &amp; mark reviewed
            </Button>
          </Group>
        </Group>
        {props.locked ? (
          <Text size="xs" c="dimmed" mt={4}>
            This page is read-only in this window
          </Text>
        ) : stillOpen.length > 0 ? (
          <Text size="xs" c="dimmed" mt={4}>
            Still open: {stillOpen.join(", ")}
          </Text>
        ) : null}
      </Box>

      <Drawer opened={queueOpen} onClose={() => setQueueOpen(false)} position="left" size="85%" title={`Queue (${props.queue.count})`}>
        {props.queue.reservedByOthers > 0 && (
          <Text size="xs" c="dimmed" mb="xs">
            {props.queue.reservedByOthers} page{props.queue.reservedByOthers === 1 ? "" : "s"} reserved by other reviewers
          </Text>
        )}
        {/* Picking a page opens it (the list's own click) and closes this. */}
        <div onClick={() => setQueueOpen(false)}>{props.queue.list}</div>
      </Drawer>

      <Modal opened={zoomLine !== null} onClose={() => setZoomLineN(null)} title={zoomLine ? `Line ${zoomLine.n}` : ""} fullScreen>
        {zoomLine && (
          <>
            <Box
              style={{ overflowX: "auto" }}
              data-testid="zoom-scroller"
              ref={(el: HTMLDivElement | null) => {
                if (el && natural) {
                  el.scrollLeft = zoomScrollFor(
                    flags.filter((f) => f.line === zoomLine.n),
                    natural.w,
                    el.clientWidth
                  );
                }
              }}
            >
              {strip(zoomLine, ZOOM)}
            </Box>
            <Box mt="md">{typed(zoomLine)}</Box>
          </>
        )}
      </Modal>
    </Box>
  );
}
