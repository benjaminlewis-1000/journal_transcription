import { Badge, Box, Button, Group, NavLink, Popover, ScrollArea, Stack, Text, TextInput, Title } from "@mantine/core";
import { useEffect, useRef, useState } from "react";
import { useParams } from "react-router-dom";
import { api, ReviewFlag, ReviewLine, ReviewPage } from "../api/client";
import { useActivityHeartbeat } from "../hooks/useActivityHeartbeat";

const FLAG_COLOR: Record<string, string> = {
  open: "yellow",
  active: "blue",
  resolved: "green",
  struck: "red",
};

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

function modelColor(model: string | null | undefined): string {
  if (!model) return "gray";
  return MODEL_FAMILY_COLOR.find(([pattern]) => pattern.test(model))?.[1] ?? "gray";
}

/** Lays out every flag on a line, not just one: finds each flag's
 * (non-overlapping) position in `lineText` via indexOf, left to right,
 * and returns the text split into plain/flagged segments to render in
 * order. A flag whose text doesn't appear verbatim (e.g. the model's own
 * flag text disagreed with its line text -- confirmed happening in
 * practice, not hypothetical) or that overlaps an earlier match is
 * returned separately in `unlocated` rather than silently dropped --
 * the caller still renders it, just not inline at a text position.
 */
/** The actual substring to treat as `flag`'s location within `lineText`
 * -- usually `flag.text` itself, but a model's flagged "text" sometimes
 * disagrees with its own line's spelling even when one of its own `alts`
 * matches the line verbatim (confirmed on a real page: text "L.D!",
 * line read "LD!" -- with alts ["LD!", "L.D!"], the *first* alt was the
 * one actually in the line). Falling back through alts here is what lets
 * both inline highlighting and resolving actually find the right spot,
 * instead of the flag silently becoming "unlocated" -- which also meant
 * resolving it was a no-op, since `line.split(flag.text)` never found a
 * separator to split on in the first place.
 */
function levenshtein(a: string, b: string): number {
  const dp = Array.from({ length: a.length + 1 }, (_, i) => [i, ...Array(b.length).fill(0)]);
  for (let j = 0; j <= b.length; j++) dp[0][j] = j;
  for (let i = 1; i <= a.length; i++) {
    for (let j = 1; j <= b.length; j++) {
      dp[i][j] =
        a[i - 1] === b[j - 1]
          ? dp[i - 1][j - 1]
          : 1 + Math.min(dp[i - 1][j], dp[i][j - 1], dp[i - 1][j - 1]);
    }
  }
  return dp[a.length][b.length];
}

/** Exact-match fallback for when a flag's own spelling (text, or every
 * alt) disagrees with the line's actual spelling -- confirmed on a real
 * page: flag text "Elisabete" (alts ["Elisabete", "Elizabeth"]), line
 * read "Elizabete" -- none of the three match verbatim. Scans the
 * line's words for the closest one by edit distance to flag.text or any
 * alt, within a threshold loose enough to catch a one/two-letter spelling
 * slip but not loose enough to misfire on an unrelated short word.
 */
function fuzzyAnchorTextFor(lineText: string, flag: ReviewFlag): string | null {
  const words = lineText.match(/[A-Za-zÀ-ÿ]+/g) ?? [];
  const candidates = [flag.text, ...flag.alts];
  let best: { word: string; dist: number } | null = null;
  for (const word of words) {
    for (const candidate of candidates) {
      const dist = levenshtein(word.toLowerCase(), candidate.toLowerCase());
      const threshold = Math.max(1, Math.floor(candidate.length * 0.3));
      if (dist <= threshold && (best === null || dist < best.dist)) {
        best = { word, dist };
      }
    }
  }
  return best?.word ?? null;
}

function anchorTextForCandidates(lineText: string, candidates: string[]): string | null {
  const exact = candidates.find((c) => lineText.includes(c));
  if (exact) return exact;
  return fuzzyAnchorTextForCandidates(lineText, candidates);
}

