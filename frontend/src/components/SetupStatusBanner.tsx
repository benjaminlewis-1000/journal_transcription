import { Alert, Button, Group, List, Modal, Stack, Text, Title } from "@mantine/core";
import { IconAlertTriangle } from "@tabler/icons-react";
import { useState } from "react";
import { useNavigate } from "react-router-dom";
import { useSetupStatus } from "../context/SetupStatusContext";

/** Surfaces what's still missing (credentials, no projects yet) instead
 * of letting it fail silently the first time someone tries to use the
 * feature it blocks. Issue list comes from `SetupStatusContext`, which
 * any action that resolves an issue re-fetches immediately — this
 * component just renders whatever that context currently holds, admin
 * gating included (the provider itself clears issues for a non-admin).
 */
export default function SetupStatusBanner() {
  const { issues } = useSetupStatus();
  const [open, setOpen] = useState(false);
  const [dismissed, setDismissed] = useState(false);
  const navigate = useNavigate();

  if (issues.length === 0 || dismissed) return null;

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
                    onClick={() => {
                      setOpen(false);
                      navigate(issue.action!.to);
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
    </>
  );
}
