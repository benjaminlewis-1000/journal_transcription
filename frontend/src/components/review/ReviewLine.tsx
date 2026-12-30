import { Badge, Box, Button, Group, Popover, Text, TextInput } from "@mantine/core";
import { memo, useState } from "react";
import type { DateCandidate, DateMarker, ReviewFlag, ReviewLine } from "../../api/client";
import { groupKey, LineLayout } from "../../utils/flagLayout";
import { LINE_HEIGHT_RATIO, LINE_PADDING_BLOCK } from "../../utils/lineSpacing";
import { DateChoices, dateChipLook } from "./DateChoices";
import { FlagChoices, flagGroupColor, flagShowsStruck, LanguageSelect } from "./FlagChoices";

// One line's row on the computer's review screen, with its flag popovers
// and date chip. Moved here unchanged from pages/TranscriptionReview.tsx
// (audit #50).

export function FlagPopover({
  flags,
  label,
  lineText,
  isOpen,
  onOpenChange,
  onResolve,
  fontSizePx,
}: {
  // Two or more independent flags can land on the very same word/phrase
  // (an "uncertain spelling" flag and a separate "reads awkwardly" flag,
  // say) -- grouped by their overlapping bbox (see groupOverlappingFlags),
  // so one popover shows every reason and one chosen replacement resolves
  // all of them at once, instead of the second flag being stranded
  // (unable to ever locate its own now-superseded wording) once the first
  // one's resolution changes the line.
  flags: ReviewFlag[];
  label?: React.ReactNode;
  // The text actually in the line where this group was located (which
  // can differ from any member's own `text`, see the call site) -- what
  // the edit box starts with. Absent for an unanchored group.
  lineText?: string;
  isOpen: boolean;
  onOpenChange: (open: boolean) => void;
  // null replacement = accept as-is. lang is independent of it: a code
  // tags the word as that language, null removes its tag, undefined
  // leaves the tag alone.
  onResolve: (replacement: string | null, lang?: string | null) => void;
  // Matches the ambient line text's own (dynamically-shrunk) size --
  // without this, this span renders at Mantine Text's default size
  // instead, which is taller than a shrunk line's text and inflates just
  // *that* line's rendered height, even though its position is still an
  // exact multiple of the page's uniform pitch. Confirmed as exactly what
  // was producing uneven-looking gaps that were only ever around a
  // flagged word.
  fontSizePx: number;
}) {
  const color = flagGroupColor(flags, isOpen);
  const showStruck = flagShowsStruck(flags);

  return (
    <Popover opened={isOpen} onChange={onOpenChange} withArrow shadow="md" position="bottom-start">
      <Popover.Target>
        <Text
          span
          onClick={(e) => {
            e.stopPropagation();
            onOpenChange(!isOpen);
          }}
          style={{
            backgroundColor: `var(--mantine-color-${color}-2)`,
            // A struck-through word in the handwriting gets an actual
            // strikethrough here too -- immediately readable as "this was
            // crossed out," rather than looking like just another
            // uncertain/awkward highlight the same yellow underline gives.
            borderBottom: showStruck ? undefined : `2px solid var(--mantine-color-${color}-6)`,
            textDecoration: showStruck ? `line-through 2px var(--mantine-color-${color}-7)` : undefined,
            cursor: "pointer",
            borderRadius: 2,
            fontSize: fontSizePx,
            lineHeight: LINE_HEIGHT_RATIO,
          }}
        >
          {label ?? flags[0].text}
        </Text>
      </Popover.Target>
      <Popover.Dropdown onClick={(e) => e.stopPropagation()}>
        <FlagChoices flags={flags} lineText={lineText} isOpen={isOpen} onResolve={onResolve} />
      </Popover.Dropdown>
    </Popover>
  );
}

/** One line's whole row -- its edit/display text, its flag popovers, its
 * date chip, its insert/paragraph/remove buttons. Wrapped in `memo`
 * because it's the thing that actually makes the review screen fast:
 * confirmed via profiler (2026-12-15) that the real cost on this screen
 * was never the fuzzy-match code, it was Mantine's own per-component
 * style-prop extraction (`extractStyleProps`/`filterProps`) running for
 * every line's several Mantine components on every single render of
 * this whole list -- clicking one flag's popover, or typing into one
 * line, re-ran that for every OTHER line too, with nothing isolating
 * them from each other. `memo`'s shallow prop comparison only pays off
 * if every prop below is either a primitive or something that's
 * genuinely unchanged by reference when this line's own data hasn't
 * changed -- see TranscriptionReview's own comment on why its handlers
 * are all `useCallback`'d with refs instead of closing over state
 * directly, and why `layout`/`activeGroupKey`/`langTagText` are each
 * narrowed down to "null unless this is actually about ME" before
 * being passed in, rather than passing the raw whole-page state through.
 */