function fuzzyAnchorTextForCandidates(lineText: string, candidates: string[]): string | null {
  const words = lineText.match(/[A-Za-zÀ-ÿ]+/g) ?? [];
  let best: { word: string; dist: number } | null = null;
  for (const word of words) {
    for (const candidate of candidates) {
      const dist = levenshtein(word.toLowerCase(), candidate.toLowerCase());
      const threshold = Math.max(1, Math.floor(candidate.length * 0.3));
      if (dist <= threshold && (best === null || dist < best.dist)) {
        best = { word, dist };
      }
    }
  }
  return best?.word ?? null;
}

function bboxesOverlap(
  a: { x0: number; y0: number; x1: number; y1: number },
  b: { x0: number; y0: number; x1: number; y1: number }
): boolean {
  return a.x0 < b.x1 && a.x1 > b.x0 && a.y0 < b.y1 && a.y1 > b.y0;
}

/** Two independent flags (e.g. an "uncertain spelling" flag and a
 * separate "reads awkwardly" flag from the disagreement pass) can both
 * point at the very same word or phrase -- confirmed on a real page,
 * "Funnel Singing" flagged twice over for two different reasons, with
 * the same bbox. Resolving one used to leave the other stranded: its own
 * text/alts described the *pre-edit* wording, which no longer existed
 * anywhere in the line once the first flag's resolution changed it, so
 * it could never be located (or resolved) again. Grouping by bbox overlap
 * lets one popover show every reason and resolve every flag in the group
 * with a single chosen replacement.
 */
function groupOverlappingFlags(lineFlags: ReviewFlag[]): ReviewFlag[][] {
  const groups: ReviewFlag[][] = [];
  for (const flag of lineFlags) {
    const match = flag.bbox
      ? groups.find((g) => g.some((other) => other.bbox && bboxesOverlap(flag.bbox!, other.bbox!)))
      : undefined;
    if (match) {
      match.push(flag);
    } else {
      groups.push([flag]);
    }
  }
  return groups;
}

function groupKey(group: ReviewFlag[]): string {
  return group.map((f) => f.id).join("+");
}

function layoutLineFlags(
  lineText: string,
  lineFlags: ReviewFlag[]
): { segments: { text: string; group: ReviewFlag[] | null }[]; unlocated: ReviewFlag[][] } {
  const groups = groupOverlappingFlags(lineFlags);
  const matches: { start: number; end: number; group: ReviewFlag[] }[] = [];
  const unlocated: ReviewFlag[][] = [];
  for (const group of groups) {
    const candidates = Array.from(new Set(group.flatMap((f) => [f.text, ...f.alts])));
    const anchor = anchorTextForCandidates(lineText, candidates);
    const idx = anchor !== null ? lineText.indexOf(anchor) : -1;
    if (idx === -1) {
      unlocated.push(group);
    } else {
      matches.push({ start: idx, end: idx + anchor!.length, group });
    }
  }
  matches.sort((a, b) => a.start - b.start);

  const kept: typeof matches = [];
  let cursor = 0;
  for (const m of matches) {
    if (m.start < cursor) {
      unlocated.push(m.group); // overlaps a match already kept -- can't render both inline
      continue;
    }
    kept.push(m);
    cursor = m.end;
  }

  const segments: { text: string; group: ReviewFlag[] | null }[] = [];
  let pos = 0;
  for (const m of kept) {
    if (m.start > pos) segments.push({ text: lineText.slice(pos, m.start), group: null });
    segments.push({ text: lineText.slice(m.start, m.end), group: m.group });
    pos = m.end;
  }
  if (pos < lineText.length) segments.push({ text: lineText.slice(pos), group: null });

  return { segments, unlocated };
}

