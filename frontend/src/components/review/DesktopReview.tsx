import { Badge, Box, Button, Group, ScrollArea, Stack, Text, Title, Tooltip } from "@mantine/core";
import type { Dispatch, MutableRefObject, ReactNode, RefObject, SetStateAction } from "react";
import type { DateCandidate, DateMarker, PageNeighbors, ReviewFlag, ReviewLine, ReviewPage } from "../../api/client";
import type { useLineEdits } from "../../hooks/review/useLineEdits";
import { groupKey, LineLayout } from "../../utils/flagLayout";
import type { SaveStatus } from "../../utils/pageTextSaver";
import { OriginalProblemAlert } from "../OriginalProblemAlert";
import { flagBoxStyle } from "./FlagChoices";
import EmptyPageNote from "./EmptyPageNote";
import NeighborLine from "./NeighborLine";
import { modelColor, placeLabel, QueueItem } from "./QueueList";
import { FlagPopover, Line } from "./ReviewLine";

// The review screen's computer layout: the queue rail, the page picture
// beside its lines, and the floating save bar. PhoneReview is the phone's.
// Both draw the same state, saves and locks, all kept by
// pages/TranscriptionReview.tsx; this one moved out of it unchanged
// (audit #50).

// The floating save bar's distance from the window's bottom right corner.
export const SAVE_BAR_INSET = 18;

// A page this window can't change any more (see LostPage): the whole
// page area -- scan, text, flags -- goes grey and faint, so an inactive
// window is obvious at a glance, not just from the banner. Still there to
// read (and copy, via "Copy my version"), but nothing on it is clickable.
const LOCKED_STYLE: React.CSSProperties = { pointerEvents: "none", opacity: 0.35, filter: "grayscale(1)" };

type Size = { w: number; h: number };
type LineEdits = ReturnType<typeof useLineEdits>;

export type DesktopReviewProps = {
  // The queue rail
  queue: QueueItem[];
  reservedByOthers: QueueItem[];
  queueList: ReactNode;
  // The page on screen
  projectId: string;
  current: ReviewPage | null;
  lines: ReviewLine[];
  flags: ReviewFlag[];
  lineLayout: Map<number, LineLayout>;
  dateMarkers: DateMarker[];
  dateCandidates: DateCandidate[];
  dismissedCandidateLines: Set<number>;
  around: PageNeighbors | undefined;
  orphanFlags: ReviewFlag[][];
  openFlags: ReviewFlag[];
  unaddressedDateCandidates: DateCandidate[];
  canMarkReviewed: boolean;
  pageLost: boolean;
  lostBanner: ReactNode;
  // What's being done on it (see useLineEdits)
  activeFlagId: string | null;
  setActiveFlagId: Dispatch<SetStateAction<string | null>>;
  editingLineN: number | null;
  langTagPrompt: { lineN: number; text: string } | null;
  editingInputRef: RefObject<HTMLInputElement>;
  liveEditTextRef: MutableRefObject<string | null>;
  resolveFlagGroup: LineEdits["resolveFlagGroup"];
  startEditingLine: LineEdits["startEditingLine"];
  commitLineEdit: LineEdits["commitLineEdit"];
  startLangTag: LineEdits["startLangTag"];
  selectLangTag: LineEdits["selectLangTag"];
  insertLineBefore: LineEdits["insertLineBefore"];
  insertLineAfter: LineEdits["insertLineAfter"];
  toggleNewParagraph: LineEdits["toggleNewParagraph"];
  removeLine: LineEdits["removeLine"];
  confirmDateMarker: LineEdits["confirmDateMarker"];
  removeDateMarker: LineEdits["removeDateMarker"];
  dismissCandidate: LineEdits["dismissCandidate"];
  // The page picture and the line spacing
  imgRef: RefObject<HTMLImageElement>;
  imgFailedFor: string | null;
  setImgFailedFor: Dispatch<SetStateAction<string | null>>;
  setImgNaturalSize: Dispatch<SetStateAction<Size | null>>;
  setImgRenderedSize: Dispatch<SetStateAction<Size | null>>;
  imgRenderedSize: Size | null;
  scale: number | null;
  scaleX: number | null;
  fontSizePx: number;
  pitch: number;
  placement: { shift: number; before: number | null; after: number | null };
  // The save bar
  saveBarRef: (el: HTMLDivElement | null) => void;
  saveBarHeight: number;
  saveState: { status: SaveStatus };
  saveStatus: ReactNode;
  pictures: ReactNode;
  save: () => void;
};

