import { Badge, Box, Button, Group, NavLink, Popover, ScrollArea, Stack, Text, TextInput, Title } from "@mantine/core";
import { useEffect, useRef, useState } from "react";
import { useParams } from "react-router-dom";
import { api, ReviewFlag, ReviewLine, ReviewPage } from "../api/client";
import { useActivityHeartbeat } from "../hooks/useActivityHeartbeat";

const FLAG_COLOR: Record<string, string> = {
  open: "yellow",
  active: "blue",
  resolved: "green",
};

/** Finds the first occurrence of `flag.text` within `lineText` and
 * returns the three pieces around it (before/match/after) so the
 * caller can render the match highlighted -- or null if the flagged
 * text no longer appears verbatim (e.g. the line has since been
 * edited), in which case nothing is highlighted rather than guessed at.
 */
function splitOnFlag(lineText: string, flagText: string): [string, string, string] | null {
  const idx = lineText.indexOf(flagText);
  if (idx === -1) return null;
  return [lineText.slice(0, idx), lineText.slice(idx, idx + flagText.length), lineText.slice(idx + flagText.length)];
}

function FlagPopover({
  flag,
  isOpen,
  onOpenChange,
  onResolve,
}: {
  flag: ReviewFlag;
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
          {flag.text}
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
  useActivityHeartbeat(projectId ?? null);

  useEffect(() => {
    if (!projectId) return;
    api.reviewQueue(projectId).then(setQueue);
  }, [projectId]);

  const openPage = (pageId: string) => {
    if (!projectId) return;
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

  if (!projectId) return null;

  const scale = imgNaturalSize && imgRenderedSize ? imgRenderedSize.h / imgNaturalSize.h : null;
  const scaleX = imgNaturalSize && imgRenderedSize ? imgRenderedSize.w / imgNaturalSize.w : null;

  return (
    <Group align="flex-start" gap="xl" wrap="nowrap">
      <Stack w={200} gap="xs">
        <Title order={4}>Queue ({queue.length})</Title>
        <ScrollArea.Autosize mah={600}>
          <Stack gap={2}>
            {queue.map((item) => (
              <NavLink
                key={item.page_id}
                label={item.page_id.slice(0, 8)}
                description={item.model ?? undefined}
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
        </ScrollArea.Autosize>
      </Stack>

      {current && (
        <Stack flex={1} gap="xs">
          {current.model && (
            <Badge size="sm" variant="light" color="gray" style={{ alignSelf: "flex-start" }}>
              Transcribed with {current.model}
              {current.engine ? ` (${current.engine})` : ""}
            </Badge>
          )}
          <Group align="flex-start" gap="xl" wrap="nowrap">
          <Box pos="relative" style={{ flex: "0 0 45%" }}>
            <img
              ref={imgRef}
              src={`/api/projects/${projectId}/pages/${current.page_id}/image`}
              alt="scan"
              style={{ width: "100%", display: "block", border: "1px solid var(--mantine-color-gray-4)", borderRadius: 4 }}
              onLoad={(e) => {
                const el = e.currentTarget;
                setImgNaturalSize({ w: el.naturalWidth, h: el.naturalHeight });
                setImgRenderedSize({ w: el.clientWidth, h: el.clientHeight });
              }}
            />
            {scale !== null &&
              scaleX !== null &&
              flags.map((f) =>
                f.bbox ? (
                  <Box
                    key={f.id}
                    pos="absolute"
                    style={{
                      left: f.bbox.x0 * scaleX,
                      top: f.bbox.y0 * scale,
                      width: (f.bbox.x1 - f.bbox.x0) * scaleX,
                      height: (f.bbox.y1 - f.bbox.y0) * scale,
                      border: `2px solid var(--mantine-color-${
                        f.status !== "open" ? FLAG_COLOR.resolved : activeFlagId === f.id ? FLAG_COLOR.active : FLAG_COLOR.open
                      }-6)`,
                      borderRadius: 2,
                      pointerEvents: "none",
                    }}
                  />
                ) : null
              )}
          </Box>

          <Box pos="relative" flex={1} style={{ minHeight: imgRenderedSize?.h ?? undefined }}>
            {lines.map((line, i) => {
              const lineFlags = flags.filter((f) => f.line === line.n);
              const top = line.y !== null && scale !== null ? line.y * scale : null;
              const isEditing = editingLineN === line.n;

              let content: React.ReactNode = line.text;
              if (!isEditing && lineFlags.length) {
                // Only highlight the first matching flag per line to keep
                // rendering simple -- multiple flags on one line still all
                // get fixed via "whole line" editing if needed.
                const flag = lineFlags[0];
                const split = splitOnFlag(line.text, flag.text);
                if (split) {
                  const [before, match, after] = split;
                  content = (
                    <>
                      {before}
                      <FlagPopover
                        flag={flag}
                        isOpen={activeFlagId === flag.id}
                        onOpenChange={(open) => setActiveFlagId(open ? flag.id : null)}
                        onResolve={(replacement) => resolveFlag(flag, replacement)}
                      />
                      {after}
                    </>
                  );
                }
              }

              return (
                <Box
                  key={line.n}
                  pos={top !== null ? "absolute" : "static"}
                  style={{ top: top ?? undefined, marginTop: line.new_paragraph && i > 0 ? 10 : 0, width: "100%" }}
                >
                  {isEditing ? (
                    <TextInput
                      autoFocus
                      value={line.text}
                      onChange={(e) => setLineText(line.n, e.currentTarget.value)}
                      onBlur={() => setEditingLineN(null)}
                      onKeyDown={(e) => e.key === "Enter" && setEditingLineN(null)}
                      size="xs"
                      styles={{ input: { fontFamily: "monospace" } }}
                    />
                  ) : (
                    <Text
                      size="sm"
                      style={{ fontFamily: "monospace", cursor: "text", minHeight: 24, paddingBlock: 2 }}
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
