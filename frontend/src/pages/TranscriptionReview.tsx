import { Badge, Box, Button, Group, NavLink, Popover, ScrollArea, Stack, Text, TextInput, Title } from "@mantine/core";
import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { useParams } from "react-router-dom";
import { api, ReviewFlag, ReviewLine, ReviewPage } from "../api/client";
import { useActivityHeartbeat } from "../hooks/useActivityHeartbeat";

const FLAG_COLOR: Record<string, string> = {
  open: "yellow",
  active: "blue",
  resolved: "green",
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
function layoutLineFlags(
  lineText: string,
  lineFlags: ReviewFlag[]
): { segments: { text: string; flag: ReviewFlag | null }[]; unlocated: ReviewFlag[] } {
  const matches: { start: number; end: number; flag: ReviewFlag }[] = [];
  const unlocated: ReviewFlag[] = [];
  for (const flag of lineFlags) {
    const idx = lineText.indexOf(flag.text);
    if (idx === -1) {
      unlocated.push(flag);
    } else {
      matches.push({ start: idx, end: idx + flag.text.length, flag });
    }
  }
  matches.sort((a, b) => a.start - b.start);

  const kept: typeof matches = [];
  let cursor = 0;
  for (const m of matches) {
    if (m.start < cursor) {
      unlocated.push(m.flag); // overlaps a match already kept -- can't render both inline
      continue;
    }
    kept.push(m);
    cursor = m.end;
  }

  const segments: { text: string; flag: ReviewFlag | null }[] = [];
  let pos = 0;
  for (const m of kept) {
    if (m.start > pos) segments.push({ text: lineText.slice(pos, m.start), flag: null });
    segments.push({ text: lineText.slice(m.start, m.end), flag: m.flag });
    pos = m.end;
  }
  if (pos < lineText.length) segments.push({ text: lineText.slice(pos), flag: null });

  return { segments, unlocated };
}

// The backend snaps every line's y onto a uniform, real pixel-measured
// grid (see backend/app/services/pages_review.py's
// _apply_even_spacing_cadence) -- but that grid's pitch is measured off
// the *source scan*, and a scan can be a few thousand pixels tall. Scaling
// the image down to fit a normal browser column width shrinks that same
// pitch down to just a few rendered pixels -- tighter than even one line
// of normal-sized text can fit in, which is what caused lines to visibly
// overlap the more a page's transcript ran long (confirmed on a real
// page: short lines just barely survived, but one long inserted line
// cascaded into overlapping every line after it). Shrinking the line
// text's own font size when the rendered pitch is tight (see fontSizePx
// below) buys back a lot of that room without touching layout width at
// all; the sequential overlap clamp below is the backstop for whatever's
// still too long to fit even at the smallest readable size.
const MIN_FONT_PX = 9;
const MAX_FONT_PX = 14; // matches Mantine's "sm" Text size, the previous fixed size
const LINE_HEIGHT_RATIO = 1.55; // Mantine's default body line-height multiplier
const LINE_PADDING_BLOCK = 2;
// The minimum gap enforced between one line's measured bottom and the
// next line's top, however far the next one's own scaled anchor would
// otherwise place it.
const MIN_LINE_GAP_PX = 2;

function medianGap(values: number[]): number | null {
  if (values.length < 2) return null;
  const diffs: number[] = [];
  for (let i = 1; i < values.length; i++) diffs.push(values[i] - values[i - 1]);
  diffs.sort((a, b) => a - b);
  const mid = Math.floor(diffs.length / 2);
  return diffs.length % 2 ? diffs[mid] : (diffs[mid - 1] + diffs[mid]) / 2;
}

function FlagPopover({
  flag,
  label,
  isOpen,
  onOpenChange,
  onResolve,
}: {
  flag: ReviewFlag;
  label?: React.ReactNode;
  isOpen: boolean;
  onOpenChange: (open: boolean) => void;
  onResolve: (replacement: string | null) => void; // null = accept as-is
}) {
  const [customText, setCustomText] = useState(flag.text);
  const color = flag.status !== "open" ? FLAG_COLOR.resolved : isOpen ? FLAG_COLOR.active : FLAG_COLOR.open;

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
            borderBottom: `2px solid var(--mantine-color-${color}-6)`,
            cursor: "pointer",
            borderRadius: 2,
          }}
        >
          {label ?? flag.text}
        </Text>
      </Popover.Target>
      <Popover.Dropdown onClick={(e) => e.stopPropagation()}>
        <Stack gap="xs" w={260}>
          <Text size="xs" c="dimmed">
            {flag.kind === "awkward" ? "Reads awkwardly: " : "Uncertain: "}
            {flag.reason}
          </Text>
          <Group gap="xs">
            <Button size="xs" variant="light" onClick={() => onResolve(null)}>
              Accept as-is
            </Button>
            {flag.alts.map((alt) => (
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
  // Final, post-overlap-clamp top position for each line (keyed by line
  // number) -- see the useLayoutEffect below. Starts empty each page load;
  // falls back to the raw scaled anchor until the first measurement pass
  // fills it in (same one-paint-then-correct tradeoff as the ResizeObserver
  // effect below: a brief, self-correcting flash beats a persistent wrong
  // position).
  const [lineTops, setLineTops] = useState<Record<number, number>>({});
  const lineBoxRefs = useRef<Record<number, HTMLDivElement | null>>({});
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
      setLineTops({});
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

  const resolveFlag = (flag: ReviewFlag, replacement: string | null) => {
    if (!projectId || !current) return;
    const isCustom = replacement !== null && !flag.alts.includes(replacement);
    api
      .resolveFlag(projectId, current.page_id, flag.id, {
        acceptAlt: replacement !== null && !isCustom ? flag.alts.indexOf(replacement) : undefined,
        customText: isCustom ? replacement : undefined,
      })
      .then(() => {
        if (replacement !== null) {
          setLines((prev) =>
            prev.map((l) => (l.n === flag.line ? { ...l, text: l.text.split(flag.text).join(replacement) } : l))
          );
        }
        setFlags((prev) => prev.map((f) => (f.id === flag.id ? { ...f, status: "edited", text: replacement ?? f.text } : f)));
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

  // Each line's "true" position is its scaled anchor, but a line that
  // wraps to more than one visual row (even at the shrunk font size) can
  // still run into the next anchor -- the layout effect below walks the
  // list in order, using each line's *measured* rendered height, and
  // never lets one start above where the previous one actually ended
  // (plus a small gap). Until that first measurement pass lands, every
  // line just uses its raw scaled anchor (lineTops starts empty each page
  // load) -- a line that needs more room than its slot simply pushes
  // every line after it down a little, and the page scrolls further to
  // show it, same as any other normal-flow content running long.
  useLayoutEffect(() => {
    if (scale === null) return;
    let prevBottom = -Infinity;
    const next: Record<number, number> = {};
    for (const line of lines) {
      const scaledTop = line.y !== null ? line.y * scale : prevBottom + MIN_LINE_GAP_PX;
      const top = Math.max(scaledTop, prevBottom + MIN_LINE_GAP_PX);
      next[line.n] = top;
      const el = lineBoxRefs.current[line.n];
      prevBottom = top + (el ? el.offsetHeight : fontSizePx * LINE_HEIGHT_RATIO + LINE_PADDING_BLOCK * 2);
    }
    setLineTops(next);
    // fontSizePx intentionally excluded -- it only affects the *fallback*
    // height estimate used before refs exist yet, not a real measurement.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [lines, scale]);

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
      <Box className="trx-queue-rail" pos="relative" style={{ flexShrink: 0 }} data-testid="queue-rail">
        {/* Pure CSS hover (no React state): the overlay is always in the
            DOM, just visually hidden until the rail is hovered (or the
            overlay itself has focus-within, for keyboard users tabbing to
            a page link inside it) -- avoids depending on mouseenter/leave
            event ordering around a click, which real browsers get right
            but jsdom/userEvent doesn't reliably simulate. */}
        <style>{`
          .trx-queue-overlay { opacity: 0; pointer-events: none; transition: opacity 0.1s ease; }
          .trx-queue-rail:hover .trx-queue-overlay,
          .trx-queue-rail:focus-within .trx-queue-overlay { opacity: 1; pointer-events: auto; }
        `}</style>
        {/* Collapsed rail: just enough to scan at a glance (model color +
            open-flag count) and jump straight to a page without waiting
            for the hover reveal. The full list below opens as an overlay
            on hover instead of permanently reserving ~200px -- that's the
            width the image/text columns get back. */}
        <Stack w={48} gap={2} align="center" py="xs">
          <Title order={6} size="xs">
            {queue.length}
          </Title>
          {queue.map((item) => (
            <Box
              key={item.page_id}
              onClick={() => openPage(item.page_id)}
              title={item.page_id.slice(0, 8)}
              style={{
                width: "100%",
                height: 18,
                borderRadius: 2,
                cursor: "pointer",
                backgroundColor: `var(--mantine-color-${modelColor(item.model)}-${current?.page_id === item.page_id ? 6 : 2})`,
                display: "flex",
                alignItems: "center",
                justifyContent: "center",
              }}
            >
              {item.open_flags > 0 && (
                <Text size="xs" fw={700} c={current?.page_id === item.page_id ? "white" : undefined}>
                  {item.open_flags}
                </Text>
              )}
            </Box>
          ))}
        </Stack>

        <Box
          className="trx-queue-overlay"
          pos="absolute"
          top={0}
          left={0}
          w={220}
          p="xs"
          style={{
            zIndex: 100,
            backgroundColor: "var(--mantine-color-body)",
            border: "1px solid var(--mantine-color-default-border)",
            borderRadius: 4,
            boxShadow: "var(--mantine-shadow-md)",
          }}
        >
          <Title order={4}>Queue ({queue.length})</Title>
          <ScrollArea.Autosize mah={600}>{queueList}</ScrollArea.Autosize>
        </Box>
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

          <Box pos="relative" flex={1} style={{ minHeight: imgRenderedSize?.h ?? undefined }}>
            {lines.map((line, i) => {
              const lineFlags = flags.filter((f) => f.line === line.n);
              const top = lineTops[line.n] ?? (line.y !== null && scale !== null ? line.y * scale : null);
              const isEditing = editingLineN === line.n;

              let content: React.ReactNode = line.text;
              if (!isEditing && lineFlags.length) {
                const { segments, unlocated } = layoutLineFlags(line.text, lineFlags);
                content = (
                  <>
                    {segments.map((seg, idx) =>
                      seg.flag ? (
                        <FlagPopover
                          key={seg.flag.id}
                          flag={seg.flag}
                          isOpen={activeFlagId === seg.flag.id}
                          onOpenChange={(open) => setActiveFlagId(open ? seg.flag!.id : null)}
                          onResolve={(replacement) => resolveFlag(seg.flag!, replacement)}
                        />
                      ) : (
                        <span key={idx}>{seg.text}</span>
                      )
                    )}
                    {unlocated.map((flag) => (
                      <FlagPopover
                        key={flag.id}
                        flag={flag}
                        label={<>&nbsp;⚠&nbsp;{flag.text}&nbsp;</>}
                        isOpen={activeFlagId === flag.id}
                        onOpenChange={(open) => setActiveFlagId(open ? flag.id : null)}
                        onResolve={(replacement) => resolveFlag(flag, replacement)}
                      />
                    ))}
                  </>
                );
              }

              return (
                <Box
                  key={line.n}
                  ref={(el: HTMLDivElement | null) => (lineBoxRefs.current[line.n] = el)}
                  pos={top !== null ? "absolute" : "static"}
                  style={{ top: top ?? undefined, marginTop: line.new_paragraph && i > 0 ? 10 : 0, width: "100%" }}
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
                      styles={{ input: { fontFamily: "monospace", fontSize: fontSizePx, minHeight: "unset", height: "auto" } }}
                    />
                  ) : (
                    <Text
                      style={{
                        fontFamily: "monospace",
                        fontSize: fontSizePx,
                        lineHeight: LINE_HEIGHT_RATIO,
                        cursor: "text",
                        paddingBlock: LINE_PADDING_BLOCK,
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