// The backend snaps every line's y onto a uniform, real pixel-measured
// grid (see backend/app/services/pages_review.py's
// _apply_even_spacing_cadence) -- but that grid's pitch is measured off
// the *source scan*, and a scan can be a few thousand pixels tall. Scaling
// the image down to fit a normal browser column width shrinks that same
// pitch down to just a few rendered pixels -- tighter than even one line
// of normal-sized text can fit in. A line's position has to stay an exact
// multiple of that pitch (no per-line adjustment, ever -- an earlier
// version let an overlong line push itself and everything after it down
// a little to avoid overlapping, which looked like "the spacing is wrong
// again" even though the underlying grid never moved). What actually
// keeps every row exactly on the grid is: text never wraps (see
// `whiteSpace: "nowrap"` below, so a row is always exactly one line
// tall regardless of content length -- it scrolls sideways instead), and
// the font shrinks when the pitch is tight so that one line's own natural
// height still fits inside its slot.
const MIN_FONT_PX = 9;
const MAX_FONT_PX = 14; // matches Mantine's "sm" Text size, the previous fixed size
const LINE_HEIGHT_RATIO = 1.55; // Mantine's default body line-height multiplier
const LINE_PADDING_BLOCK = 2;

function medianGap(values: number[]): number | null {
  if (values.length < 2) return null;
  const diffs: number[] = [];
  for (let i = 1; i < values.length; i++) diffs.push(values[i] - values[i - 1]);
  diffs.sort((a, b) => a - b);
  const mid = Math.floor(diffs.length / 2);
  return diffs.length % 2 ? diffs[mid] : (diffs[mid - 1] + diffs[mid]) / 2;
}

function flagKindLabel(kind: string): string {
  return kind === "struck" ? "Struck through: " : kind === "awkward" ? "Reads awkwardly: " : "Uncertain: ";
}

function FlagPopover({
  flags,
  label,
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
  isOpen: boolean;
  onOpenChange: (open: boolean) => void;
  onResolve: (replacement: string | null) => void; // null = accept as-is
  // Matches the ambient line text's own (dynamically-shrunk) size --
  // without this, this span renders at Mantine Text's default size
  // instead, which is taller than a shrunk line's text and inflates just
  // *that* line's rendered height, even though its position is still an
  // exact multiple of the page's uniform pitch. Confirmed as exactly what
  // was producing uneven-looking gaps that were only ever around a
  // flagged word.
  fontSizePx: number;
}) {
  const [customText, setCustomText] = useState(flags[0].text);
  const isStruck = flags.every((f) => f.kind === "struck");
  const allResolved = flags.every((f) => f.status !== "open");
  const color = allResolved ? FLAG_COLOR.resolved : isOpen ? FLAG_COLOR.active : isStruck ? FLAG_COLOR.struck : FLAG_COLOR.open;
  // A single flag's own options are unchanged from before grouping existed
  // (just its own alts). A merged group also offers each member's own
  // `text` as an option -- e.g. "Funnel Singing" (one member's reading)
  // sits alongside "Fennel Singing" (another member's alt) as equally
  // valid choices for the one shared replacement.
  const altOptions = flags.length === 1 ? flags[0].alts : Array.from(new Set(flags.flatMap((f) => [f.text, ...f.alts])));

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
            borderBottom: isStruck ? undefined : `2px solid var(--mantine-color-${color}-6)`,
            textDecoration: isStruck ? `line-through 2px var(--mantine-color-${color}-7)` : undefined,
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
        <Stack gap="xs" w={260}>
          {flags.map((f) => (
            <Text key={f.id} size="xs" c="dimmed">
              {flagKindLabel(f.kind)}
              {f.reason}
            </Text>
          ))}
          {isStruck ? (
            <Group gap="xs">
              <Button size="xs" color={FLAG_COLOR.struck} onClick={() => onResolve("")}>
                Remove
              </Button>
              <Button size="xs" variant="light" onClick={() => onResolve(null)}>
                Keep anyway
              </Button>
            </Group>
          ) : (
            <>
              <Group gap="xs">
                <Button size="xs" variant="light" onClick={() => onResolve(null)}>
                  Accept as-is
                </Button>
                {altOptions.map((alt) => (
                  <Button key={alt} size="xs" variant="outline" onClick={() => onResolve(alt)}>
                    {alt}
                  </Button>
                ))}
              </Group>
              <Group gap="xs">
                <TextInput size="xs" value={customText} onChange={(e) => setCustomText(e.currentTarget.value)} flex={1} />
                <Button size="xs" onClick={() => onResolve(customText)}>
                  Use this
                </Button>
              </Group>
            </>
          )}
        </Stack>
      </Popover.Dropdown>
    </Popover>
  );
}

