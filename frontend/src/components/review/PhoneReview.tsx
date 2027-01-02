import { ActionIcon, Badge, Box, Button, Divider, Drawer, Group, Modal, Stack, Switch, Text, Textarea } from "@mantine/core";
import { memo, ReactNode, useEffect, useMemo, useRef, useState } from "react";
import type { DateCandidate, DateMarker, PageNeighbor, PageNeighbors, ReviewFlag, ReviewLine } from "../../api/client";
import { DateChoices, dateChipLook } from "./DateChoices";
import EmptyPageNote from "./EmptyPageNote";
import { useBackCloses } from "../../hooks/useBackCloses";
import { clickedCharIndex } from "../../utils/caret";
import { FlagChoices, flagGroupColor, flagShowsStruck, LanguageSelect } from "./FlagChoices";
import { PageBand } from "./PageBand";
import WholePage from "./WholePage";
import { groupKey } from "../../utils/flagLayout";
import { pageNumber } from "../../utils/pageNumber";

/** The review screen switches to this layout below this width -- the
 * width the rest of the app (Mantine's "sm") treats as a phone. */
export const PHONE_QUERY = "(max-width: 48em)";

// How much of the page picture a line's strip shows, in line spacings. A
// line's saved position is the top of a band one spacing tall centred on
// its writing (pages_review.py); the strip adds a fifth of a spacing
// above and below, so tall letters and tails aren't cut off.
// (Neighbouring strips overlapping a little is fine.)
export const STRIP_ABOVE = 0.2;
export const STRIP_BELOW = 1.2;
// How much bigger a line's handwriting is shown when tapped.
export const ZOOM = 2.5;

export type LineLayout = { segments: { text: string; group: ReviewFlag[] | null }[]; unlocated: ReviewFlag[][] };

/** Where a line's strip sits on the page picture, in the picture's own
 * pixels: `top` and `height` of the band, cut the full width of the
 * page. */
export function stripBand(y: number, pitch: number) {
  // To a hundredth of a pixel, so the CSS made from it stays readable.
  const r = (v: number) => Math.round(v * 100) / 100;
  return { top: r(y - STRIP_ABOVE * pitch), height: r((STRIP_ABOVE + STRIP_BELOW) * pitch) };
}

/** Where to scroll a zoomed line so its first open flag (or with
 * `openOnly` false, its first flag) is in the middle of the screen: 0,
 * its left end, when it has none with a box. */
export function zoomScrollFor(flags: ReviewFlag[], pageWidth: number, viewWidth: number, zoom = ZOOM, openOnly = true): number {
  const flag = flags.find((f) => (!openOnly || f.status === "open") && f.bbox) ?? null;
  if (!flag?.bbox || pageWidth <= 0) return 0;
  const middle = (flag.bbox.x0 + flag.bbox.x1) / 2 / pageWidth;
  return Math.max(0, middle * viewWidth * zoom - viewWidth / 2);
}

/** One line's strip of the page picture (100% of the screen's width, or
 * ZOOM times that inside a sideways scroller). */
function LineStrip({ y, pitch, zoom = 1, lineN, ...rest }: {
  imageUrl: string;
  natural: { w: number; h: number };
  y: number;
  pitch: number;
  flags: ReviewFlag[];
  activeFlagId: string | null;
  zoom?: number;
  lineN: number;
}) {
  return (
    <PageBand {...rest} band={stripBand(y, pitch)} zoom={zoom} testId={`strip-${lineN}${zoom > 1 ? "-zoomed" : ""}`} boxTestId="strip-box" />
  );
}

/** A flagged word in a typed line, colored as on the computer. Tapping it
 * opens its choices. */
