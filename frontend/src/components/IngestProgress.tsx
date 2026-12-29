import { Alert, Progress, Text } from "@mantine/core";
import { IconAlertTriangle, IconCheck } from "@tabler/icons-react";
import { IngestStatus } from "../api/client";
import { formatInTimezone } from "../utils/time";

function phaseLabel(status: IngestStatus): string {
  if (status.phase === "listing") return "Walking through folders...";
  if (status.phase === "adding") {
    const found = status.total_files !== null ? `Found ${status.total_files} file${status.total_files === 1 ? "" : "s"}. ` : "";
    return `${found}Adding to database... (${status.processed_files}/${status.total_files ?? "?"})`;
  }
  if (status.phase === "scoring") {
    return `Finding page splits... (${status.processed_files}/${status.total_files ?? "?"})`;
  }
  return "Done";
}

/** Renders whatever `useIngestStatus` currently has -- a live phase/count
 * while running, a green summary once done (when, in the viewer's
 * `timezone` once it's known: with Drive checked once a day, that's worth
 * seeing), or a clear error (not just logged server-side) if it failed.
 * `null` renders nothing, not a blank loading state, since "no ingest has
 * ever run for this project" is a normal, common case.
 */
export default function IngestProgress({ status, timezone }: { status: IngestStatus | null; timezone?: string | null }) {
  if (!status) return null;

  if (status.status === "failed") {
    return (
      <Alert color="red" icon={<IconAlertTriangle size={16} />} py={6}>
        Ingest failed: {status.error}
      </Alert>
    );
  }

  if (status.status === "done") {
    const when = status.finished_at && timezone ? ` ${formatInTimezone(status.finished_at, timezone)}` : "";
    const found =
      status.added_count === 0 ? "nothing new" : `added ${status.added_count} new scan${status.added_count === 1 ? "" : "s"}`;
    return (
      <>
        <Text size="xs" c="green">
          <IconCheck size={12} style={{ verticalAlign: "middle" }} /> Checked{when}: {found}
        </Text>
        {status.changed_files.length > 0 && (
          <Alert color="yellow" icon={<IconAlertTriangle size={16} />} py={6} mt={4}>
            {status.changed_files.length} file{status.changed_files.length === 1 ? "" : "s"} changed since last
            ingest: {status.changed_files.join(", ")}. The existing page(s) were left untouched -- review before
            deciding whether to replace them.
          </Alert>
        )}
      </>
    );
  }

  const percent = status.total_files ? Math.round((status.processed_files / status.total_files) * 100) : 0;
  return (
    <>
      <Text size="xs" c="dimmed">
        {phaseLabel(status)}
      </Text>
      {(status.phase === "adding" || status.phase === "scoring") && <Progress value={percent} size="sm" animated />}
    </>
  );
}