export default function DesktopReview({
  queue,
  reservedByOthers,
  queueList,
  projectId,
  current,
  lines,
  flags,
  lineLayout,
  dateMarkers,
  dateCandidates,
  dismissedCandidateLines,
  around,
  orphanFlags,
  openFlags,
  unaddressedDateCandidates,
  canMarkReviewed,
  pageLost,
  lostBanner,
  activeFlagId,
  setActiveFlagId,
  editingLineN,
  langTagPrompt,
  editingInputRef,
  liveEditTextRef,
  resolveFlagGroup,
  startEditingLine,
  commitLineEdit,
  startLangTag,
  selectLangTag,
  insertLineBefore,
  insertLineAfter,
  toggleNewParagraph,
  removeLine,
  confirmDateMarker,
  removeDateMarker,
  dismissCandidate,
  imgRef,
  imgFailedFor,
  setImgFailedFor,
  setImgNaturalSize,
  setImgRenderedSize,
  imgRenderedSize,
  scale,
  scaleX,
  fontSizePx,
  pitch,
  placement,
  saveBarRef,
  saveBarHeight,
  saveState,
  saveStatus,
  pictures,
  save,
}: DesktopReviewProps) {
  const lastLineN = lines.length > 0 ? Math.max(...lines.map((l) => l.n)) : null;
  const place = current ? placeLabel(current.notebook_label, current.seq) : null;
  return (
    <Group align="flex-start" gap="xl" wrap="nowrap">
      <Box
        w={220}
        // Sticks to the viewport instead of scrolling away with the page,
        // and fills all the way down to the bottom of the viewport
        // (minus the app header) instead of stopping at a fixed 600px --
        // the Title's own height comes out of this box's total via flex,
        // rather than being double-subtracted into a second guessed
        // constant (that mismatch was the ~100px dead gap at the bottom
        // of the list, confirmed live 2026-12-15).
        style={{
          flexShrink: 0,
          position: "sticky",
          top: 70,
          alignSelf: "flex-start",
          height: "calc(100vh - 86px)",
          display: "flex",
          flexDirection: "column",
        }}
        data-testid="queue-rail"
      >
        <Title order={4}>Queue ({queue.length})</Title>
        {reservedByOthers.length > 0 && (
          <Text size="xs" c="dimmed">
            {reservedByOthers.length} page{reservedByOthers.length === 1 ? "" : "s"} reserved by other reviewers
          </Text>
        )}
        {queueList}
      </Box>

      {current && (
        <Stack
          flex={1}
          gap="xs"
          data-testid="page-column"
          style={{ paddingBottom: saveBarHeight ? saveBarHeight + SAVE_BAR_INSET : undefined }}
        >
          {lostBanner}
          <Stack
            gap="xs"
            data-testid="page-content"
            style={{ transition: "opacity 200ms, filter 200ms", ...(pageLost ? LOCKED_STYLE : {}) }}
          >
          <Group gap="sm">
            {place && (
              <Text fw={600} data-testid="page-place">
                {place}
              </Text>
            )}
            {current.model && (
              <Badge size="sm" variant="light" color={modelColor(current.model)}>
                Transcribed with {current.model}
                {current.engine ? ` (${current.engine})` : ""}
              </Badge>
            )}
          </Group>
          {/* A flag whose `line` doesn't match any of the page's current
              lines (e.g. one the model raised against a header/margin
              area it never actually included as a real transcribed
              line) would otherwise never render anywhere -- invisible,
              but still an open flag blocking Save (confirmed on a real
              page: a1968365's date flag, line 0, with no line 0 in its
              own transcription at all). Surfaced here instead so it's
              always resolvable. */}
          {orphanFlags.length > 0 && (
            <Group gap="xs" wrap="wrap">
              {orphanFlags.map((group) => (
                <FlagPopover
                  key={groupKey(group)}
                  flags={group}
                  label={
                    <>
                      &nbsp;⚠&nbsp;(unanchored) {Array.from(new Set(group.map((f) => f.text))).join(" / ")}&nbsp;
                    </>
                  }
                  isOpen={activeFlagId === groupKey(group)}
                  onOpenChange={(open) => setActiveFlagId(open ? groupKey(group) : null)}
                  onResolve={(replacement, lang) => resolveFlagGroup(group, replacement, lang)}
                  fontSizePx={fontSizePx}
                />
              ))}
            </Group>
          )}
          <Group align="flex-start" gap="xl" wrap="nowrap">
          <Box
            style={{
              flex: "0 0 45%",
              borderLeft: `3px solid var(--mantine-color-${modelColor(current.model)}-6)`,
              paddingLeft: 8,
            }}
          >
            {/* A separate, unpadded positioning context from the Box above:
                an absolutely-positioned child's containing block is its
                nearest positioned ancestor's *padding box*, but the <img>
                below (normal-flow content) starts after that ancestor's own
                padding too -- so if the overlays shared that padded Box as
                their positioned ancestor, every one of them would anchor
                `paddingLeft` short of where the image itself actually
                starts. Confirmed as a real, if subtle, left/top offset on a
                real page: the dashboard's flag box and the true OCR box
                were both basically on the right word, just not flush with
                it the way they should have been. */}
            <OriginalProblemAlert page={current} imageFailed={imgFailedFor === current.page_id} />
            {placement.shift > 0 && <Box h={placement.shift} />}
            <Box pos="relative">
              <img
                ref={imgRef}
                src={`/api/projects/${projectId}/pages/${current.page_id}/image`}
                alt="scan"
                onError={() => setImgFailedFor(current.page_id)}
                // No border/radius here: a border directly on the measured
                // <img> element eats into its own rendered box without the
                // absolutely-positioned overlay accounting for it, silently
                // offsetting every flag box by the border width.
                style={{ width: "100%", display: "block" }}
                onLoad={(e) => {
                  const el = e.currentTarget;
                  setImgNaturalSize({ w: el.naturalWidth, h: el.naturalHeight });
                  setImgRenderedSize({ w: el.clientWidth, h: el.clientHeight }); // first paint; the ResizeObserver above corrects it afterward if the layout shifts
                }}
              />
              {scale !== null &&
                scaleX !== null &&
                flags.map((f) =>
                  f.bbox ? (
                    // pointerEvents stays "none" below so this overlay never
                    // blocks clicking the text underneath -- which also means
                    // a title tooltip here would never actually show.
                    <Box
                      key={f.id}
                      pos="absolute"
                      data-testid={`page-box-${f.id}`}
                      style={{
                        left: f.bbox.x0 * scaleX,
                        top: f.bbox.y0 * scale,
                        width: (f.bbox.x1 - f.bbox.x0) * scaleX,
                        height: (f.bbox.y1 - f.bbox.y0) * scale,
                        ...flagBoxStyle(f, activeFlagId),
                      }}
                    />
                  ) : null
                )}
            </Box>
          </Box>

          {/* Scrolls horizontally, not wrapping -- a line's text never
              wraps (see `whiteSpace: "nowrap"` below), so its row is
              always exactly one line tall regardless of content length,
              which is what keeps every row's position an exact multiple
              of the page's uniform line pitch. A line too long to fit
              the column's width just scrolls sideways instead of
              wrapping (or shifting any line's vertical position).
              Mantine's ScrollArea (type="always"), not plain
              `overflowX: "auto"` -- a bare CSS overflow scrollbar is an
              OS-controlled overlay on most platforms (invisible until
              you're actively scrolling, or hovering, depending on OS
              settings), which made the fact that a line could be
              scrolled at all easy to miss entirely. */}
          {/* A size container, so the empty-page box below can be as wide
              as the part of the column in view (100cqw). */}
          <ScrollArea type="always" scrollbars="x" style={{ flex: 1, containerType: "inline-size" }}>
          <Box
            pos="relative"
            style={{
              minHeight:
                imgRenderedSize || placement.after !== null
                  ? Math.max((imgRenderedSize?.h ?? 0) + placement.shift, (placement.after ?? 0) + pitch)
                  : undefined,
            }}
            data-testid="review-lines"
          >
            <NeighborLine neighbor={around?.previous} where="before" top={placement.before} fontSizePx={fontSizePx} />
            {lines.length === 0 && (
              <EmptyPageNote
                howToCheck="Check the picture on the left."
                howToFinish="click Save & mark reviewed"
                onTypeLine={() => insertLineAfter(null)}
                disabled={pageLost}
                // The column scrolls sideways for its longest line (here a
                // neighbouring page's), and a plain box took that width,
                // running its words off the edge. It keeps to the part in
                // view, and stays there when the column is scrolled.
                style={{ position: "sticky", left: 0, width: "100cqw" }}
              />
            )}
            {lines.map((line) => {
              // Exactly the scaled anchor, nothing else added -- the
              // backend already guarantees every gap between lines is
              // identical (see pages_review.py's
              // _apply_even_spacing_cadence), and this is the one place
              // that has to not disturb that: no extra margin, no
              // content-driven adjustment. A line whose text needs more
              // room than its slot just overflows past it visually
              // rather than shifting its own (or any other line's)
              // position off the uniform grid.
              const top = line.y !== null && scale !== null ? line.y * scale + placement.shift : null;
              const isEditing = editingLineN === line.n;
              const lineMarker = dateMarkers.find((m) => m.line_n === line.n) ?? null;
              const lineCandidate =
                lineMarker || dismissedCandidateLines.has(line.n) ? null : dateCandidates.find((c) => c.line_n === line.n) ?? null;
              const layout = lineLayout.get(line.n);
              // Narrowed to "null unless this line's own popover is the
              // one that's open" -- NOT the raw activeFlagId -- so that
              // opening/closing a popover only changes this prop for the
              // (at most two) lines actually involved, not for all of
              // them. See Line's own comment for why that's the whole
              // point.
              const groupKeysOnThisLine = layout
                ? [...layout.segments.flatMap((s) => (s.group ? [groupKey(s.group)] : [])), ...layout.unlocated.map(groupKey)]
                : [];
              const activeGroupKey = activeFlagId !== null && groupKeysOnThisLine.includes(activeFlagId) ? activeFlagId : null;
              const langTagText = langTagPrompt?.lineN === line.n ? langTagPrompt.text : null;

              return (
                <Line
                  key={line.n}
                  line={line}
                  layout={layout}
                  isEditing={isEditing}
                  top={top}
                  fontSizePx={fontSizePx}
                  lineMarker={lineMarker}
                  lineCandidate={lineCandidate}
                  activeGroupKey={activeGroupKey}
                  langTagText={langTagText}
                  editingInputRef={editingInputRef}
                  liveEditTextRef={liveEditTextRef}
                  onSetActiveGroup={setActiveFlagId}
                  onResolveGroup={resolveFlagGroup}
                  onStartEdit={startEditingLine}
                  onCommitEdit={commitLineEdit}
                  onStartLangTag={startLangTag}
                  onSelectLangTag={selectLangTag}
                  onInsertBefore={insertLineBefore}
                  onInsertAfter={line.n === lastLineN ? insertLineAfter : undefined}
                  onToggleNewParagraph={toggleNewParagraph}
                  onRemoveLine={removeLine}
                  onConfirmDateMarker={confirmDateMarker}
                  onRemoveDateMarker={removeDateMarker}
                  onDismissCandidate={dismissCandidate}
                />
              );
            })}
            <NeighborLine neighbor={around?.next} where="after" top={placement.after} fontSizePx={fontSizePx} />
          </Box>
          </ScrollArea>
          </Group>
          </Stack>
        </Stack>
      )}

      {(current || saveState.status === "retrying" || saveState.status === "failed") && (
        <Group
          ref={saveBarRef}
          gap="sm"
          pos="fixed"
          bottom={SAVE_BAR_INSET}
          right={SAVE_BAR_INSET}
          p={6}
          wrap="nowrap"
          data-testid="save-bar"
          // The page's own background: lines scrolling under the bar are
          // hidden behind it rather than mixed into "All changes saved".
          style={{ background: "var(--mantine-color-body)", borderRadius: "var(--mantine-radius-md)" }}
        >
          {saveStatus}
          {pictures}
          {current && (
            <Tooltip
              label={
                pageLost
                  ? "This page is read-only in this window"
                  : !canMarkReviewed
                    ? `Still open: ${openFlags.length} flagged word${openFlags.length === 1 ? "" : "s"}, ${unaddressedDateCandidates.length} date${unaddressedDateCandidates.length === 1 ? "" : "s"}`
                    : "Save & mark reviewed"
              }
              disabled={canMarkReviewed && !pageLost}
            >
              <Button onClick={save} disabled={!canMarkReviewed || pageLost}>
                Save &amp; mark reviewed
              </Button>
            </Tooltip>
          )}
        </Group>
      )}
    </Group>
  );
}