function FlagWord({ group, label, isOpen, onTap }: { group: ReviewFlag[]; label: ReactNode; isOpen: boolean; onTap: () => void }) {
  const color = flagGroupColor(group, isOpen);
  const struck = flagShowsStruck(group);
  return (
    <Text
      span
      inherit
      onClick={(e) => {
        e.stopPropagation();
        onTap();
      }}
      style={{
        cursor: "pointer",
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


/** One flag group where it shows on the page: its line (null for one
 * that matches no line, shown at the top) and the words it's on there
 * (absent when they can't be found in the line). */
export type PlacedGroup = { key: string; group: ReviewFlag[]; lineN: number | null; lineText?: string };

/** Every flag group in reading order: the ones that match no line (shown
 * at the top) first, then line by line, each line's in the order they
 * appear, then any of its own that can't be found in it. */
export function flagGroupsInOrder(lines: ReviewLine[], lineLayout: Map<number, LineLayout>, orphanFlags: ReviewFlag[][]): PlacedGroup[] {
  const placed: PlacedGroup[] = orphanFlags.map((group) => ({ key: groupKey(group), group, lineN: null }));
  for (const line of lines) {
    const layout = lineLayout.get(line.n);
    if (!layout) continue;
    for (const seg of layout.segments) {
      if (seg.group) placed.push({ key: groupKey(seg.group), group: seg.group, lineN: line.n, lineText: seg.text });
    }
    for (const group of layout.unlocated) placed.push({ key: groupKey(group), group, lineN: line.n });
  }
  return placed;
}

export const isOpenGroup = (placed: PlacedGroup) => placed.group.some((f) => f.status === "open");

/** The next (or previous) group still waiting for a decision after the
 * one with `fromKey`, going round past the end; the first (or last) when
 * `fromKey` is null or not there. Groups in `skip` don't count. */
export function stepThroughOpen(placed: PlacedGroup[], fromKey: string | null, direction: 1 | -1, skip: Set<string> = new Set()): PlacedGroup | null {
  const open = (g: PlacedGroup) => isOpenGroup(g) && !skip.has(g.key);
  const at = placed.findIndex((g) => g.key === fromKey);
  const n = placed.length;
  for (let step = 1; step <= n; step++) {
    const i = at === -1 ? (direction === 1 ? step - 1 : n - step) : (at + direction * step + n * n) % n;
    if (open(placed[i])) return placed[i];
  }
  return null;
}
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
 * a paragraph, and its date chip if it has a date. Tapping its words
 * (not a flagged one) starts editing it there. */
function TypedLine({
  line,
  layout,
  activeFlagId,
  marker,
  candidate,
  onTapFlag,
  onTapText,
  onTapDate,
}: {
  line: ReviewLine;
  layout: LineLayout | undefined;
  activeFlagId: string | null;
  marker: DateMarker | null;
  candidate: DateCandidate | null;
  onTapFlag: (key: string) => void;
  onTapText?: (e: React.MouseEvent<HTMLElement>) => void;
  onTapDate?: () => void;
}) {
  const date = marker || candidate ? dateChipLook(marker, candidate) : null;
  return (
    <Text component="div" style={TEXT_STYLE} data-testid={`typed-${line.n}`}>
      {line.new_paragraph && (
        <Text span inherit c="blue" title="Starts a new paragraph">
          ¶{" "}
        </Text>
      )}
      {/* Only the line's own words, so a tap maps to a place in its text. */}
      <span onClick={onTapText} style={{ cursor: onTapText ? "text" : undefined }} data-testid={`words-${line.n}`}>
      {layout
        ? layout.segments.map((seg, i) =>
            seg.group ? (
              <FlagWord
                key={groupKey(seg.group)}
                group={seg.group}
                label={seg.text}
                isOpen={activeFlagId === groupKey(seg.group)}
                onTap={() => onTapFlag(groupKey(seg.group!))}
              />
            ) : (
              <span key={i}>{seg.text}</span>
            )
          )
        : line.text}
      </span>
      {layout?.unlocated
        .filter((group) => group.some((f) => f.status === "open"))
        .map((group) => (
          <FlagWord
            key={groupKey(group)}
            group={group}
            label={unlocatedLabel(group)}
            isOpen={activeFlagId === groupKey(group)}
            onTap={() => onTapFlag(groupKey(group))}
          />
        ))}
      {date && (
        <Badge
          ml={6}
          size="sm"
          variant={date.variant}
          color={date.color}
          style={{ verticalAlign: "middle", cursor: onTapDate ? "pointer" : undefined }}
          onClick={onTapDate}
          data-testid={`date-chip-${line.n}`}
        >
          📅 {date.label}
        </Badge>
      )}
    </Text>
  );
}

/** Editing one line on a phone: a box that wraps (lines wrap on a phone),
 * with the cursor where the line was tapped, the handwriting staying in
 * view above it. Typing goes to `liveEditTextRef` only, as on the
 * computer; Done, the keyboard's Enter, or leaving the box saves it --
 * except while a language is being picked for some of its words. */
function LineEditor({
  line,
  cursorAt,
  liveEditTextRef,
  langTagText,
  onCommit,
  onStartLangTag,
  onSelectLangTag,
  onCancelLangTag,
}: {
  line: ReviewLine;
  cursorAt: number | null;
  liveEditTextRef: React.MutableRefObject<string | null>;
  langTagText: string | null;
  onCommit: () => void;
  onStartLangTag: (text: string) => void;
  onSelectLangTag: (text: string, code: string) => void;
  onCancelLangTag: () => void;
}) {
  const boxRef = useRef<HTMLTextAreaElement>(null);
  const selectionRef = useRef<[number, number]>([0, 0]);
  const [needsSelection, setNeedsSelection] = useState(false);
  useEffect(() => {
    const box = boxRef.current;
    if (!box) return;
    // The line to the top of the screen first, so the keyboard coming up
    // doesn't cover it; then the cursor where it was tapped.
    box.closest("[data-phone-line]")?.scrollIntoView({ block: "start" });
    box.focus({ preventScroll: true });
    const at = cursorAt ?? box.value.length;
    box.setSelectionRange(at, at);
  }, []); // eslint-disable-line react-hooks/exhaustive-deps

  // A button pressed while typing mustn't take the focus from the box
  // (that would save the line, and lose the selected words).
  const keepFocus = (e: React.MouseEvent) => {
    e.preventDefault();
    const box = boxRef.current;
    if (box) selectionRef.current = [box.selectionStart, box.selectionEnd];
  };
  return (
    <Stack gap={6} data-testid={`editor-${line.n}`}>
      <Textarea
        ref={boxRef}
        autosize
        minRows={1}
        defaultValue={line.text}
        enterKeyHint="done"
        aria-label={`Line ${line.n}`}
        onChange={(e) => {
          liveEditTextRef.current = e.currentTarget.value;
        }}
        onKeyDown={(e) => {
          if (e.key !== "Enter") return;
          e.preventDefault();
          onCommit();
        }}
        onBlur={() => {
          if (langTagText !== null) return;
          onCommit();
        }}
        styles={{ input: { fontFamily: "monospace", fontSize: 16, lineHeight: 1.45 } }}
      />
      {langTagText !== null ? (
        <Group gap="xs" align="center">
          <Text size="sm">Tag “{langTagText}” as:</Text>
          <LanguageSelect size="md" w={210} value={null} onSelect={(code) => onSelectLangTag(langTagText, code)} />
          <Button variant="subtle" color="gray" onClick={onCancelLangTag}>
            Cancel
          </Button>
        </Group>
      ) : (
        <Group gap="xs">
          <Button
            variant="default"
            onMouseDown={keepFocus}
            onClick={() => {
              const [from, to] = selectionRef.current;
              const words = (boxRef.current?.value ?? "").slice(from, to).trim();
              setNeedsSelection(!words);
              if (words) onStartLangTag(words);
            }}
          >
            🌐 Another language
          </Button>
          <Button onMouseDown={keepFocus} onClick={onCommit}>
            Done
          </Button>
        </Group>
      )}
      {needsSelection && (
        <Text size="sm" c="dimmed">
          Select the words first (press and hold on one), then tap 🌐 again.
        </Text>
      )}
    </Stack>
  );
}

const NO_FLAGS: ReviewFlag[] = [];
const NOTHING = () => undefined;

/** The page's flags line by line. A line's list stays the same array from
 * render to render while its flags do (deciding a flag gives only its own
 * line a new list), so lines whose flags didn't change aren't drawn again
 * (see PhoneLine). */
function useFlagsByLine(flags: ReviewFlag[]): Map<number, ReviewFlag[]> {
  const before = useRef<Map<number, ReviewFlag[]>>(new Map());
  return useMemo(() => {
    const byLine = new Map<number, ReviewFlag[]>();
    for (const f of flags) {
      const list = byLine.get(f.line);
      if (list) list.push(f);
      else byLine.set(f.line, [f]);
    }
    for (const [n, list] of byLine) {
      const was = before.current.get(n);
      if (was && was.length === list.length && was.every((f, i) => f === list[i])) byLine.set(n, was);
    }
    before.current = byLine;
    return byLine;
  }, [flags]);
}

/** What a line's row calls. Made once (see PhoneLine). */
type LineHandlers = {
  onTapFlag: (key: string) => void;
  onStartEdit: (n: number, lineText: string, e: React.MouseEvent<HTMLElement>) => void;
  onCommitEdit: (n: number) => void;
  onStartLangTag: (n: number, text: string) => void;
  onSelectLangTag: (n: number, text: string, code: string) => void;
  onCancelLangTag: () => void;
  onOpenMenu: (n: number) => void;
  onZoom: (n: number) => void;
};

/** One line of the page: its handwriting (tapped, it's zoomed into), and
 * under it its typed words and menu, or the box it's being typed in.
 *
 * Memoized, as the computer's line rows are (ReviewLine's Line). Measured
 * 2027-01-02 with the CPU slowed to a phone's: tapping a flagged word drew
 * all 28 lines of a page again, about 650 pieces, most of the wait for
 * its choices. So every prop is about this line alone (`activeKey` is
 * null unless the flag being decided is on it) or the same from render to
 * render (`handlers`, the refs, the page's picture), and a tap draws only
 * the lines it changes. TranscriptionReview.phone.test.tsx fails if it
 * draws any other. */
const PhoneLine = memo(function PhoneLine({
  line,
  layout,
  lineFlags,
  activeKey,
  marker,
  candidate,
  isEditing,
  langTagText,
  flash,
  imageUrl,
  natural,
  pitch,
  cursorAtRef,
  liveEditTextRef,
  handlers,
}: {
  line: ReviewLine;
  layout: LineLayout | undefined;
  lineFlags: ReviewFlag[];
  activeKey: string | null;
  marker: DateMarker | null;
  candidate: DateCandidate | null;
  isEditing: boolean;
  langTagText: string | null;
  flash: boolean;
  imageUrl: string;
  natural: { w: number; h: number } | null;
  pitch: number | null;
  cursorAtRef: React.MutableRefObject<number | null>;
  liveEditTextRef: React.MutableRefObject<string | null>;
  handlers: LineHandlers;
}) {
  return (
    // The scroll margin keeps a line scrolled to clear of the bars at the top.
    <Box
      data-testid={`phone-line-${line.n}`}
      data-phone-line
      data-flash={flash ? "" : undefined}
      style={{
        scrollMarginTop: 110,
        borderRadius: 4,
        transition: "background-color 600ms",
        background: flash ? "var(--mantine-color-blue-1)" : undefined,
      }}
    >
      {line.y !== null && natural && pitch ? (
        <Box onClick={() => handlers.onZoom(line.n)} style={{ cursor: "zoom-in" }} aria-label={`Zoom into line ${line.n}`}>
          <LineStrip imageUrl={imageUrl} natural={natural} y={line.y} pitch={pitch} flags={lineFlags} activeFlagId={activeKey} lineN={line.n} />
        </Box>
      ) : null}
      {isEditing ? (
        <LineEditor
          line={line}
          cursorAt={cursorAtRef.current}
          liveEditTextRef={liveEditTextRef}
          langTagText={langTagText}
          onCommit={() => handlers.onCommitEdit(line.n)}
          onStartLangTag={(text) => handlers.onStartLangTag(line.n, text)}
          onSelectLangTag={(text, code) => handlers.onSelectLangTag(line.n, text, code)}
          onCancelLangTag={handlers.onCancelLangTag}
        />
      ) : (
        <Group wrap="nowrap" align="flex-start" gap={4}>
          <Box style={{ flex: 1, minWidth: 0 }}>
            <TypedLine
              line={line}
              layout={layout}
              activeFlagId={activeKey}
              marker={marker}
              candidate={candidate}
              onTapFlag={handlers.onTapFlag}
              onTapText={(e) => handlers.onStartEdit(line.n, line.text, e)}
              onTapDate={() => handlers.onOpenMenu(line.n)}
            />
          </Box>
          <ActionIcon variant="subtle" color="gray" size="lg" aria-label={`More for line ${line.n}`} onClick={() => handlers.onOpenMenu(line.n)}>
            ⋯
          </ActionIcon>
        </Group>
      )}
    </Box>
  );
});

/** The end of the page before, or the start of the page after: there for
 * context, not part of this page. */
function Neighbor({ neighbor, where }: { neighbor: PageNeighbor | null | undefined; where: "before" | "after" }) {
  if (!neighbor || neighbor.source === "none" || !neighbor.text) return null;
  const words = where === "before" ? `${neighbor.cut ? "…" : ""}${neighbor.text}` : `${neighbor.text}${neighbor.cut ? "…" : ""}`;
  const note = neighbor.source === "transcribed" ? " (not reviewed yet)" : neighbor.source === "ocr" ? " (a rough reading, not transcribed yet)" : "";
  return (
    <Box my="sm" data-testid={`neighbor-${where}`}>
      <Text size="xs" c="dimmed">
        {where === "before" ? "End" : "Start"} of page {pageNumber(neighbor.page_seq)}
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
  // "Journal 2 · page 6", shown at the top of the page (null: not known).
  place: string | null;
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
  // The queue drawer opening and closing: the screen fetches the queue
  // only while it's open (see TranscriptionReview's keepQueueFresh).
  onQueueOpenChange: (open: boolean) => void;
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
  // Opens a flag group's choices (its key), or closes them (null).
  onSetActiveGroup: (key: string | null) => void;
  onResolveGroup: (group: ReviewFlag[], replacement: string | null, lang?: string | null) => void;
  // Editing a line: the same state and handlers as the computer's.
  editingLineN: number | null;
  liveEditTextRef: React.MutableRefObject<string | null>;
  langTagPrompt: { lineN: number; text: string } | null;
  onStartEdit: (n: number, lineText: string, e: React.MouseEvent<HTMLElement>) => void;
  onCommitEdit: (n: number) => void;
  onStartLangTag: (n: number, text: string) => void;
  onSelectLangTag: (n: number, text: string, code: string) => void;
  onCancelLangTag: () => void;
  // A line's menu: the same handlers as the computer's line buttons and
  // date chip.
  onInsertBefore: (n: number) => void;
  // A line below `n`; null on a page with no lines gives it its first.
  onInsertAfter: (n: number | null) => void;
  onToggleNewParagraph: (n: number) => void;
  onRemoveLine: (n: number) => void;
  onConfirmDateMarker: (n: number, iso: string, rawText: string | null) => void;
  onRemoveDateMarker: (markerId: string) => void;
  onDismissCandidate: (n: number) => void;
}

const LOCKED_STYLE: React.CSSProperties = { pointerEvents: "none", opacity: 0.35, filter: "grayscale(1)" };
// The bottom sheets (a flag's choices, a line's menu) slide in and out in
// 0.15 s rather than Mantine's 0.25 s: every flag opens one, so a shorter
// slide gets its choices there sooner (chosen 2027-01-02).
export const SHEET_SLIDE = { duration: 150 };
// How long a line gone to from the whole page stays tinted.
export const FLASH_MS = 1500;

/** The review screen on a phone: each handwritten line, cut from the page
 * picture at the screen's full width, with its typed line under it, so
 * the whole page reads top to bottom and every comparison is one glance.
 * All the state and every save stay with TranscriptionReview; this only
 * draws them. */
export default function PhoneReview(props: PhoneReviewProps) {
  const { lines, flags, natural, pitch } = props;
  const [queueOpen, setQueueOpen] = useState(false);
  const { onQueueOpenChange } = props;
  useEffect(() => {
    if (!queueOpen) return;
    onQueueOpenChange(true);
    return () => onQueueOpenChange(false);
  }, [queueOpen, onQueueOpenChange]);
  const [zoomLineN, setZoomLineN] = useState<number | null>(null);
  const zoomLine = lines.find((l) => l.n === zoomLineN) ?? null;

  // A new page starts at its top, not wherever the last one was scrolled to.
  useEffect(() => {
    window.scrollTo(0, 0);
  }, [props.pageId]);

  const placed = flagGroupsInOrder(lines, props.lineLayout, props.orphanFlags);
  const openGroups = placed.filter(isOpenGroup);
  const active = placed.find((g) => g.key === props.activeFlagId) ?? null;
  const activeLine = active?.lineN != null ? lines.find((l) => l.n === active.lineN) ?? null : null;
  const openFlag = (g: PlacedGroup | null) => props.onSetActiveGroup(g ? g.key : null);
  const step = (direction: 1 | -1) => openFlag(stepThroughOpen(placed, props.activeFlagId, direction));
  // Keeps the line being decided on in view behind the choices.
  useEffect(() => {
    if (active?.lineN == null) return;
    document.querySelector(`[data-testid="phone-line-${active.lineN}"]`)?.scrollIntoView({ block: "start" });
  }, [props.activeFlagId]); // eslint-disable-line react-hooks/exhaustive-deps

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

  // The whole page, and the line tapped on it: once it has closed, that
  // line is scrolled to and tinted for a moment, so it's easy to spot.
  const [wholePageOpen, setWholePageOpen] = useState(false);
  const goToLineRef = useRef<number | null>(null);
  const [flashLineN, setFlashLineN] = useState<number | null>(null);
  useEffect(() => {
    const n = goToLineRef.current;
    if (wholePageOpen || n === null) return;
    goToLineRef.current = null;
    document.querySelector(`[data-testid="phone-line-${n}"]`)?.scrollIntoView({ block: "start" });
    setFlashLineN(n);
    const done = setTimeout(() => setFlashLineN(null), FLASH_MS);
    return () => clearTimeout(done);
  }, [wholePageOpen]);

  // Where in its text a line was tapped to start editing it.
  const cursorAtRef = useRef<number | null>(null);
  // The line whose menu (insert, paragraph, remove, date) is open.
  const [menuLineN, setMenuLineN] = useState<number | null>(null);
  const menuLine = lines.find((l) => l.n === menuLineN) ?? null;

  // What each line's row calls (see PhoneLine): made once, reaching the
  // screen's handlers of the moment through a ref, so a line is never drawn
  // again just for being handed a new function.
  const propsRef = useRef(props);
  propsRef.current = props;
  const [lineHandlers] = useState<LineHandlers>(() => ({
    onTapFlag: (key) => propsRef.current.onSetActiveGroup(key),
    onStartEdit: (n, lineText, e) => {
      cursorAtRef.current = clickedCharIndex(e, lineText);
      propsRef.current.onStartEdit(n, lineText, e);
    },
    onCommitEdit: (n) => propsRef.current.onCommitEdit(n),
    onStartLangTag: (n, text) => propsRef.current.onStartLangTag(n, text),
    onSelectLangTag: (n, text, code) => propsRef.current.onSelectLangTag(n, text, code),
    onCancelLangTag: () => propsRef.current.onCancelLangTag(),
    onOpenMenu: setMenuLineN,
    onZoom: setZoomLineN,
  }));
  const flagsByLine = useFlagsByLine(flags);
  // The lines holding the flag being decided: only they are told which it is.
  const activeIds = props.activeFlagId?.split("+") ?? [];
  const activeLineNs = new Set(flags.filter((f) => activeIds.includes(f.id)).map((f) => f.line));

  // Back (Android's gesture, an iPhone's swipe from the edge) closes
  // whichever of these is open rather than leaving the screen. Back while
  // typing finishes the line, as Done does (Android's first back only
  // puts the keyboard away); picking a language for some of its words
  // goes first.
  useBackCloses(queueOpen, () => setQueueOpen(false));
  useBackCloses(active !== null && !props.locked, () => openFlag(null));
  useBackCloses(menuLine !== null && !props.locked, () => setMenuLineN(null));
  useBackCloses(zoomLine !== null, () => setZoomLineN(null));
  useBackCloses(wholePageOpen, () => setWholePageOpen(false));
  useBackCloses(props.editingLineN !== null, () => {
    if (props.editingLineN !== null) props.onCommitEdit(props.editingLineN);
  });
  useBackCloses(props.langTagPrompt !== null, props.onCancelLangTag);
  const dateOf = (line: ReviewLine) => {
    const marker = props.dateMarkers.find((m) => m.line_n === line.n) ?? null;
    const candidate =
      marker || props.dismissedCandidateLines.has(line.n) ? null : props.dateCandidates.find((c) => c.line_n === line.n) ?? null;
    return { marker, candidate };
  };
  // Lines with a detected date nobody has confirmed or turned down yet.
  const openDateLines = lines.filter((line) => dateOf(line).candidate !== null);

  const zoomed = (line: ReviewLine, centerOn: ReviewFlag[], openOnly: boolean) => (
    <Box
      style={{ overflowX: "auto" }}
      data-testid="zoom-scroller"
      ref={(el: HTMLDivElement | null) => {
        if (el && natural) el.scrollLeft = zoomScrollFor(centerOn, natural.w, el.clientWidth, ZOOM, openOnly);
      }}
    >
      {strip(line, ZOOM)}
    </Box>
  );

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
        gap={6}
        py={6}
        data-testid="phone-top-bar"
        style={{ position: "sticky", top: 56, zIndex: 6, background: "var(--mantine-color-body)", borderBottom: "1px solid var(--mantine-color-gray-3)" }}
      >
        {/* The count is in the queue's own title: with it, this didn't
            fit beside Page and Pictures on a phone. */}
        <Button variant="subtle" size="compact-md" px={4} onClick={() => setQueueOpen(true)} aria-label={`Queue (${props.queue.count})`}>
          ☰ Queue
        </Button>
        <Group gap={6} wrap="nowrap">
          <Button variant="light" px={12} onClick={() => setWholePageOpen(true)} disabled={!natural}>
            Page
          </Button>
          {props.pictures}
        </Group>
      </Group>

      {/* Under the top bar, not in it: on a 360px phone it had room for
          "Jour…" only. Scrolls away with the page, as on the computer. */}
      {props.place && (
        <Text size="sm" fw={600} c="dimmed" mt={6} data-testid="page-place">
          {props.place}
        </Text>
      )}

      {props.lostBanner}

      <Box data-testid="page-content" style={{ transition: "opacity 200ms, filter 200ms", ...(props.locked ? LOCKED_STYLE : {}) }}>
        {props.originalProblem}
        {props.orphanFlags.length > 0 && (
          <Group gap="xs" my="xs">
            {props.orphanFlags.map((group) => (
              <Text key={groupKey(group)} style={TEXT_STYLE}>
                <FlagWord
                  group={group}
                  label={`⚠ (unanchored) ${Array.from(new Set(group.map((f) => f.text))).join(" / ")}`}
                  isOpen={props.activeFlagId === groupKey(group)}
                  onTap={() => props.onSetActiveGroup(groupKey(group))}
                />
              </Text>
            ))}
          </Group>
        )}
        <Neighbor neighbor={props.around?.previous} where="before" />
        {lines.length === 0 && (
          <EmptyPageNote
            howToCheck="Tap Page to check the picture."
            howToFinish="tap Mark reviewed"
            onTypeLine={() => {
              cursorAtRef.current = null; // the new line opens with the cursor at its start
              props.onInsertAfter(null);
            }}
            disabled={props.locked}
          />
        )}
        <Stack gap={12} mt="xs">
          {lines.map((line) => (
            <PhoneLine
              key={line.n}
              line={line}
              layout={props.lineLayout.get(line.n)}
              lineFlags={flagsByLine.get(line.n) ?? NO_FLAGS}
              activeKey={activeLineNs.has(line.n) ? props.activeFlagId : null}
              {...dateOf(line)}
              isEditing={props.editingLineN === line.n}
              langTagText={props.langTagPrompt?.lineN === line.n ? props.langTagPrompt.text : null}
              flash={flashLineN === line.n}
              imageUrl={props.imageUrl}
              natural={natural}
              pitch={pitch}
              cursorAtRef={cursorAtRef}
              liveEditTextRef={props.liveEditTextRef}
              handlers={lineHandlers}
            />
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
        {/* Wraps on the narrowest phones rather than cut a button off. */}
        <Group justify="space-between" gap="xs" style={{ rowGap: 6 }}>
          {openGroups.length > 0 ? (
            <Group gap={4} wrap="nowrap">
              <Button variant="default" px={10} onClick={() => step(-1)} aria-label="Previous flag" disabled={props.locked}>
                ◀
              </Button>
              <Button variant="default" px={10} onClick={() => openFlag(active && isOpenGroup(active) ? active : openGroups[0])} disabled={props.locked}>
                {openGroups.length} flag{openGroups.length === 1 ? "" : "s"}
              </Button>
              <Button variant="default" px={10} onClick={() => step(1)} aria-label="Next flag" disabled={props.locked}>
                ▶
              </Button>
            </Group>
          ) : (
            props.saveStatus
          )}
          {/* Shorter than the computer's "Save & mark reviewed", to fit a
              360-pixel-wide phone beside the flags' arrows; edits save as
              they're made, so marking it reviewed is what's left to do. */}
          <Button onClick={props.onSave} disabled={!props.canMarkReviewed || props.locked} style={{ flexShrink: 0 }}>
            Mark reviewed
          </Button>
        </Group>
        {openGroups.length > 0 && <Box mt={4}>{props.saveStatus}</Box>}
        {props.locked ? (
          <Text size="xs" c="dimmed" mt={4}>
            This page is read-only in this window
          </Text>
        ) : stillOpen.length > 0 ? (
          <Group gap={4} mt={4}>
            <Text size="xs" c="dimmed">
              Still open: {stillOpen.join(", ")}
            </Text>
            {openDateLines.length > 0 && (
              <Button size="compact-xs" variant="light" onClick={() => setMenuLineN(openDateLines[0].n)}>
                Go to the date
              </Button>
            )}
          </Group>
        ) : null}
      </Box>

      <Drawer
        opened={queueOpen}
        onClose={() => setQueueOpen(false)}
        position="left"
        size="85%"
        title={`Queue (${props.queue.count})`}
        // A column the screen's height, the list scrolling in the rest of
        // it below the title (it draws only the rows in view).
        styles={{
          content: { display: "flex", flexDirection: "column" },
          body: { flex: 1, minHeight: 0, display: "flex", flexDirection: "column" },
        }}
      >
        {props.queue.reservedByOthers > 0 && (
          <Text size="xs" c="dimmed" mb="xs">
            {props.queue.reservedByOthers} page{props.queue.reservedByOthers === 1 ? "" : "s"} reserved by other reviewers
          </Text>
        )}
        {/* Picking a page opens it (the list's own click) and closes this. */}
        <div onClick={() => setQueueOpen(false)} style={{ flex: 1, minHeight: 0, display: "flex", flexDirection: "column" }}>
          {props.queue.list}
        </div>
      </Drawer>

      <Drawer
        opened={active !== null && !props.locked}
        onClose={() => openFlag(null)}
        position="bottom"
        // As tall as the choices, so the page stays in view above them.
        styles={{ content: { height: "auto", maxHeight: "85dvh" } }}
        transitionProps={SHEET_SLIDE}
        trapFocus={false}
        title={active ? (active.lineN === null || !activeLine ? "Not in any line" : `Line ${active.lineN}`) : ""}
        data-testid="flag-sheet"
      >
        {active && (
          <Stack gap="sm" data-testid="flag-sheet-body">
            {activeLine && activeLine.y !== null && natural && pitch && zoomed(activeLine, active.group, false)}
            <FlagChoices
              key={active.key}
              flags={active.group}
              lineText={active.lineText}
              isOpen
              // A choice closes these (resolving clears the open flag) and
              // leaves the page where it was. It used to jump on to the
              // next flag, scrolling to its line, which was disorienting;
              // ◀ ▶ go there when wanted.
              onResolve={(replacement, lang) => props.onResolveGroup(active.group, replacement, lang)}
              size="md"
              w="100%"
              shortcutHint={false}
            />
            <Group justify="space-between" wrap="nowrap">
              <Button variant="default" onClick={() => step(-1)}>
                ◀ Previous
              </Button>
              <Text size="sm" c="dimmed">
                {isOpenGroup(active) ? `${openGroups.findIndex((g) => g.key === active.key) + 1} of ${openGroups.length}` : "Already decided"}
              </Text>
              <Button variant="default" onClick={() => step(1)}>
                Next ▶
              </Button>
            </Group>
          </Stack>
        )}
      </Drawer>

      <Drawer
        opened={menuLine !== null && !props.locked}
        onClose={() => setMenuLineN(null)}
        position="bottom"
        styles={{ content: { height: "auto", maxHeight: "85dvh" } }}
        transitionProps={SHEET_SLIDE}
        trapFocus={false}
        title={menuLine ? `Line ${menuLine.n}` : ""}
      >
        {menuLine && (
          <Stack gap="md" data-testid="line-menu">
            <Text c="dimmed" lineClamp={2} style={TEXT_STYLE}>
              {menuLine.text || "(empty)"}
            </Text>
            <Button
              variant="default"
              onClick={() => {
                cursorAtRef.current = null; // the new line opens with the cursor at its start
                props.onInsertBefore(menuLine.n);
                setMenuLineN(null);
              }}
            >
              Insert a line above
            </Button>
            <Button
              variant="default"
              onClick={() => {
                cursorAtRef.current = null;
                props.onInsertAfter(menuLine.n);
                setMenuLineN(null);
              }}
            >
              Insert a line below
            </Button>
            <Switch
              size="md"
              label="Starts a new paragraph"
              checked={menuLine.new_paragraph}
              onChange={() => props.onToggleNewParagraph(menuLine.n)}
            />
            {menuLine.inserted && (
              <Button
                color="red"
                variant="light"
                onClick={() => {
                  props.onRemoveLine(menuLine.n);
                  setMenuLineN(null);
                }}
              >
                Remove this line
              </Button>
            )}
            <Divider label="Date" labelPosition="left" />
            <DateChoices
              key={menuLine.n}
              size="md"
              w="100%"
              marker={dateOf(menuLine).marker}
              candidate={dateOf(menuLine).candidate}
              onConfirm={(iso, rawText) => props.onConfirmDateMarker(menuLine.n, iso, rawText)}
              onRemove={() => {
                const marker = dateOf(menuLine).marker;
                if (marker) props.onRemoveDateMarker(marker.id);
              }}
              onDismiss={() => props.onDismissCandidate(menuLine.n)}
              onDone={() => setMenuLineN(null)}
            />
          </Stack>
        )}
      </Drawer>

      <Modal opened={zoomLine !== null} onClose={() => setZoomLineN(null)} title={zoomLine ? `Line ${zoomLine.n}` : ""} fullScreen>
        {zoomLine && (
          <>
            {zoomed(zoomLine, flags.filter((f) => f.line === zoomLine.n), true)}
            {/* For reading only: nothing here opens or edits anything. */}
            <Box mt="md">
              <TypedLine
                line={zoomLine}
                layout={props.lineLayout.get(zoomLine.n)}
                activeFlagId={props.activeFlagId}
                {...dateOf(zoomLine)}
                onTapFlag={NOTHING}
              />
            </Box>
          </>
        )}
      </Modal>

      {natural && (
        <WholePage
          opened={wholePageOpen}
          onClose={() => setWholePageOpen(false)}
          imageUrl={props.imageUrl}
          natural={natural}
          pitch={pitch}
          lines={lines}
          flags={flags}
          activeFlagId={props.activeFlagId}
          badge={props.modelBadge}
          onGoToLine={(n) => {
            goToLineRef.current = n;
            setWholePageOpen(false);
          }}
        />
      )}
    </Box>
  );
}
