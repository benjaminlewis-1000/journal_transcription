import { Button, Divider, Stack, Text, Title } from "@mantine/core";
import { IconRefresh } from "@tabler/icons-react";
import { useEffect, useState } from "react";
import { useParams } from "react-router-dom";
import { api } from "../api/client";

export default function EntryReader() {
  const { projectId, notebookId } = useParams();
  const [entries, setEntries] = useState<{ id: string; date: string | null; date_source: string; text: string }[]>([]);

  const reload = () => {
    if (!projectId || !notebookId) return;
    api.listEntries(projectId, notebookId).then(setEntries);
  };

  useEffect(reload, [projectId, notebookId]);

  if (!projectId || !notebookId) return null;

  return (
    <Stack gap="lg">
      <Title order={2}>Entries</Title>
      <Button
        variant="light"
        w="fit-content"
        leftSection={<IconRefresh size={16} />}
        onClick={() => api.stitch(projectId, notebookId).then(reload)}
      >
        Re-stitch from current pages
      </Button>
      <Stack gap="xl">
        {entries.map((entry) => (
          <Stack key={entry.id} gap={4}>
            <Title order={4}>
              {entry.date ?? "(undated)"}{" "}
              <Text span size="sm" c="dimmed">
                {entry.date_source}
              </Text>
            </Title>
            <Text style={{ whiteSpace: "pre-wrap" }}>{entry.text}</Text>
            <Divider mt="md" />
          </Stack>
        ))}
      </Stack>
    </Stack>
  );
}
