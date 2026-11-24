import { Button, Card, Kbd, Modal, SimpleGrid, Stack, Text, Title } from "@mantine/core";
import { useCallback, useEffect, useState } from "react";
import { useParams } from "react-router-dom";
import { api, SplitQueueItem } from "../api/client";
import { useActivityHeartbeat } from "../hooks/useActivityHeartbeat";

function scoreColor(score: number | null): string {
  if (score === null) return "gray";
  if (score >= 0.8) return "green";
  if (score >= 0.5) return "yellow";
  return "red";
}

function ScanImage({ projectId, item, height }: { projectId: string; item: SplitQueueItem; height: number | string }) {
  return (
    <div style={{ position: "relative", background: "#eee", height }}>
      <img
        src={`/api/projects/${projectId}/scans/${item.scan_id}/thumbnail`}
        alt={item.filename}
        style={{ width: "100%", height: "100%", objectFit: "contain" }}
      />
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

const HOTKEY_HINT = (
  <Text size="sm" c="dimmed">
    Shortcuts: <Kbd>A</Kbd> approve selected, <Kbd>↑</Kbd>/<Kbd>↓</Kbd> move, <Kbd>←</Kbd>/<Kbd>→</Kbd> nudge the split
    line.
  </Text>
);

export default function SplitReview() {
  const { projectId, notebookId } = useParams();
  const [items, setItems] = useState<SplitQueueItem[]>([]);
  const [selected, setSelected] = useState(0);
  const [expanded, setExpanded] = useState(false);
  useActivityHeartbeat(projectId ?? null);

  const reload = useCallback(() => {
    if (!projectId || !notebookId) return;
    api.splitQueue(projectId, notebookId).then(setItems);
  }, [projectId, notebookId]);

  useEffect(reload, [reload]);

  const nudge = (delta: number) => {
    const item = items[selected];
    if (!item || item.split_x === null || !projectId) return;
    const newX = item.split_x + delta;
    api.fixSplit(projectId, item.scan_id, newX).then(() => {
      setItems((prev) => prev.map((it, i) => (i === selected ? { ...it, split_x: newX } : it)));
    });
  };

  const approveSelectedRow = () => {
    const item = items[selected];
    if (!item || !projectId) return;
    api.approveSplit(projectId, item.scan_id).then(reload);
  };

  const markNotASpread = () => {
    const item = items[selected];
    if (!item || !projectId) return;
    api.fixLayout(projectId, item.scan_id, false).then(() => {
      setExpanded(false);
      reload();
    });
  };

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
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
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [items, selected]);

  if (!projectId || !notebookId) return null;

  const selectedItem = items[selected];

  return (
    <Stack gap="md">
      <Title order={2}>Split review</Title>
      <Text size="sm" c="dimmed">
        Sorted worst score first. Double-click a page to inspect it larger.
      </Text>
      {HOTKEY_HINT}
      <SimpleGrid cols={{ base: 2, sm: 3, md: 4, lg: 5 }} spacing="md">
        {items.map((item, i) => (
          <Card
            key={item.scan_id}
            withBorder
            padding="xs"
            onClick={() => setSelected(i)}
            onDoubleClick={() => {
              setSelected(i);
              setExpanded(true);
            }}
            style={{
              cursor: "pointer",
              borderColor: i === selected ? "var(--mantine-color-indigo-6)" : undefined,
              borderWidth: i === selected ? 2 : 1,
            }}
          >
            <Card.Section>
              <ScanImage projectId={projectId} item={item} height={160} />
            </Card.Section>
            <Text size="xs" c="dimmed" mt={4} truncate>
              {item.filename} · score {item.score?.toFixed(2) ?? "–"}
            </Text>
          </Card>
        ))}
      </SimpleGrid>

      <Modal opened={expanded} onClose={() => setExpanded(false)} size="xl" title={selectedItem?.filename}>
        <Stack gap="sm">
          {HOTKEY_HINT}
          {selectedItem && <ScanImage projectId={projectId} item={selectedItem} height={700} />}
          <Text size="xs" c="dimmed">
            Score {selectedItem?.score?.toFixed(2) ?? "–"}
          </Text>
          <Button variant="default" size="xs" onClick={markNotASpread} style={{ alignSelf: "flex-start" }}>
            This isn't actually a spread
          </Button>
        </Stack>
      </Modal>
    </Stack>
  );
}