export default function TranscriptionReview() {
  const { projectId } = useParams();
  const [queue, setQueue] = useState<{ page_id: string; open_flags: number; model: string | null }[]>([]);
  const [current, setCurrent] = useState<ReviewPage | null>(null);
  const [lines, setLines] = useState<ReviewLine[]>([]);
  const [flags, setFlags] = useState<ReviewFlag[]>([]);
  const [editingLineN, setEditingLineN] = useState<number | null>(null);
  const [activeFlagId, setActiveFlagId] = useState<string | null>(null);
  const [imgNaturalSize, setImgNaturalSize] = useState<{ w: number; h: number } | null>(null);
  const [imgRenderedSize, setImgRenderedSize] = useState<{ w: number; h: number } | null>(null);
  const imgRef = useRef<HTMLImageElement>(null);
  useActivityHeartbeat(projectId ?? null);

  // Kept current every render so the unmount effect below (whose own
  // closure is fixed at mount time) can still see the latest values --
  // confirmed a real gap: openPage's autosave-before-switch only covers
  // clicking a different page *within this same screen*. Navigating away
  // from the Review route entirely (to a different part of the app and
  // back) unmounts this component instead, with no guarantee a blur
  // event fires in time to save first.
  const editingLineNRef = useRef(editingLineN);
  const linesRef = useRef(lines);
  const currentRef = useRef(current);
  const projectIdRef = useRef(projectId);
  editingLineNRef.current = editingLineN;
  linesRef.current = lines;
  currentRef.current = current;
  projectIdRef.current = projectId;

  useEffect(() => {
    if (!projectId) return;
    api.reviewQueue(projectId).then(setQueue);
  }, [projectId]);

  // A one-shot measurement in onLoad used to set imgRenderedSize --
  // confirmed wrong in practice: a dynamically-sized flex layout isn't
  // always done settling by that instant, silently offsetting every
  // overlay box by the same wrong factor. A ResizeObserver instead keeps
  // tracking the element's *actual* rendered size for as long as the
  // image is mounted, correcting itself if the layout shifts after the
  // initial paint (e.g. the queue rail's hover overlay opening, if it
  // ever affects layout width -- it doesn't today since it's absolutely
  // positioned, but this stays correct regardless).
  useEffect(() => {
    const el = imgRef.current;
    if (!el) return;
    const observer = new ResizeObserver(() => {
      setImgRenderedSize({ w: el.clientWidth, h: el.clientHeight });
    });
    observer.observe(el);
    return () => observer.disconnect();
  }, [current?.page_id]);

  // Persists line text immediately (without marking the page reviewed)
  // -- confirmed a real gap: editing a non-flagged word only updated
  // local state until the explicit "Save & mark reviewed" button was
  // clicked, so navigating to another page first silently discarded
  // the edit. Flagged-word edits never had this problem -- resolveFlag
  // already persists the moment you pick a replacement.
  const autosaveLines = (projectId: string, pageId: string, lns: typeof lines) => {
    api.updatePageText(
      projectId,
      pageId,
      lns.map((l) => ({ n: l.n, text: l.text, new_paragraph: l.new_paragraph })),
      false
    );
  };

  useEffect(() => {
    return () => {
      if (editingLineNRef.current !== null && currentRef.current && projectIdRef.current) {
        autosaveLines(projectIdRef.current, currentRef.current.page_id, linesRef.current);
      }
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const openPage = (pageId: string) => {
    if (!projectId) return;
    if (editingLineN !== null && current) {
      autosaveLines(projectId, current.page_id, lines);
    }
    api.getPage(projectId, pageId).then((p) => {
      setCurrent(p);
      setLines(p.lines);
      setFlags(p.flags);
      setEditingLineN(null);
      setActiveFlagId(null);
      setImgNaturalSize(null);
      setImgRenderedSize(null);
    });
  };

  const save = () => {
    if (!projectId || !current) return;
    api
      .updatePageText(
        projectId,
        current.page_id,
        lines.map((l) => ({ n: l.n, text: l.text, new_paragraph: l.new_paragraph }))
      )
      .then(() => {
        setQueue((q) => q.filter((item) => item.page_id !== current.page_id));
        setCurrent(null);
      });
  };

  const setLineText = (n: number, text: string) => {
    setLines((prev) => prev.map((l) => (l.n === n ? { ...l, text } : l)));
  };

  const resolveFlagGroup = (group: ReviewFlag[], replacement: string | null) => {
    if (!projectId || !current) return;
    const candidates = Array.from(new Set(group.flatMap((f) => [f.text, ...f.alts])));
    // One resolve call per underlying flag (each is its own Span server-
    // side, with its own alts to index into), but a single shared
    // replacement and a single text splice -- that's what actually fixes
    // the "second flag on the same word is stranded" problem: both spans
    // get marked resolved by the same human decision, instead of only
    // the one the human happened to click.
    Promise.all(
      group.map((f) => {
        const isCustom = replacement !== null && !f.alts.includes(replacement);
        return api.resolveFlag(projectId, current.page_id, f.id, {
          acceptAlt: replacement !== null && !isCustom ? f.alts.indexOf(replacement) : undefined,
          customText: isCustom ? replacement : undefined,
        });
      })
    ).then(() => {
      if (replacement !== null) {
        setLines((prev) =>
          prev.map((l) => {
            if (l.n !== group[0].line) return l;
            // Same fallback-through-candidates lookup as the inline
            // highlighting -- otherwise resolving a group whose anchor
            // came from one member's alt (not literally any member's own
            // `text`) was a silent no-op: split() never found a separator
            // to split on in the first place.
            const anchor = anchorTextForCandidates(l.text, candidates);
            if (anchor === null) return l;
            // Collapsing repeated spaces (and trimming the ends) matters
            // specifically for "Remove" on a struck-through word -- an
            // empty replacement otherwise leaves a double space (or a
            // stray leading/trailing one) right where the word used to
            // be.
            const text = l.text.split(anchor).join(replacement).replace(/ {2,}/g, " ").trim();
            return { ...l, text };
          })
        );
      }
      const groupIds = new Set(group.map((f) => f.id));
      setFlags((prev) => prev.map((f) => (groupIds.has(f.id) ? { ...f, status: "edited", text: replacement ?? f.text } : f)));
      setActiveFlagId(null);
    });
  };

  // Ordinary responsive sizing, same as the image always had: the <img>
  // fills its column's width, and both axes' scale is read back off its
  // actual rendered size (always equal, since the browser preserves the
  // image's own aspect ratio).
  const scale = imgNaturalSize && imgRenderedSize ? imgRenderedSize.h / imgNaturalSize.h : null;
  const scaleX = imgNaturalSize && imgRenderedSize ? imgRenderedSize.w / imgNaturalSize.w : null;

  // The rendered pixel gap between consecutive lines, at whatever size the
  // image actually ended up -- shrinks the line text's font size when
  // that's tight, so a line is far less likely to need to wrap (and so
  // collide with the next one) in the first place.
  const pitchNatural = medianGap(lines.map((l) => l.y).filter((y): y is number => y !== null));
  const renderedPitch = pitchNatural !== null && scale !== null ? pitchNatural * scale : null;
  const fontSizePx =
    renderedPitch !== null
      ? Math.min(MAX_FONT_PX, Math.max(MIN_FONT_PX, Math.floor((renderedPitch - LINE_PADDING_BLOCK * 2) / LINE_HEIGHT_RATIO)))
      : MAX_FONT_PX;

  if (!projectId) return null;

  const queueList = (
    <Stack gap={2}>
      {queue.map((item) => (
        <NavLink
          key={item.page_id}
          label={item.page_id.slice(0, 8)}
          description={item.model ?? undefined}
          style={{ borderLeft: `3px solid var(--mantine-color-${modelColor(item.model)}-6)` }}
          rightSection={
            <Badge size="sm" color="yellow" variant="light">
              {item.open_flags}
            </Badge>
          }
          active={current?.page_id === item.page_id}
          onClick={() => openPage(item.page_id)}
        />
      ))}
    </Stack>
  );

  return (
    <Group align="flex-start" gap="xl" wrap="nowrap">
      <Box w={220} style={{ flexShrink: 0 }} data-testid="queue-rail">
        <Title order={4}>Queue ({queue.length})</Title>
        <ScrollArea.Autosize mah={600}>{queueList}</ScrollArea.Autosize>
      </Box>

      {current && (
        <Stack flex={1} gap="xs">
          {current.model && (
            <Badge size="sm" variant="light" color={modelColor(current.model)} style={{ alignSelf: "flex-start" }}>
              Transcribed with {current.model}
              {current.engine ? ` (${current.engine})` : ""}
            </Badge>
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
            <Box pos="relative">
              <img
                ref={imgRef}
                src={`/api/projects/${projectId}/pages/${current.page_id}/image`}
                alt="scan"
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
                      style={{
                        left: f.bbox.x0 * scaleX,
                        top: f.bbox.y0 * scale,
                        width: (f.bbox.x1 - f.bbox.x0) * scaleX,
                        height: (f.bbox.y1 - f.bbox.y0) * scale,
                        border: `2px ${f.bbox_approx ? "dashed" : "solid"} var(--mantine-color-${
                          f.status !== "open" ? FLAG_COLOR.resolved : activeFlagId === f.id ? FLAG_COLOR.active : FLAG_COLOR.open
                        }-6)`,
                        opacity: f.bbox_approx ? 0.6 : 1,
                        borderRadius: 2,
                        pointerEvents: "none",
                      }}
                    />
                  ) : null
                )}
            </Box>
          </Box>

          {/* overflowX: auto, not wrapping -- a line's text never wraps
              (see `whiteSpace: "nowrap"` below), so its row is always
              exactly one line tall regardless of content length, which is
              what keeps every row's position an exact multiple of the
              page's uniform line pitch. A line too long to fit the
              column's width just scrolls sideways instead of wrapping (or
              shifting any line's vertical position). */}
          <Box pos="relative" flex={1} style={{ minHeight: imgRenderedSize?.h ?? undefined, overflowX: "auto" }}>
            {lines.map((line) => {
              // A removed struck-through flag ends up with text === "" --
              // nothing left to highlight (and anchorTextForCandidates
              // would otherwise treat an empty string as trivially
              // matching at the very start of every line, which it
              // technically does, but there's nothing there to show).
              const lineFlags = flags.filter((f) => f.line === line.n && f.text !== "");
              // Exactly the scaled anchor, nothing else added -- the
              // backend already guarantees every gap between lines is
              // identical (see pages_review.py's
              // _apply_even_spacing_cadence), and this is the one place
              // that has to not disturb that: no extra margin, no
              // content-driven adjustment. A line whose text needs more
              // room than its slot just overflows past it visually
              // rather than shifting its own (or any other line's)
              // position off the uniform grid.
              const top = line.y !== null && scale !== null ? line.y * scale : null;
              const isEditing = editingLineN === line.n;

              let content: React.ReactNode = line.text;
              if (!isEditing && lineFlags.length) {
                const { segments, unlocated } = layoutLineFlags(line.text, lineFlags);
                content = (
                  <>
                    {segments.map((seg, idx) =>
                      seg.group ? (
                        <FlagPopover
                          key={groupKey(seg.group)}
                          flags={seg.group}
                          // The matched text (seg.text), not any one
                          // member's own text -- they can genuinely differ
                          // (see anchorTextForCandidates: a group can be
                          // located via one member's alt instead of any
                          // member's own text), and what's shown inline
                          // has to be what's really in the line, not
                          // necessarily what the model originally flagged.
                          label={seg.text}
                          isOpen={activeFlagId === groupKey(seg.group)}
                          onOpenChange={(open) => setActiveFlagId(open ? groupKey(seg.group!) : null)}
                          onResolve={(replacement) => resolveFlagGroup(seg.group!, replacement)}
                          fontSizePx={fontSizePx}
                        />
                      ) : (
                        <span key={idx}>{seg.text}</span>
                      )
                    )}
                    {unlocated.map((group) => (
                      <FlagPopover
                        key={groupKey(group)}
                        flags={group}
                        label={
                          <>
                            &nbsp;⚠&nbsp;{Array.from(new Set(group.map((f) => f.text))).join(" / ")}&nbsp;
                          </>
                        }
                        isOpen={activeFlagId === groupKey(group)}
                        onOpenChange={(open) => setActiveFlagId(open ? groupKey(group) : null)}
                        onResolve={(replacement) => resolveFlagGroup(group, replacement)}
                        fontSizePx={fontSizePx}
                      />
                    ))}
                  </>
                );
              }

              return (
                <Box
                  key={line.n}
                  pos={top !== null ? "absolute" : "static"}
                  // width is the column's own full width for a line with
                  // no flags (nothing to interact with past the visible
                  // edge), but an *unwrapped* line needs to size to its
                  // own text instead -- a width:100% box can't be scrolled
                  // into by the ancestor's overflow-x, since nothing about
                  // it would ever report being wider than the column.
                  style={{
                    top: top ?? undefined,
                    width: "max-content",
                    minWidth: "100%",
                    // Visual cue only (doesn't shift the line's own anchor
                    // position, since that has to stay an exact multiple of
                    // the page's uniform pitch) -- lets a reviewer confirm
                    // at a glance whether a paragraph break the model
                    // detected actually lines up with one on the page.
                    paddingLeft: line.new_paragraph ? 20 : 0,
                  }}
                >
                  {isEditing ? (
                    <TextInput
                      autoFocus
                      value={line.text}
                      onChange={(e) => setLineText(line.n, e.currentTarget.value)}
                      onBlur={() => {
                        setEditingLineN(null);
                        if (projectId && current) autosaveLines(projectId, current.page_id, lines);
                      }}
                      onKeyDown={(e) => {
                        if (e.key !== "Enter") return;
                        setEditingLineN(null);
                        if (projectId && current) autosaveLines(projectId, current.page_id, lines);
                      }}
                      styles={{ input: { fontFamily: "monospace", fontSize: fontSizePx, minHeight: "unset", height: "auto", whiteSpace: "nowrap" } }}
                    />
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
                      onClick={() => setEditingLineN(line.n)}
                    >
                      {content}
                    </Text>
                  )}
                </Box>
              );
            })}
          </Box>
          </Group>
        </Stack>
      )}

      {current && (
        <Button onClick={save} pos="fixed" bottom={24} right={24}>
          Save &amp; mark reviewed
        </Button>
      )}
    </Group>
  );
}
