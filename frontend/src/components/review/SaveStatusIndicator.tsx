import { Button, Group, Text } from "@mantine/core";
import type { SaveStatus } from "../../utils/pageTextSaver";

// The review screen's "Saving… / All changes saved / Not saved" note.
// Moved here unchanged from pages/TranscriptionReview.tsx (audit #50).

export default function SaveStatusIndicator({
  state,
  onRetry,
}: {
  state: { status: SaveStatus; message?: string; pageId?: string };
  onRetry: () => void;
}) {
  switch (state.status) {
    case "saving":
      return (
        <Text size="sm" c="dimmed" data-testid="save-status">
          Saving…
        </Text>
      );
    case "saved":
      return (
        <Text size="sm" c="dimmed" data-testid="save-status">
          All changes saved
        </Text>
      );
    case "retrying":
      return (
        <Group gap={6} wrap="nowrap" data-testid="save-status">
          <Text size="sm" c="orange" title={state.message}>
            Not saved, retrying…
          </Text>
          <Button size="compact-xs" variant="light" color="orange" onClick={onRetry}>
            Retry now
          </Button>
        </Group>
      );
    case "failed":
      return (
        <Text size="sm" c="red" maw={360} data-testid="save-status">
          Couldn't save page {state.pageId?.slice(0, 8)}: {state.message}
        </Text>
      );
    default:
      return null;
  }
}
