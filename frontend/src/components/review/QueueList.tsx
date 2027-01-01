import { Badge, NavLink, Text } from "@mantine/core";
import { useVirtualizer } from "@tanstack/react-virtual";
import { CSSProperties, memo, useRef } from "react";
import { pageNumber } from "../../utils/pageNumber";

// The review queue, as a list to pick a page from: the computer's side
// panel, the phone's queue drawer, and the phone's screen while its first
// page loads. Only the rows in view (and a few either side) are drawn,
// however long the queue: drawing all of them was measured at 5 s on the
// computer and 8 s on a phone for a queue of 1,492 pages, and on the
// computer it was redrawn on every click (a flag took 1.3 s to open).

export type QueueItem = {
  page_id: string;
  open_flags: number;
  model: string | null;
  leased_by?: string | null;
  leased_by_name?: string | null;
  // Leased by this very window (see REVIEW_WINDOW_ID).
  leased_here?: boolean;
  // Which journal and page (see placeLabel).
  notebook_label?: string;
  seq?: number;
};

/** "Journal 2 · page 7": where a page is, its seq counted from 1 (see
 * pageNumber). Null when unknown. */
export function placeLabel(notebookLabel: string | undefined, seq: number | undefined): string | null {
  return notebookLabel !== undefined && seq !== undefined ? `${notebookLabel} · page ${pageNumber(seq)}` : null;
}

// Matched by substring, not exact model id -- family names stay stable
// across dated model revisions (claude-haiku-5-5, claude-haiku-4-6, ...)
// even though the exact id this app defaults to will keep changing.
// Haiku gets the most visually distinct color on purpose: it's the
// fastest/cheapest tier and needs the most scrutiny on review.
const MODEL_FAMILY_COLOR: [RegExp, string][] = [
  [/haiku/i, "red"],
  [/sonnet/i, "blue"],
  [/opus/i, "grape"],
];

export function modelColor(model: string | null | undefined): string {
  if (!model) return "gray";
  return MODEL_FAMILY_COLOR.find(([pattern]) => pattern.test(model))?.[1] ?? "gray";
}

// A row's height before it's been measured (where the page is, over its id
// and model name).
export const ROW_ESTIMATE = 58;
// Rows drawn beyond each end of the view, so a quick scroll doesn't show
// blank space first.
export const OVERSCAN = 8;
// Space between rows.
const GAP = 2;

/** One page in the queue. "Reserved" means leased by someone else (greyed
 * out, can't be opened). A page open in one of this reviewer's other
 * windows isn't greyed out: picking it moves it here. */
const QueueRow = memo(function QueueRow({
  item,
  isCurrent,
  myUserId,
  onOpen,
}: {
  item: QueueItem;
  isCurrent: boolean;
  myUserId: string | null;
  onOpen: (pageId: string) => void;
}) {
  const reserved = !!item.leased_by && item.leased_by !== myUserId;
  const inOtherWindow = !!item.leased_by && item.leased_by === myUserId && !item.leased_here && !isCurrent;
  const place = placeLabel(item.notebook_label, item.seq);
  const status = reserved ? `Reserved by ${item.leased_by_name}` : inOtherWindow ? "Open in your other window" : null;
  // userSelect: "text" overrides NavLink's default (non-selectable, so a
  // drag-to-copy just reads as a click) -- the id is referenced elsewhere
  // (bug reports, this chat), so it needs to be copyable, not just
  // clickable.
  const id = (
    <Text span inherit style={{ userSelect: "text" }} onMouseDown={(e) => e.stopPropagation()}>
      {item.page_id.slice(0, 8)}
    </Text>
  );
  return (
    <NavLink
      // Where the page is, with its id and model under it (or who has it).
      // The model without "claude-": with it, the line didn't fit the
      // computer's 220px queue and every row took two lines more.
      label={place ?? id}
      description={
        place && !status ? (
          <>
            {id}
            {item.model ? ` · ${item.model.replace(/^claude-/, "")}` : ""}
          </>
        ) : (
          status ?? item.model ?? undefined
        )
      }
      noWrap={!!place && !status}
      style={{
        borderLeft: `3px solid var(--mantine-color-${modelColor(item.model)}-6)`,
        opacity: reserved ? 0.5 : 1,
      }}
      disabled={reserved}
      rightSection={
        <Badge size="sm" color="yellow" variant="light">
          {item.open_flags}
        </Badge>
      }
      active={isCurrent}
      // Not even when clicked past its look (it can't be opened anyway).
      onClick={reserved ? undefined : () => onOpen(item.page_id)}
    />
  );
});

/** The queue, scrolling inside its own box: give it a height (or flex: 1
 * in a column of a known height) through `style`. */
export const QueueList = memo(function QueueList({
  items,
  currentPageId,
  myUserId,
  onOpen,
  style,
}: {
  items: QueueItem[];
  currentPageId: string | null;
  myUserId: string | null;
  // Stays the same from render to render, or every row is drawn again.
  onOpen: (pageId: string) => void;
  style?: CSSProperties;
}) {
  const scrollerRef = useRef<HTMLDivElement>(null);
  const rows = useVirtualizer({
    count: items.length,
    getScrollElement: () => scrollerRef.current,
    estimateSize: () => ROW_ESTIMATE + GAP,
    getItemKey: (index) => items[index].page_id,
    overscan: OVERSCAN,
  });
  return (
    <div ref={scrollerRef} data-testid="queue-list" style={{ overflowY: "auto", overscrollBehavior: "contain", ...style }}>
      <div style={{ height: rows.getTotalSize(), position: "relative" }}>
        {rows.getVirtualItems().map((row) => {
          const item = items[row.index];
          return (
            <div
              key={row.key}
              data-index={row.index}
              ref={rows.measureElement}
              style={{ position: "absolute", top: 0, left: 0, width: "100%", paddingBottom: GAP, transform: `translateY(${row.start}px)` }}
            >
              <QueueRow item={item} isCurrent={item.page_id === currentPageId} myUserId={myUserId} onOpen={onOpen} />
            </div>
          );
        })}
      </div>
    </div>
  );
});
