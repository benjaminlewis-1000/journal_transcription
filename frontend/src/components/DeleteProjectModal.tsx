import { Alert, Button, Group, Modal, Stack, Text, TextInput } from "@mantine/core";
import { IconAlertTriangle } from "@tabler/icons-react";
import { useState } from "react";

interface DeleteProjectModalProps {
  opened: boolean;
  projectName: string;
  onCancel: () => void;
  onConfirm: () => void;
}

/** Irreversible: deletes the project and everything under it (notebooks,
 * scans, pages, transcriptions, entries, people, usage history -- see
 * app/services/project_delete.py). Typing the project's exact name is
 * the only thing standing between a click and that running -- the
 * backend checks the same match server-side too, not just this modal.
 */
export default function DeleteProjectModal({ opened, projectName, onCancel, onConfirm }: DeleteProjectModalProps) {
  const [typed, setTyped] = useState("");

  const close = () => {
    setTyped("");
    onCancel();
  };

  const confirm = () => {
    setTyped("");
    onConfirm();
  };

  return (
    <Modal opened={opened} onClose={close} title="Delete project">
      <Stack gap="md">
        <Alert color="red" icon={<IconAlertTriangle size={18} />}>
          This permanently deletes <Text span fw={600}>{projectName}</Text> and everything under it — notebooks,
          scans, pages, transcriptions, entries, and usage history. There's no undo.
        </Alert>
        <TextInput
          label={
            <>
              Type <Text span fw={600}>{projectName}</Text> to confirm
            </>
          }
          value={typed}
          onChange={(e) => setTyped(e.target.value)}
        />
        <Group justify="flex-end">
          <Button variant="default" onClick={close}>
            Cancel
          </Button>
          <Button color="red" onClick={confirm} disabled={typed !== projectName}>
            Delete permanently
          </Button>
        </Group>
      </Stack>
    </Modal>
  );
}
