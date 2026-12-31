import { Button, Group, Modal, Select, Stack, Tabs, Text, TextInput } from "@mantine/core";
import { IconFolder } from "@tabler/icons-react";
import { useEffect, useState } from "react";
import { Project } from "../api/client";
import DriveFolderPicker from "./DriveFolderPicker";
import LanguagePicker from "./LanguagePicker";
import ProjectMembers from "./ProjectMembers";

export type EditProjectTab = "settings" | "members";

interface EditProjectModalProps {
  opened: boolean;
  project: Project | null;
  onCancel: () => void;
  onSave: (updates: Partial<Omit<Project, "id" | "archived">>) => void;
  // Which tab to open on (the admin screen's Members button opens Members).
  tab?: EditProjectTab;
  // After a change to the members (saved at once, unlike Settings).
  onMembersChanged?: () => void;
}

/** Fixing a project's source/name/languages after the fact -- e.g. a
 * Drive folder ID pasted wrong, or confirming it's pointed at the right
 * folder -- without deleting and recreating it, which would also lose
 * its notebooks/pages/history. Its own admin also gets a Members tab:
 * who's in the project and with what role (ProjectMembers).
 */
export default function EditProjectModal({ opened, project, onCancel, onSave, tab = "settings", onMembersChanged }: EditProjectModalProps) {
  const [name, setName] = useState("");
  const [sourceType, setSourceType] = useState<"local" | "drive">("local");
  const [source, setSource] = useState("");
  const [driveFolderName, setDriveFolderName] = useState<string | null>(null);
  const [languages, setLanguages] = useState<string[]>([]);
  const [groupingRule, setGroupingRule] = useState<"subfolder" | "prefix">("subfolder");
  const [driveFolderPickerOpen, setDriveFolderPickerOpen] = useState(false);
  const [activeTab, setActiveTab] = useState<EditProjectTab>(tab);

  useEffect(() => {
    setActiveTab(tab);
  }, [project, tab]);

  useEffect(() => {
    if (!project) return;
    setName(project.name);
    setSourceType(project.source_type);
    setSource(project.source_path_or_folder_id);
    setDriveFolderName(project.source_type === "drive" ? project.source_display_name ?? null : null);
    setLanguages(project.languages);
    setGroupingRule(project.grouping_rule === "prefix" ? "prefix" : "subfolder");
  }, [project]);

  if (!project) return null;

  const settings = (
    <Stack gap="sm">
      <TextInput label="Project name" value={name} onChange={(e) => setName(e.target.value)} />
      <Select
        label="Source"
        value={sourceType}
        onChange={(v) => {
          setSourceType((v as "local" | "drive") ?? "local");
          setDriveFolderName(null);
        }}
        data={[
          { value: "local", label: "Local folder" },
          { value: "drive", label: "Google Drive folder" },
        ]}
      />
      {sourceType === "local" ? (
        <TextInput label="Folder path" placeholder="/path/to/scans" value={source} onChange={(e) => setSource(e.target.value)} />
      ) : (
        <Stack gap={4}>
          <Text size="sm" fw={500}>
            Drive folder
          </Text>
          <Group gap="xs">
            <Button variant="default" leftSection={<IconFolder size={16} />} onClick={() => setDriveFolderPickerOpen(true)}>
              Browse...
            </Button>
            <Text size="sm" c="dimmed">
              {driveFolderName ?? `Current: ${source}`}
            </Text>
          </Group>
          <DriveFolderPicker
            opened={driveFolderPickerOpen}
            onClose={() => setDriveFolderPickerOpen(false)}
            onSelect={(folder) => {
              setSource(folder.id);
              setDriveFolderName(folder.name);
              setDriveFolderPickerOpen(false);
            }}
          />
        </Stack>
      )}
      <LanguagePicker value={languages} onChange={setLanguages} />
      <Select
        label="Group pages into notebooks by"
        description="Changing this only affects the next ingest -- existing notebooks aren't retroactively reorganized."
        value={groupingRule}
        onChange={(v) => setGroupingRule((v as "subfolder" | "prefix") ?? "subfolder")}
        data={[
          { value: "subfolder", label: "By folder" },
          { value: "prefix", label: "By filename prefix" },
        ]}
      />
      <Group justify="flex-end">
        <Button variant="default" onClick={onCancel}>
          Cancel
        </Button>
        <Button
          onClick={() =>
            onSave({
              name,
              source_type: sourceType,
              source_path_or_folder_id: source,
              source_display_name: sourceType === "drive" ? driveFolderName : null,
              languages,
              grouping_rule: groupingRule,
            })
          }
          disabled={!name || !source}
        >
          Save changes
        </Button>
      </Group>
    </Stack>
  );

  return (
    <Modal opened={opened} onClose={onCancel} title="Edit project" size="md">
      {project.can_manage ? (
        <Tabs value={activeTab} onChange={(value) => setActiveTab((value as EditProjectTab) ?? "settings")} keepMounted={false}>
          <Tabs.List mb="md">
            <Tabs.Tab value="settings">Settings</Tabs.Tab>
            <Tabs.Tab value="members">Members</Tabs.Tab>
          </Tabs.List>
          <Tabs.Panel value="settings">{settings}</Tabs.Panel>
          <Tabs.Panel value="members">
            <ProjectMembers projectId={project.id} onChanged={onMembersChanged} />
            <Group justify="flex-end" mt="md">
              <Button variant="default" onClick={onCancel}>
                Done
              </Button>
            </Group>
          </Tabs.Panel>
        </Tabs>
      ) : (
        settings
      )}
    </Modal>
  );
}
