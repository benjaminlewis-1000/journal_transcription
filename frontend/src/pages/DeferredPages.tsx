import { Button, Card, Checkbox, Group, SimpleGrid, Stack, Text, Title } from "@mantine/core";
import { notifications } from "@mantine/notifications";
import { useCallback, useEffect, useState } from "react";
import { useParams } from "react-router-dom";
import { api, DeferredPageItem } from "../api/client";
import { pageNumber } from "../utils/pageNumber";

export default function DeferredPages() {
  const { projectId } = useParams();
  const [items, setItems] = useState<DeferredPageItem[]>([]);
  const [loaded, setLoaded] = useState(false);

  const reload = useCallback(() => {
    if (!projectId) return;
    api.deferredPages(projectId).then((data) => {
      setItems(data);
      setLoaded(true);
    });
  }, [projectId]);

  useEffect(reload, [reload]);

  const unDefer = (item: DeferredPageItem) => {
    if (!projectId) return;
    api.deferPage(projectId, item.page_id, false).then(() => {
      notifications.show({ message: `${item.notebook_label}, page ${pageNumber(item.seq)} is back in the normal pipeline`, color: "green" });
      reload();
    });
  };

  const toggleIncludeImage = (item: DeferredPageItem, includeImage: boolean) => {
    if (!projectId) return;
    api.setIncludeImage(projectId, item.page_id, includeImage).then(reload);
  };

  return (
    <Stack gap="md" p="md">
      <Title order={3}>Deferred pages</Title>
      <Text size="sm" c="dimmed">
        Covers, doodles, and other pages marked "not journal content" from split review -- excluded from
        transcription, shown here instead of cluttering that queue. "Include image in exports" controls whether
        each one still appears as a plain image when building an EPUB; un-deferring sends a page back into the
        normal transcription pipeline.
      </Text>
      {loaded && items.length === 0 && (
        <Text size="sm" c="dimmed">
          Nothing deferred right now.
        </Text>
      )}
      <SimpleGrid cols={{ base: 2, sm: 3, md: 4, lg: 5 }}>
        {items.map((item) => (
          <Card key={item.page_id} withBorder padding="xs">
            <Card.Section>
              <img
                src={`/api/projects/${projectId}/pages/${item.page_id}/image`}
                alt={`${item.notebook_label} page ${pageNumber(item.seq)}`}
                style={{ width: "100%", height: 160, objectFit: "contain", background: "#eee" }}
              />
            </Card.Section>
            <Text size="xs" c="dimmed" mt={4} truncate>
              {item.notebook_label} · page {pageNumber(item.seq)}
            </Text>
            <Stack gap={4} mt={4}>
              <Checkbox
                size="xs"
                label="Include image in exports"
                checked={item.include_image}
                onChange={(e) => toggleIncludeImage(item, e.currentTarget.checked)}
              />
              <Group gap="xs">
                <Button size="compact-xs" variant="default" onClick={() => unDefer(item)}>
                  Un-defer (transcribe normally)
                </Button>
              </Group>
            </Stack>
          </Card>
        ))}
      </SimpleGrid>
    </Stack>
  );
}
