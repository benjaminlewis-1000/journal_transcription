import { Badge, Button, Card, SimpleGrid, Stack, Text, Title } from "@mantine/core";
import { notifications } from "@mantine/notifications";
import { useCallback, useEffect, useState } from "react";
import { useParams } from "react-router-dom";
import { api, FailedPageItem } from "../api/client";
import { pageNumber } from "../utils/pageNumber";

export default function FailedPages() {
  const { projectId } = useParams();
  const [items, setItems] = useState<FailedPageItem[]>([]);
  const [loaded, setLoaded] = useState(false);
  // Confirmed live (2026-12-14): a page can fail transcription with its
  // image file genuinely missing from disk by the time anyone looks at
  // Failed Pages -- without this, that renders as a plain broken-image
  // icon with no indication of why, which is exactly the "why is this
  // failing" question this screen exists to answer.
  const [missingImages, setMissingImages] = useState<Set<string>>(new Set());

  const reload = useCallback(() => {
    if (!projectId) return;
    api.failedPages(projectId).then((data) => {
      setItems(data);
      setLoaded(true);
    });
  }, [projectId]);

  useEffect(reload, [reload]);

  const retry = (item: FailedPageItem) => {
    if (!projectId) return;
    const send = item.kind === "vision" ? api.retryVisionOcr : api.retryTranscription;
    send(projectId, item.page_id).then(() => {
      notifications.show({ message: `${item.notebook_label}, page ${pageNumber(item.seq)} queued for another attempt`, color: "green" });
      reload();
    });
  };

  return (
    <Stack gap="md" p="md">
      <Title order={3}>Failed pages</Title>
      <Text size="sm" c="dimmed">
        Pages whose transcription or Vision OCR failed 3 times and won't be retried automatically anymore. Fix
        whatever caused it (if anything's fixable) and retry, or leave it -- it won't block anything else.
      </Text>
      {loaded && items.length === 0 && (
        <Text size="sm" c="dimmed">
          Nothing failed right now.
        </Text>
      )}
      <SimpleGrid cols={{ base: 1, sm: 2, lg: 3 }}>
        {items.map((item) => (
          <Card key={`${item.kind}-${item.page_id}`} withBorder padding="xs">
            <Card.Section>
              {missingImages.has(item.page_id) ? (
                <Stack align="center" justify="center" gap={2} style={{ width: "100%", height: 160, background: "#eee" }}>
                  <Text size="xs" c="dimmed">
                    Image file missing
                  </Text>
                </Stack>
              ) : (
                <img
                  src={`/api/projects/${projectId}/pages/${item.page_id}/image`}
                  alt={`${item.notebook_label} page ${pageNumber(item.seq)}`}
                  style={{ width: "100%", height: 160, objectFit: "contain", background: "#eee" }}
                  onError={() => setMissingImages((prev) => new Set(prev).add(item.page_id))}
                />
              )}
            </Card.Section>
            <Stack gap={4} mt={4}>
              <Text size="xs" c="dimmed" truncate>
                {item.notebook_label} · page {pageNumber(item.seq)}
              </Text>
              <Badge size="xs" color="red" variant="light" w="fit-content">
                {item.kind === "vision" ? "Vision OCR" : "Transcription"} · {item.attempts} attempt
                {item.attempts !== 1 ? "s" : ""}
              </Badge>
              <Text size="xs" c="red">
                {item.last_error ?? "(no error detail recorded)"}
              </Text>
              <Button size="compact-xs" variant="default" onClick={() => retry(item)}>
                Retry
              </Button>
            </Stack>
          </Card>
        ))}
      </SimpleGrid>
    </Stack>
  );
}
