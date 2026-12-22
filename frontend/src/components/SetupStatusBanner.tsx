import { Alert, Button, Group, List, Modal, Stack, Text, Title } from "@mantine/core";
import { notifications } from "@mantine/notifications";
import { IconAlertTriangle } from "@tabler/icons-react";
import { useState } from "react";
import { useNavigate } from "react-router-dom";
import { api } from "../api/client";
import { SetupAction, useSetupStatus } from "../context/SetupStatusContext";

/** Surfaces what's still missing (credentials, no projects yet) instead
 * of letting it fail silently the first time someone tries to use the
 * feature it blocks. Issue list comes from `SetupStatusContext`, which
 * any action that resolves an issue re-fetches immediately — this
 * component just renders whatever that context currently holds, admin
 * gating included (the provider itself clears issues for a non-admin).
 */
export default function SetupStatusBanner() {
  const { issues, refresh } = useSetupStatus();
  const [open, setOpen] = useState(false);
  const [dismissed, setDismissed] = useState(false);
  const [asking, setAsking] = useState<Extract<SetupAction, { post: string }> | null>(null);
  const [running, setRunning] = useState(false);
  const navigate = useNavigate();

  if (issues.length === 0 || dismissed) return null;

  const runAction = (action: Extract<SetupAction, { post: string }>) => {
    setRunning(true);
    api
      .runSetupAction(action.post)
      .then(() => {
        notifications.show({ message: `${action.label}: done`, color: "green" });
        setAsking(null);
        refresh();
      })
      .catch((err: Error) => notifications.show({ message: err.message, color: "red", icon: <IconAlertTriangle size={16} /> }))
      .finally(() => setRunning(false));
  };

  const errorCount = issues.filter((i) => i.severity === "error").length;

  return (
    <>
      <Alert
        color={errorCount > 0 ? "red" : "yellow"}
        icon={<IconAlertTriangle size={18} />}
        mb="lg"
        withCloseButton
        closeButtonLabel="Close"
        onClose={() => setDismissed(true)}
        title={`${issues.length} setup issue${issues.length > 1 ? "s" : ""} need${issues.length > 1 ? "" : "s"} attention${errorCount > 0 ? ` (${errorCount} blocking)` : ""}`}
      >
        <Button size="xs" variant="light" onClick={() => setOpen(true)}>
          View details
        </Button>
      </Alert>

      <Modal opened={open} onClose={() => setOpen(false)} title="Setup issues" size="lg">
        <Stack gap="lg">
          {issues.map((issue) => (
            <Stack
              key={issue.id}
              gap={4}
              pl="sm"
              style={{ borderLeft: `4px solid var(--mantine-color-${issue.severity === "error" ? "red" : "yellow"}-6)` }}
            >
              <Title order={4}>{issue.title}</Title>
              <Text size="sm" c="dimmed">
                {issue.detail}
              </Text>
              <List size="sm" type="ordered">
                {issue.steps.map((step, i) => (
                  <List.Item key={i}>{step}</List.Item>
                ))}
              </List>
              {issue.action && (
                <Group>
                  <Button
                    size="xs"
                    color={"post" in issue.action ? "red" : undefined}
                    onClick={() => {
                      const action = issue.action!;
                      if ("post" in action) {
                        setAsking(action);
                        return;
                      }
                      setOpen(false);
                      navigate(action.to);
                    }}
                  >
                    {issue.action.label}
                  </Button>
                </Group>
              )}
            </Stack>
          ))}
        </Stack>
      </Modal>

      <Modal opened={asking !== null} onClose={() => setAsking(null)} title={asking?.label} size="md">
        <Stack>
          <Text size="sm">{asking?.confirm}</Text>
          <Group justify="flex-end">
            <Button variant="default" onClick={() => setAsking(null)}>
              Cancel
            </Button>
            <Button color="red" loading={running} onClick={() => asking && runAction(asking)}>
              {asking?.label}
            </Button>
          </Group>
        </Stack>
      </Modal>
    </>
  );
}
