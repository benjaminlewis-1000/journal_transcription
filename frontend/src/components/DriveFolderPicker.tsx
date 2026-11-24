import { Anchor, Breadcrumbs, Button, Center, Group, Loader, Modal, Stack, Text, UnstyledButton } from "@mantine/core";
import { IconFolder } from "@tabler/icons-react";
import { useEffect, useState } from "react";
import { useNavigate } from "react-router-dom";
import { api } from "../api/client";

interface Crumb {
  id: string | null; // null = root ("shared with me")
  name: string;
}

interface DriveFolderPickerProps {
  opened: boolean;
  onClose: () => void;
  onSelect: (folder: { id: string; name: string }) => void;
}

/** Browsable picker over the folders shared with this app's configured
 * Drive identity -- starts at the shared-with-me root (a service
 * account's own "My Drive" is otherwise empty, so that's the only
 * reachable starting point) and lets you descend into subfolders via
 * breadcrumbs, rather than requiring a folder ID pasted from a URL.
 */
export default function DriveFolderPicker({ opened, onClose, onSelect }: DriveFolderPickerProps) {
  const [path, setPath] = useState<Crumb[]>([{ id: null, name: "Shared with me" }]);
  const [folders, setFolders] = useState<{ id: string; name: string }[]>([]);
  const [configured, setConfigured] = useState(true);
  const [loading, setLoading] = useState(true);
  const navigate = useNavigate();

  const current = path[path.length - 1];

  useEffect(() => {
    if (!opened) return;
    setLoading(true);
    api.listDriveFolders(current.id ?? undefined).then((result) => {
      setConfigured(result.configured);
      setFolders(result.configured ? result.folders : []);
      setLoading(false);
    });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [opened, current.id]);

  useEffect(() => {
    if (opened) setPath([{ id: null, name: "Shared with me" }]);
  }, [opened]);

  return (
    <Modal opened={opened} onClose={onClose} title="Choose a Drive folder" size="md">
      <Stack gap="md">
        {!configured ? (
          <Stack gap="xs" align="flex-start">
            <Text size="sm">Google Drive isn't configured yet.</Text>
            <Button
              size="xs"
              onClick={() => {
                onClose();
                navigate("/admin/settings");
              }}
            >
              Open Settings
            </Button>
          </Stack>
        ) : (
          <>
            <Breadcrumbs>
              {path.map((crumb, i) => (
                <Anchor key={crumb.id ?? "root"} size="sm" onClick={() => setPath(path.slice(0, i + 1))}>
                  {crumb.name}
                </Anchor>
              ))}
            </Breadcrumbs>

            {loading ? (
              <Center py="md">
                <Loader size="sm" />
              </Center>
            ) : folders.length === 0 ? (
              <Text size="sm" c="dimmed">
                No subfolders here.
              </Text>
            ) : (
              <Stack gap={2}>
                {folders.map((folder) => (
                  <UnstyledButton
                    key={folder.id}
                    onClick={() => setPath([...path, { id: folder.id, name: folder.name }])}
                    style={{ padding: "6px 8px", borderRadius: 4 }}
                  >
                    <Group gap="xs">
                      <IconFolder size={16} />
                      <Text size="sm">{folder.name}</Text>
                    </Group>
                  </UnstyledButton>
                ))}
              </Stack>
            )}

            <Group justify="flex-end">
              <Button
                disabled={current.id === null}
                onClick={() => current.id && onSelect({ id: current.id, name: current.name })}
              >
                Select "{current.name}"
              </Button>
            </Group>
          </>
        )}
      </Stack>
    </Modal>
  );
}
