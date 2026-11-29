import { Box, Button, Divider, Group, ScrollArea, Stack, Switch, Text, Title } from "@mantine/core";
import { notifications } from "@mantine/notifications";
import { IconRefresh } from "@tabler/icons-react";
import { useEffect, useState } from "react";
import { useParams } from "react-router-dom";
import { api, Entry } from "../api/client";

function entryAnchorId(entryId: string): string {
  return `entry-${entryId}`;
}

// Assessment-only: a colored "|" at each page boundary within an
// entry's text (see Entry.page_breaks), so a human can tell which page
// an inferred/undated stretch actually came from -- e.g. to sanity-
// check a date that got propagated forward across several pages.
// Toggled off by default; never affects export, which reads page_text
// directly and knows nothing about this.
function renderEntryText(entry: Entry, showBreaks: boolean): React.ReactNode {
  if (!showBreaks || !entry.page_breaks || entry.page_breaks.length === 0) {
    return entry.text;
  }
  const sorted = [...entry.page_breaks].sort((a, b) => a.offset - b.offset);
  const parts: React.ReactNode[] = [];
  let cursor = 0;
  sorted.forEach((brk, i) => {
    parts.push(entry.text.slice(cursor, brk.offset));
    parts.push(
      <Text
        key={i}
        span
        c="red"
        fw={700}
        title={brk.page_seq !== null ? `New page here (page ${brk.page_seq})` : "New page here"}
        style={{ cursor: "help" }}
      >
        {" | "}
      </Text>
    );
    cursor = brk.offset;
  });
  parts.push(entry.text.slice(cursor));
  return parts;
}

export default function EntryReader() {
  const { projectId, notebookId } = useParams();
  const [entries, setEntries] = useState<Entry[]>([]);
  const [showBreaks, setShowBreaks] = useState(false);
  const [stitching, setStitching] = useState(false);

  const reload = () => {
    if (!projectId || !notebookId) return;
    api.listEntries(projectId, notebookId).then(setEntries);
  };

  useEffect(reload, [projectId, notebookId]);

  const restitch = () => {
    if (!projectId || !notebookId) return;
    setStitching(true);
    api
      .stitch(projectId, notebookId)
      .then((result) => {
        notifications.show({ message: `Stitched ${result.entries} entries`, color: "green" });
        reload();
      })
      .finally(() => setStitching(false));
  };

  if (!projectId || !notebookId) return null;

  return (
    <Group align="flex-start" gap="lg" wrap="nowrap">
      <Stack gap="lg" style={{ flex: 1, minWidth: 0 }}>
        <Title order={2}>Entries</Title>
        <Group gap="sm">
          <Button variant="light" w="fit-content" leftSection={<IconRefresh size={16} />} onClick={restitch} loading={stitching}>
            Re-stitch from current pages
          </Button>
          <Switch
            label="Show page breaks"
            checked={showBreaks}
            onChange={(e) => setShowBreaks(e.currentTarget.checked)}
          />
        </Group>
        <Stack gap="xl">
          {entries.map((entry) => (
            <Stack key={entry.id} gap={4} id={entryAnchorId(entry.id)}>
              <Title order={4}>
                {entry.date ?? "(undated)"}{" "}
                <Text span size="sm" c="dimmed">
                  {entry.date_source}
                </Text>
              </Title>
              <Text style={{ whiteSpace: "pre-wrap" }}>{renderEntryText(entry, showBreaks)}</Text>
              <Divider mt="md" />
            </Stack>
          ))}
        </Stack>
      </Stack>

      {/* Date navigation -- jumps straight to an entry instead of
          scrolling through potentially hundreds of them one at a time. */}
      {entries.length > 0 && (
        <Box style={{ position: "sticky", top: 16, flexShrink: 0, width: 160 }} visibleFrom="sm">
          <Text size="xs" fw={600} c="dimmed" mb={4}>
            Jump to date
          </Text>
          <ScrollArea.Autosize mah="80vh">
            <Stack gap={2}>
              {entries.map((entry) => (
                <Text
                  key={entry.id}
                  component="a"
                  href={`#${entryAnchorId(entry.id)}`}
                  size="xs"
                  c={entry.date ? undefined : "dimmed"}
                >
                  {entry.date ?? "(undated)"}
                </Text>
              ))}
            </Stack>
          </ScrollArea.Autosize>
        </Box>
      )}
    </Group>
  );
}
