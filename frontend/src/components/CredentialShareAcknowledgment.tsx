import { Button, Checkbox, Group, Modal, Stack, Text } from "@mantine/core";
import { useState } from "react";

interface CredentialShareAcknowledgmentProps {
  opened: boolean;
  fileName: string;
  onCancel: () => void;
  onConfirm: () => void;
}

/** Shown right before a Google credential upload actually goes through --
 * not just documentation on the page, since this is a real, easy-to-get-
 * wrong fact about the credential being uploaded: it's shared across
 * every project this admin creates and everyone (including other admins)
 * invited into those projects, not scoped per-project or per-person. The
 * backend enforces the acknowledgment too (see app/routers/settings.py),
 * so this modal is the actual UX for a requirement that exists either way.
 */
export default function CredentialShareAcknowledgment({
  opened,
  fileName,
  onCancel,
  onConfirm,
}: CredentialShareAcknowledgmentProps) {
  const [acknowledged, setAcknowledged] = useState(false);

  const confirm = () => {
    onConfirm();
    setAcknowledged(false);
  };

  const cancel = () => {
    onCancel();
    setAcknowledged(false);
  };

  return (
    <Modal opened={opened} onClose={cancel} title="This credential will be shared" size="md">
      <Stack gap="md">
        <Text size="sm">
          Uploading <Text span fw={600}>{fileName}</Text> will make it the one Google credential for{" "}
          <Text span fw={600}>everything you own in this app</Text> — every project you create now or in the
          future, and every person (including another admin) you invite into those projects uses this same
          credential. It is not scoped per-project or per-person.
        </Text>
        <Text size="sm" c="dimmed">
          If you meant to use a different credential for a specific project, or want a genuinely separate
          credential from another admin's, upload a different file, or have that admin upload their own under their
          own account.
        </Text>
        <Checkbox
          label="I understand this credential is shared across everything I own in this app"
          checked={acknowledged}
          onChange={(e) => setAcknowledged(e.target.checked)}
        />
        <Group justify="flex-end">
          <Button variant="default" onClick={cancel}>
            Cancel
          </Button>
          <Button onClick={confirm} disabled={!acknowledged}>
            Upload
          </Button>
        </Group>
      </Stack>
    </Modal>
  );
}