export const Line = memo(function Line({
  line,
  layout,
  isEditing,
  top,
  fontSizePx,
  lineMarker,
  lineCandidate,
  activeGroupKey,
  langTagText,
  editingInputRef,
  liveEditTextRef,
  onSetActiveGroup,
  onResolveGroup,
  onStartEdit,
  onCommitEdit,
  onStartLangTag,
  onSelectLangTag,
  onInsertBefore,
  onInsertAfter,
  onToggleNewParagraph,
  onRemoveLine,
  onConfirmDateMarker,
  onRemoveDateMarker,
  onDismissCandidate,
}: {
  line: ReviewLine;
  layout: LineLayout | undefined;
  isEditing: boolean;
  top: number | null;
  fontSizePx: number;
  lineMarker: DateMarker | null;
  lineCandidate: DateCandidate | null;
  activeGroupKey: string | null;
  langTagText: string | null;
  editingInputRef: React.RefObject<HTMLInputElement>;
  liveEditTextRef: React.MutableRefObject<string | null>;
  onSetActiveGroup: (key: string | null) => void;
  onResolveGroup: (group: ReviewFlag[], replacement: string | null, lang?: string | null) => void;
  onStartEdit: (n: number, lineText: string, e: React.MouseEvent<HTMLElement>) => void;
  onCommitEdit: (n: number) => void;
  onStartLangTag: (n: number, text: string) => void;
  onSelectLangTag: (n: number, text: string, code: string) => void;
  onInsertBefore: (n: number) => void;
  // Given to the page's last line only: a line below it. Between two
  // lines, the lower one's +↑ does it.
  onInsertAfter?: (n: number) => void;
  onToggleNewParagraph: (n: number) => void;
  onRemoveLine: (n: number) => void;
  onConfirmDateMarker: (n: number, iso: string, rawText: string | null) => void;
  onRemoveDateMarker: (markerId: string) => void;
  onDismissCandidate: (n: number) => void;
}) {
  let content: React.ReactNode = line.text;
  if (!isEditing && layout) {
    content = (
      <>
        {layout.segments.map((seg, idx) =>
          seg.group ? (
            <FlagPopover
              key={groupKey(seg.group)}
              flags={seg.group}
              // The matched text (seg.text), not any one member's own
              // text -- they can genuinely differ (see
              // anchorTextForCandidates: a group can be located via
              // one member's alt instead of any member's own text),
              // and what's shown inline has to be what's really in
              // the line, not necessarily what the model originally
              // flagged.
              label={seg.text}
              lineText={seg.text}
              isOpen={activeGroupKey === groupKey(seg.group)}
              onOpenChange={(open) => onSetActiveGroup(open ? groupKey(seg.group!) : null)}
              onResolve={(replacement, lang) => onResolveGroup(seg.group!, replacement, lang)}
              fontSizePx={fontSizePx}
            />
          ) : (
            <span key={idx}>{seg.text}</span>
          )
        )}
        {/* Only flags still waiting for a decision: one already resolved
            needs nothing more, and once the line has been edited its
            original wording often isn't there to find any more -- that's
            expected, not a problem to flag (confirmed live on f2181979). */}
        {layout.unlocated
          .filter((group) => group.some((f) => f.status === "open"))
          .map((group) => (
          <FlagPopover
            key={groupKey(group)}
            flags={group}
            label={
              <>
                &nbsp;⚠&nbsp;{Array.from(new Set(group.map((f) => f.text))).join(" / ")}&nbsp;
              </>
            }
            isOpen={activeGroupKey === groupKey(group)}
            onOpenChange={(open) => onSetActiveGroup(open ? groupKey(group) : null)}
            onResolve={(replacement, lang) => onResolveGroup(group, replacement, lang)}
            fontSizePx={fontSizePx}
          />
        ))}
      </>
    );
  }

  return (
    <Box
      pos={top !== null ? "absolute" : "static"}
      // width is the column's own full width for a line with no flags
      // (nothing to interact with past the visible edge), but an
      // *unwrapped* line needs to size to its own text instead -- a
      // width:100% box can't be scrolled into by the ancestor's
      // overflow-x, since nothing about it would ever report being
      // wider than the column.
      style={{
        top: top ?? undefined,
        width: "max-content",
        minWidth: "100%",
        // Visual cue only (doesn't shift the line's own anchor
        // position, since that has to stay an exact multiple of the
        // page's uniform pitch) -- lets a reviewer confirm at a glance
        // whether a paragraph break the model detected actually lines
        // up with one on the page.
        paddingLeft: line.new_paragraph ? 20 : 0,
      }}
    >
      <Group gap={2} wrap="nowrap" align="flex-start">
        <Button
          size="compact-xs"
          variant="subtle"
          color="gray"
          title="Insert a line above this one (e.g. a date the transcription missed)"
          style={{ opacity: 0.35, minWidth: 18, padding: 0, fontSize: 11 }}
          onClick={() => onInsertBefore(line.n)}
        >
          +↑
        </Button>
        <Button
          size="compact-xs"
          variant={line.new_paragraph ? "light" : "subtle"}
          color={line.new_paragraph ? "blue" : "gray"}
          title={
            line.new_paragraph
              ? "Starts a new paragraph here -- click to merge with the previous line's paragraph"
              : "Continues the previous line's paragraph -- click to start a new paragraph here"
          }
          style={{ opacity: line.new_paragraph ? 0.7 : 0.35, minWidth: 18, padding: 0, fontSize: 11 }}
          onClick={() => onToggleNewParagraph(line.n)}
        >
          ¶
        </Button>
        {line.inserted && (
          <Button
            size="compact-xs"
            variant="subtle"
            color="red"
            title="Remove this inserted line (e.g. an accidental duplicate)"
            style={{ opacity: 0.35, minWidth: 18, padding: 0, fontSize: 11 }}
            onClick={() => onRemoveLine(line.n)}
          >
            ×
          </Button>
        )}
        {isEditing ? (
          <Group gap={4} wrap="nowrap" align="flex-start">
            <TextInput
              autoFocus
              ref={editingInputRef}
              // Uncontrolled: typing writes to a plain ref (liveEditTextRef),
              // never to React state, so a keystroke here causes literally
              // zero re-renders anywhere -- not even of this Line. The
              // text is only read back out of that ref once editing ends,
              // in commitLineEdit/selectLangTag. Confirmed live
              // (2026-12-14): even with every line isolated into its own
              // memoized component, routing every keystroke through
              // setLines on the parent still re-rendered the whole page's
              // other, non-Line chrome (the queue sidebar, toolbar, etc.)
              // on every character typed.
              defaultValue={line.text}
              onChange={(e) => {
                liveEditTextRef.current = e.currentTarget.value;
              }}
              onBlur={() => {
                // Mid-tag-flow for this line (the language dropdown is
                // open) -- don't exit edit mode out from under it just
                // because focus moved from this input to that
                // dropdown. onSelect exits edit mode itself once
                // tagging actually completes.
                if (langTagText !== null) return;
                onCommitEdit(line.n);
              }}
              onKeyDown={(e) => {
                if (e.key !== "Enter") return;
                onCommitEdit(line.n);
              }}
              // `ch` is exactly one character's width in a monospace
              // font, so this sizes the input to (approximately) the
              // line's own length instead of whatever small default
              // width a bare <input> gets inside a flex row -- without
              // this, the edit box used to end noticeably short of
              // where the line's own text actually ends.
              w={`${Math.max(line.text.length + 2, 10)}ch`}
              styles={{ input: { fontFamily: "monospace", fontSize: fontSizePx, minHeight: "unset", height: "auto", whiteSpace: "nowrap" } }}
            />
            {/* Select a word/phrase in the box above, then this --
                tags arbitrary text as non-English independent of
                whatever flags (if any) already exist on this line.
                onMouseDown prevents the default focus change a button
                click would otherwise cause, so the input never blurs
                and its selection survives long enough for the click
                handler to read it. No separate Popover wrapping the
                picker below -- Select already floats its own dropdown,
                and nesting it inside another floating-UI component
                (Popover) made the two components' independent "click
                outside closes me" detection race each other: picking
                an option rendered the Select's own portal looked like
                an *outside* click to the wrapping Popover, which
                closed (and reset the pending-tag state) a tick before
                the Select's own onChange ran. */}
            <Button
              size="xs"
              variant="subtle"
              title="Tag selected text as non-English"
              onMouseDown={(e) => {
                e.preventDefault();
                const input = editingInputRef.current;
                if (!input) return;
                const start = input.selectionStart ?? 0;
                const end = input.selectionEnd ?? 0;
                if (start === end) return;
                onStartLangTag(line.n, input.value.slice(start, end));
              }}
            >
              🌐
            </Button>
            {langTagText !== null && (
              <Group gap="xs" wrap="nowrap" align="center">
                <Text size="xs" c="dimmed">
                  Tag "{langTagText}" as:
                </Text>
                <LanguageSelect value={null} onSelect={(code) => onSelectLangTag(line.n, langTagText, code)} />
              </Group>
            )}
          </Group>
        ) : (
          <Text
            style={{
              fontFamily: "monospace",
              fontSize: fontSizePx,
              lineHeight: LINE_HEIGHT_RATIO,
              cursor: "text",
              paddingBlock: LINE_PADDING_BLOCK,
              whiteSpace: "nowrap",
            }}
            onClick={(e) => onStartEdit(line.n, line.text, e)}
          >
            {content}
          </Text>
        )}
        <DateChip
          marker={lineMarker}
          candidate={lineCandidate}
          onConfirm={(iso, rawText) => onConfirmDateMarker(line.n, iso, rawText)}
          onRemove={() => lineMarker && onRemoveDateMarker(lineMarker.id)}
          onDismiss={() => onDismissCandidate(line.n)}
        />
        {/* At the end of the row, not with +↑ and ¶ in front: there it
            would push this one line's words in, which is how a new
            paragraph shows. */}
        {onInsertAfter && (
          <Button
            size="compact-xs"
            variant="subtle"
            color="gray"
            title="Insert a line below this one (e.g. writing the transcription missed at the end of the page)"
            style={{ opacity: 0.35, minWidth: 18, padding: 0, fontSize: 11, marginLeft: 4 }}
            onClick={() => onInsertAfter(line.n)}
          >
            +↓
          </Button>
        )}
      </Group>
    </Box>
  );
});

