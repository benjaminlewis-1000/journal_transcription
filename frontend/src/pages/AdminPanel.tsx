import {
  Button,
  Group,
  Select,
  Stack,
  Table,
  Tabs,
  Text,
  TextInput,
  Title,
} from "@mantine/core";
import { notifications } from "@mantine/notifications";
import { IconHistory, IconUsers, IconFolders, IconChartBar, IconFolder } from "@tabler/icons-react";
import { useEffect, useState } from "react";
import { api, Project } from "../api/client";
import DeleteProjectModal from "../components/DeleteProjectModal";
import DriveFolderPicker from "../components/DriveFolderPicker";
import EditProjectModal from "../components/EditProjectModal";
import LanguagePicker from "../components/LanguagePicker";
import UsageReport, { UsageRow } from "../components/UsageReport";
import { useSetupStatus } from "../context/SetupStatusContext";
import { useActivityHeartbeat } from "../hooks/useActivityHeartbeat";
import { DEFAULT_LANGUAGE } from "../constants/languages";
import { formatInTimezone } from "../utils/time";

export default function AdminPanel() {
  useActivityHeartbeat(null);

  const [users, setUsers] = useState<{ id: string; auth_subject: string; display_name: string; is_admin: boolean }[]>([]);
  const [projects, setProjects] = useState<Project[]>([]);
  const [usage, setUsage] = useState<UsageRow[]>([]);
  const [auditLog, setAuditLog] = useState<{ id: string; actor_auth_subject: string; action: string; target: string; created_at: string }[]>([]);
  const [usageTimezone, setUsageTimezone] = useState("UTC");

  const [preassignSubject, setPreassignSubject] = useState("");
  const [memberProjectId, setMemberProjectId] = useState<string | null>(null);
  const [memberSubject, setMemberSubject] = useState("");
  const [memberRole, setMemberRole] = useState<string | null>("viewer");

  const [newProjectName, setNewProjectName] = useState("");
  const [newProjectSourceType, setNewProjectSourceType] = useState<"local" | "drive">("local");
  const [newProjectSource, setNewProjectSource] = useState("");
  const [driveFolderName, setDriveFolderName] = useState<string | null>(null);
  const [driveFolderPickerOpen, setDriveFolderPickerOpen] = useState(false);
  const [newProjectLanguages, setNewProjectLanguages] = useState<string[]>([DEFAULT_LANGUAGE]);
  const [newProjectGroupingRule, setNewProjectGroupingRule] = useState<"subfolder" | "prefix">("subfolder");

  const [editingProject, setEditingProject] = useState<Project | null>(null);
  const [deletingProject, setDeletingProject] = useState<Project | null>(null);

  const { refresh: refreshSetupStatus } = useSetupStatus();

  const reload = () => {
    api.listUsers().then(setUsers);
    api.listProjects().then(setProjects);
    api.usageReport().then(setUsage);
    api.auditLog().then(setAuditLog);
    api.me().then((me) => setUsageTimezone(me.timezone));
  };

  useEffect(reload, []);

  const createProject = () => {
    api
      .createProject({
        name: newProjectName,
        source_type: newProjectSourceType,
        source_path_or_folder_id: newProjectSource,
        source_display_name: newProjectSourceType === "drive" ? driveFolderName : null,
        grouping_rule: newProjectGroupingRule,
        languages: newProjectLanguages,
      })
      .then(() => {
        setNewProjectName("");
        setNewProjectSource("");
        setDriveFolderName(null);
        setNewProjectLanguages([DEFAULT_LANGUAGE]);
        setNewProjectGroupingRule("subfolder");
        notifications.show({ message: `Project "${newProjectName}" created`, color: "green" });
        reload();
        refreshSetupStatus();
      });
  };

  const saveProjectEdit = (updates: Partial<Omit<Project, "id" | "archived">>) => {
    if (!editingProject) return;
    api.updateProject(editingProject.id, updates).then(() => {
      notifications.show({ message: "Project updated", color: "green" });
      setEditingProject(null);
      reload();
      refreshSetupStatus();
    });
  };

  const confirmDeleteProject = () => {
    if (!deletingProject) return;
    api
      .deleteProject(deletingProject.id, deletingProject.name)
      .then(() => {
        notifications.show({ message: `Project "${deletingProject.name}" deleted`, color: "green" });
        setDeletingProject(null);
        reload();
        refreshSetupStatus();
      })
      .catch(() => notifications.show({ message: "Delete failed", color: "red" }));
  };

  return (
    <Stack gap="lg">
      <Title order={2}>Admin</Title>
      <Tabs defaultValue="projects" id="projects">
        <Tabs.List>
          <Tabs.Tab value="projects" leftSection={<IconFolders size={16} />}>
            Projects
          </Tabs.Tab>
          <Tabs.Tab value="users" leftSection={<IconUsers size={16} />}>
            Users
          </Tabs.Tab>
          <Tabs.Tab value="usage" leftSection={<IconChartBar size={16} />}>
            Usage
          </Tabs.Tab>
          <Tabs.Tab value="audit" leftSection={<IconHistory size={16} />}>
            Audit log
          </Tabs.Tab>
        </Tabs.List>

        <Tabs.Panel value="projects" pt="md">
          <Stack gap="xl">
            <Table striped withTableBorder>
              <Table.Thead>
                <Table.Tr>
                  <Table.Th>Name</Table.Th>
                  <Table.Th>Source</Table.Th>
                  <Table.Th>Location</Table.Th>
                  <Table.Th>Actions</Table.Th>
                </Table.Tr>
              </Table.Thead>
              <Table.Tbody>
                {projects.map((p) => (
                  <Table.Tr key={p.id}>
                    <Table.Td>{p.name}</Table.Td>
                    <Table.Td>{p.source_type}</Table.Td>
                    <Table.Td>
                      <Text size="sm" truncate maw={320}>
                        {p.source_type === "drive" && p.source_display_name ? p.source_display_name : p.source_path_or_folder_id}
                      </Text>
                    </Table.Td>
                    <Table.Td>
                      <Group gap="xs">
                        <Button size="xs" variant="subtle" onClick={() => setEditingProject(p)}>
                          Edit
                        </Button>
                        <Button size="xs" variant="subtle" color="red" onClick={() => setDeletingProject(p)}>
                          Delete
                        </Button>
                      </Group>
                    </Table.Td>
                  </Table.Tr>
                ))}
              </Table.Tbody>
            </Table>

            <EditProjectModal
              opened={editingProject !== null}
              project={editingProject}
              onCancel={() => setEditingProject(null)}
              onSave={saveProjectEdit}
            />
            <DeleteProjectModal
              opened={deletingProject !== null}
              projectName={deletingProject?.name ?? ""}
              onCancel={() => setDeletingProject(null)}
              onConfirm={confirmDeleteProject}
            />

            <Stack gap="sm" maw={420}>
              <Title order={4}>New project</Title>
              <TextInput
                label="Project name"
                value={newProjectName}
                onChange={(e) => setNewProjectName(e.target.value)}
              />
              <Select
                label="Source"
                value={newProjectSourceType}
                onChange={(v) => {
                  setNewProjectSourceType((v as "local" | "drive") ?? "local");
                  setNewProjectSource("");
                  setDriveFolderName(null);
                }}
                data={[
                  { value: "local", label: "Local folder" },
                  { value: "drive", label: "Google Drive folder" },
                ]}
              />
              {newProjectSourceType === "local" ? (
                <TextInput
                  label="Folder path"
                  placeholder="/path/to/scans"
                  value={newProjectSource}
                  onChange={(e) => setNewProjectSource(e.target.value)}
                />
              ) : (
                <Stack gap={4}>
                  <Text size="sm" fw={500}>
                    Drive folder
                  </Text>
                  <Group gap="xs">
                    <Button
                      variant="default"
                      leftSection={<IconFolder size={16} />}
                      onClick={() => setDriveFolderPickerOpen(true)}
                    >
                      Browse...
                    </Button>
                    {driveFolderName && <Text size="sm">{driveFolderName}</Text>}
                  </Group>
                  <DriveFolderPicker
                    opened={driveFolderPickerOpen}
                    onClose={() => setDriveFolderPickerOpen(false)}
                    onSelect={(folder) => {
                      setNewProjectSource(folder.id);
                      setDriveFolderName(folder.name);
                      setDriveFolderPickerOpen(false);
                    }}
                  />
                </Stack>
              )}
              <LanguagePicker value={newProjectLanguages} onChange={setNewProjectLanguages} />
              <Select
                label="Group pages into notebooks by"
                description="By folder: each subfolder (Drive or local) becomes its own notebook. By filename: pages sharing a name before the page-number suffix (journal03_0001.jpg → journal03) are grouped together."
                value={newProjectGroupingRule}
                onChange={(v) => setNewProjectGroupingRule((v as "subfolder" | "prefix") ?? "subfolder")}
                data={[
                  { value: "subfolder", label: "By folder" },
                  { value: "prefix", label: "By filename prefix" },
                ]}
              />
              <Group>
                <Button onClick={createProject} disabled={!newProjectName || !newProjectSource}>
                  Create project
                </Button>
              </Group>
            </Stack>

            <Stack gap="sm" maw={420}>
              <Title order={4}>Project membership</Title>
              <Select
                label="Project"
                placeholder="Select a project"
                value={memberProjectId}
                onChange={setMemberProjectId}
                data={projects.map((p) => ({ value: p.id, label: p.name }))}
              />
              <TextInput
                label="Authelia username"
                value={memberSubject}
                onChange={(e) => setMemberSubject(e.target.value)}
              />
              <Select
                label="Role"
                value={memberRole}
                onChange={setMemberRole}
                data={["owner", "editor", "viewer"]}
              />
              <Group>
                <Button
                  onClick={() => {
                    if (!memberProjectId || !memberRole) return;
                    api.addMember(memberProjectId, memberSubject, memberRole).then(() => {
                      notifications.show({ message: "Member added", color: "green" });
                      reload();
                    });
                  }}
                  disabled={!memberProjectId || !memberSubject}
                >
                  Add / update member
                </Button>
              </Group>
            </Stack>
          </Stack>
        </Tabs.Panel>

        <Tabs.Panel value="users" pt="md">
          <Stack gap="lg">
            <Table striped withTableBorder>
              <Table.Thead>
                <Table.Tr>
                  <Table.Th>Auth subject</Table.Th>
                  <Table.Th>Display name</Table.Th>
                  <Table.Th>Admin</Table.Th>
                </Table.Tr>
              </Table.Thead>
              <Table.Tbody>
                {users.map((u) => (
                  <Table.Tr key={u.id}>
                    <Table.Td>{u.auth_subject}</Table.Td>
                    <Table.Td>{u.display_name}</Table.Td>
                    <Table.Td>{u.is_admin ? "yes" : ""}</Table.Td>
                  </Table.Tr>
                ))}
              </Table.Tbody>
            </Table>
            <Group maw={420}>
              <TextInput
                flex={1}
                placeholder="Authelia username, before their first login"
                value={preassignSubject}
                onChange={(e) => setPreassignSubject(e.target.value)}
              />
              <Button
                onClick={() => {
                  api.preassignUser(preassignSubject).then(() => {
                    setPreassignSubject("");
                    reload();
                  });
                }}
                disabled={!preassignSubject}
              >
                Pre-assign
              </Button>
            </Group>
          </Stack>
        </Tabs.Panel>

        <Tabs.Panel value="usage" pt="md">
          <UsageReport
            rows={usage}
            userName={(id) => users.find((u) => u.id === id)?.display_name ?? id.slice(0, 8)}
            projectName={(id) => projects.find((p) => p.id === id)?.name ?? id.slice(0, 8)}
            timezone={usageTimezone}
          />
        </Tabs.Panel>

        <Tabs.Panel value="audit" pt="md">
          <Stack gap={4}>
            <Text size="xs" c="dimmed">
              Times shown in {usageTimezone} — change this with the timezone picker in the header.
            </Text>
            {auditLog.map((entry) => (
              <Text size="sm" key={entry.id}>
                <Text span c="dimmed">
                  {formatInTimezone(entry.created_at, usageTimezone)}
                </Text>{" "}
                — <Text span fw={500}>{entry.actor_auth_subject}</Text> {entry.action} · {entry.target}
              </Text>
            ))}
          </Stack>
        </Tabs.Panel>
      </Tabs>
    </Stack>
  );
}
