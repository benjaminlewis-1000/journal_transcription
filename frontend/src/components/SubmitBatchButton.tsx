import { Alert, Button, Group, Text } from "@mantine/core";
import { notifications } from "@mantine/notifications";
import { IconAlertTriangle, IconSend } from "@tabler/icons-react";
import { useEffect, useState } from "react";
import { api } from "../api/client";

/** Submits whatever's `reviewed_ready` for a project to the Batch API --
 * holds below the admin's configured minimum (unless forced), and is a
 * no-op entirely while transcription_enabled is off, matching the
 * backend's own gate (not just hidden here, since the server enforces
 * it too). `ready` alone is never enough to submit on -- only pages
 * whose scan a human has actually reviewed count (see
 * Scan.human_reviewed / submit_ready_pages), so a project can show
 * pages "ready" with nothing yet submittable.
 */
export default function SubmitBatchButton({ projectId }: { projectId: string }) {
  const [ready, setReady] = useState<{ ready: number; reviewed_ready: number; min_pages: number; transcription_enabled: boolean } | null>(
    null
  );
  const [submitting, setSubmitting] = useState(false);
  const [held, setHeld] = useState<{ pages: number; min_pages: number } | null>(null);

  const reload = () => api.readyCount(projectId).then(setReady);
  useEffect(() => {
    reload();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [projectId]);

  if (!ready || !ready.transcription_enabled || ready.ready === 0) return null;

  if (ready.reviewed_ready === 0) {
    return (
      <Text size="xs" c="dimmed">
        {ready.ready} page{ready.ready === 1 ? "" : "s"} ready, but none reviewed yet — review splits before they can be submitted.
      </Text>
    );
  }

  const submit = (force: boolean) => {
    setSubmitting(true);
    api
      .submitBatch(projectId, { force })
      .then((result) => {
        if (result.held) {
          setHeld({ pages: result.pages, min_pages: result.min_pages ?? ready.min_pages });
          return;
        }
        setHeld(null);
        notifications.show({
          message: `Submitted ${result.pages} page${result.pages === 1 ? "" : "s"} across ${result.batches.length} batch${result.batches.length === 1 ? "" : "es"}`,
          color: "green",
        });
        reload();
      })
      .catch((err: Error) => notifications.show({ message: err.message, color: "red", icon: <IconAlertTriangle size={16} /> }))
      .finally(() => setSubmitting(false));
  };

  return (
    <Group gap="xs" align="center">
      <Text size="xs" c="dimmed">
        {ready.reviewed_ready} page{ready.reviewed_ready === 1 ? "" : "s"} reviewed &amp; ready
      </Text>
      <Button size="xs" variant="light" leftSection={<IconSend size={14} />} onClick={() => submit(false)} loading={submitting}>
        Submit batch
      </Button>
      {held && (
        <Alert color="yellow" icon={<IconAlertTriangle size={14} />} py={4}>
          Only {held.pages}/{held.min_pages} pages ready — submitting now may not be an efficient batch.{" "}
          <Button size="compact-xs" color="yellow" variant="filled" onClick={() => submit(true)} loading={submitting}>
            Submit anyway
          </Button>
        </Alert>
      )}
    </Group>
  );
}