/** A confirmed date, a detected-but-unconfirmed candidate, or (with
 * neither) a dim manual-entry affordance -- shown as a small chip after
 * a line's text. Green once a human has confirmed it (a DateMarker
 * exists), blue/orange while it's still just a detected candidate
 * ("ambiguous" orange for e.g. 03/04, which could be March 4 or April
 * 3 -- the detector refuses to guess which), or a faint outline with no
 * marker/candidate at all so a date can still be entered by hand on any
 * line -- the detector's month/number tables won't catch every real
 * format on every page. Clicking opens a popover to confirm, edit to a
 * different date, dismiss a candidate that isn't really a date, or
 * remove an existing marker.
 */
function DateChip({
  marker,
  candidate,
  onConfirm,
  onRemove,
  onDismiss,
}: {
  marker: DateMarker | null;
  candidate: DateCandidate | null;
  onConfirm: (iso: string, rawText: string | null) => void;
  onRemove: () => void;
  onDismiss: () => void;
}) {
  const [opened, setOpened] = useState(false);
  const look = dateChipLook(marker, candidate);

  return (
    <Popover opened={opened} onChange={setOpened} withinPortal>
      <Popover.Target>
        <Badge
          ml={6}
          size="sm"
          variant={look.variant}
          color={look.color}
          style={{ cursor: "pointer", flexShrink: 0, opacity: look.faint ? 0.4 : 1 }}
          onClick={() => setOpened((o) => !o)}
        >
          📅 {look.label}
        </Badge>
      </Popover.Target>
      <Popover.Dropdown>
        <DateChoices
          marker={marker}
          candidate={candidate}
          onConfirm={onConfirm}
          onRemove={onRemove}
          onDismiss={onDismiss}
          onDone={() => setOpened(false)}
        />
      </Popover.Dropdown>
    </Popover>
  );
}
