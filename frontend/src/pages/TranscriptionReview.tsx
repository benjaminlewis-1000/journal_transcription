import { Badge, Button, Card, Group, NavLink, ScrollArea, Stack, Text, Textarea, Title } from "@mantine/core";
import { useEffect, useState } from "react";
import { useParams } from "react-router-dom";
import { api, ReviewPage } from "../api/client";
import { useActivityHeartbeat } from "../hooks/useActivityHeartbeat";

export default function TranscriptionReview() {
  const { projectId } = useParams();
  const [queue, setQueue] = useState<{ page_id: string; open_flags: number }[]>([]);
  const [current, setCurrent] = useState<ReviewPage | null>(null);
  const [text, setText] = useState("");
  useActivityHeartbeat(projectId ?? null);

  useEffect(() => {
    if (!projectId) return;
    api.reviewQueue(projectId).then(setQueue);
  }, [projectId]);

  const openPage = (pageId: string) => {
    if (!projectId) return;
    api.getPage(projectId, pageId).then((p) => {
      setCurrent(p);
      setText(p.text ?? "");
    });
  };

  const save = () => {
    if (!projectId || !current) return;
    api.updatePageText(projectId, current.page_id, text).then(() => {
      setQueue((q) => q.filter((item) => item.page_id !== current.page_id));
      setCurrent(null);
    });
  };

  const acceptFlag = (spanId: string, altIndex?: number) => {
    if (!projectId || !current) return;
    api.resolveFlag(projectId, current.page_id, spanId, altIndex).then(() => openPage(current.page_id));
  };

  if (!projectId) return null;

  return (
    <Group align="flex-start" gap="xl" wrap="nowrap">
      <Stack w={240} gap="xs">
        <Title order={4}>Queue ({queue.length})</Title>
        <ScrollArea.Autosize mah={600}>
          <Stack gap={2}>
            {queue.map((item) => (
              <NavLink
                key={item.page_id}
                label={item.page_id.slice(0, 8)}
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
        <Group align="flex-start" gap="xl" flex={1} wrap="nowrap">
          <img
            src={`/api/projects/${projectId}/pages/${current.page_id}/image`}
            alt="scan"
            style={{ maxWidth: "45%", border: "1px solid var(--mantine-color-gray-4)", borderRadius: 4 }}
          />
          <Stack flex={1} gap="md">
            <Textarea
              value={text}
              onChange={(e) => setText(e.target.value)}
              autosize
              minRows={16}
              styles={{ input: { fontFamily: "monospace" } }}
            />
            <Button onClick={save} w="fit-content">
              Save
            </Button>

            <Title order={4}>Flags</Title>
            <Stack gap="sm">
              {current.flags
                .filter((f) => f.status === "open")
                .map((flag) => (
                  <Card key={flag.id} withBorder padding="sm">
                    <Text size="sm">
                      Line {flag.line}: <Text span fw={600}>{flag.text}</Text> — {flag.reason}
                    </Text>
                    <Group gap="xs" mt="xs">
                      <Button size="xs" variant="light" onClick={() => acceptFlag(flag.id)}>
                        Accept as-is
                      </Button>
                      {flag.alts.map((alt, i) => (
                        <Button key={alt} size="xs" variant="outline" onClick={() => acceptFlag(flag.id, i)}>
                          Use "{alt}"
                        </Button>
                      ))}
                    </Group>
                  </Card>
                ))}
            </Stack>
          </Stack>
        </Group>
      )}
    </Group>
  );
}
