import { Alert, Button, Group, Text } from "@mantine/core";
import { notifications } from "@mantine/notifications";
import { IconAlertTriangle, IconSend } from "@tabler/icons-react";
import { useEffect, useState } from "react";
import { api } from "../api/client";

const READY_COUNT_POLL_MS = 15_000;

/** Submits whatever's `reviewed_ready` for a project, via whichever
 * engine the admin has configured (journal_default_engine) -- the Batch
 * API or claude -p, each with its own response shape (see
 * api.submitBatch). Holds below the admin's configured minimum (unless
 * forced); the button itself still renders while transcription_enabled
 * is off (so the counts stay visible -- they used to vanish entirely,
 * which hid exactly the information an admin needs before flipping that
 * switch on), it just can't be clicked. `ready` alone is never enough to
 * submit on -- only pages whose scan a human has actually reviewed count
 * (see Scan.human_reviewed / submit_ready_pages), so a project can show
 * pages "ready" with nothing yet submittable.
 */
export default function SubmitBatchButton({ projectId }: { projectId: string }) {
  const [ready, setReady] = useState<{
    ready: number;
    deferred: number;
    reviewed_ready: number;
    min_pages: number;
    transcription_enabled: boolean;
  } | null>(null);
  const [submitting, setSubmitting] = useState(false);
  const [held, setHeld] = useState<{ pages: number; min_pages: number } | null>(null);

  const reload = () => api.readyCount(projectId).then(setReady);
  useEffect(() => {
    reload();
    // Keeps the count live while Split Review or the worker's own
    // auto-submit/auto-discovery ticks change it in the background --
    // confirmed as a real gap: this used to only ever fetch once on
    // mount, so an admin reviewing splits in another tab had to reload
    // the whole page to see the count here catch up. Only while the
    // window is in view, like every background poll (CLAUDE.md), and
    // once more on coming back to it.
    const reloadIfVisible = () => {
      if (document.visibilityState === "visible") reload();
    };
    const interval = setInterval(reloadIfVisible, READY_COUNT_POLL_MS);
    document.addEventListener("visibilitychange", reloadIfVisible);
    return () => {
      clearInterval(interval);
      document.removeEventListener("visibilitychange", reloadIfVisible);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [projectId]);

  if (!ready || (ready.ready === 0 && ready.deferred === 0)) return null;

  // `deferred` pages (covers/doodles) stay at status="ready" forever but
  // are excluded from both `ready` and `reviewed_ready` -- see
  // ready-count's own docstring. Surfaced here so "N reviewed & ready"
  // doesn't silently drop them with no explanation for where they went.
  const deferredNote = ready.deferred > 0 && (
    <Text size="xs" c="dimmed">
      ({ready.deferred} deferred page{ready.deferred === 1 ? "" : "s"} excluded, won't be submitted)
    </Text>
  );

  if (ready.ready === 0) {
    return deferredNote;
  }

  if (ready.reviewed_ready === 0) {
    return (
      <Group gap="xs" align="center">
        <Text size="xs" c="dimmed">
          {ready.ready} page{ready.ready === 1 ? "" : "s"} ready, but none reviewed yet — review splits before they can be submitted.
        </Text>
        {deferredNote}
      </Group>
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
        // A response shape per engine: "batches" (the Batch API, async);
        // "sending" (claude -p: answered at once, the pages sent one at a
        // time after -- the count above drops as each finishes, from its
        // own 15 s refresh; audit #39); "done"/"skipped" (claude -p, from an
        // api older than that).
        const message =
          "batches" in result
            ? `Submitted ${result.pages} page${result.pages === 1 ? "" : "s"} across ${result.batches.length} batch${result.batches.length === 1 ? "" : "es"}`
            : "sending" in result
              ? `Sending ${result.sending} page${result.sending === 1 ? "" : "s"} via claude -p, one at a time. The count here goes down as each one finishes.`
              : `Transcribed ${result.done}/${result.pages} page${result.pages === 1 ? "" : "s"} via claude -p${result.skipped ? `, ${result.skipped} skipped` : ""}${result.usage_limit_hit ? " (stopped early: hit Pro usage limit)" : ""}`;
        notifications.show({ message, color: "green" });
        reload();
      })
      .catch((err: Error) => notifications.show({ message: err.message, color: "red", icon: <IconAlertTriangle size={16} /> }))
      .finally(() => setSubmitting(false));
  };

  return (
    <Group gap="xs" align="center">
      <Text size="xs" c="dimmed">
        {ready.reviewed_ready} page{ready.reviewed_ready === 1 ? "" : "s"} reviewed &amp; ready
        {!ready.transcription_enabled && " (transcription is turned off in Settings -- won't submit until it's on)"}
      </Text>
      {deferredNote}
      <Button
        size="xs"
        variant="light"
        leftSection={<IconSend size={14} />}
        onClick={() => submit(false)}
        loading={submitting}
        disabled={!ready.transcription_enabled}
      >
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
