import { Badge, Button, Card, Group, Progress, SimpleGrid, Stack, Text, Title, Tooltip } from "@mantine/core";
import { IconRefresh } from "@tabler/icons-react";
import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { api, Notebook, Project } from "../api/client";
import IngestProgress from "../components/IngestProgress";
import SubmitBatchButton from "../components/SubmitBatchButton";
import { languageName } from "../constants/languages";
import { useIngestStatus } from "../hooks/useIngestStatus";
import { canEdit, isOwner, roleOf } from "../utils/projectRole";

function ProjectCard({ project, notebooks, timezone }: { project: Project; notebooks: Notebook[]; timezone?: string | null }) {
  // Only what this person's role allows (audit #33): owners ingest and
  // submit, editors review too, viewers read.
  const role = roleOf(project);
  // A Drive folder is otherwise checked for new scans once a day (audit
  // #45): opening this page asks for a check too, once per tab, for the
  // people who can ingest. A local folder is checked every minute anyway.
  const { status, trigger } = useIngestStatus(project.id, { checkOnOpen: isOwner(role) && project.source_type === "drive" });
  const ingesting = status?.status === "running";

  return (
    <Card withBorder shadow="sm" padding="lg" radius="md">
      <Stack gap="sm">
        <Group justify="space-between" align="flex-start">
          <Title order={4}>{project.name}</Title>
          {isOwner(role) && (
            <Button size="xs" variant="light" leftSection={<IconRefresh size={14} />} onClick={trigger} loading={ingesting}>
              Ingest
            </Button>
          )}
        </Group>

        <Group gap={6}>
          <Badge variant="light" color={project.source_type === "drive" ? "blue" : "gray"}>
            {project.source_type}
          </Badge>
          <Badge variant="outline" color="grape">
            {project.grouping_rule === "subfolder" ? "grouped by folder" : "grouped by filename prefix"}
          </Badge>
          {project.languages.map((code) => (
            <Badge key={code} variant="outline">
              {languageName(code)}
            </Badge>
          ))}
        </Group>

        <Text size="xs" c="dimmed" truncate>
          {project.source_type === "drive" && project.source_display_name
            ? project.source_display_name
            : project.source_path_or_folder_id}
        </Text>

        {!!project.pages_total && (
          <Tooltip label="Marked reviewed, or set aside as not journal content" withArrow>
            <Stack gap={4} data-testid="review-progress">
              <Group justify="space-between">
                <Text size="sm">Reviewed</Text>
                <Text size="sm" fw={600}>
                  {(project.pages_done ?? 0).toLocaleString()} / {project.pages_total.toLocaleString()} (
                  {(((project.pages_done ?? 0) / project.pages_total) * 100).toFixed(1)}%)
                </Text>
              </Group>
              <Progress value={((project.pages_done ?? 0) / project.pages_total) * 100} size="sm" />
            </Stack>
          </Tooltip>
        )}

        <IngestProgress status={status} timezone={timezone} />

        {isOwner(role) && <SubmitBatchButton projectId={project.id} />}

        {canEdit(role) && (
          <Group gap="xs">
            <Button component={Link} to={`/projects/${project.id}/split`} size="xs" variant="subtle">
              Split
            </Button>
            <Button component={Link} to={`/projects/${project.id}/review`} size="xs" variant="subtle">
              Review
            </Button>
            <Button component={Link} to={`/projects/${project.id}/deferred`} size="xs" variant="subtle">
              Deferred
            </Button>
            <Button component={Link} to={`/projects/${project.id}/failed`} size="xs" variant="subtle" color="red">
              Failed
            </Button>
          </Group>
        )}

        <Stack gap={4}>
          {notebooks.map((nb) => (
            <Group key={nb.id} justify="space-between">
              <Text size="sm">
                {nb.label} <Text span c="dimmed" size="xs">({nb.layout})</Text>
              </Text>
              {nb.has_reviewed_pages ? (
                <Button component={Link} to={`/projects/${project.id}/notebooks/${nb.id}/entries`} size="xs" variant="subtle">
                  Read
                </Button>
              ) : (
                <Tooltip label="No pages reviewed yet">
                  <Button size="xs" variant="subtle" disabled>
                    Read
                  </Button>
                </Tooltip>
              )}
            </Group>
          ))}
          {notebooks.length === 0 && (
            <Text size="xs" c="dimmed">
              No notebooks ingested yet.
            </Text>
          )}
        </Stack>
      </Stack>
    </Card>
  );
}

/** `timezone`: the viewer's own (App has it from /me), for when each
 * project was last checked for new scans. */
export default function ProjectList({ timezone }: { timezone?: string | null } = {}) {
  const [projects, setProjects] = useState<Project[]>([]);
  const [notebooksByProject, setNotebooksByProject] = useState<Record<string, Notebook[]>>({});

  useEffect(() => {
    api.listProjects().then(async (list) => {
      setProjects(list);
      const entries = await Promise.all(
        list.map(async (p) => [p.id, await api.listNotebooks(p.id)] as const)
      );
      setNotebooksByProject(Object.fromEntries(entries));
    });
  }, []);

  if (projects.length === 0) {
    return (
      <Stack align="flex-start" gap="xs">
        <Title order={2}>Projects</Title>
        <Text c="dimmed">No projects yet. An admin can create one from Admin → Projects.</Text>
      </Stack>
    );
  }

  return (
    <Stack gap="lg">
      <Title order={2}>Projects</Title>
      <SimpleGrid cols={{ base: 1, sm: 2, lg: 3 }} spacing="lg">
        {projects.map((project) => (
          <ProjectCard key={project.id} project={project} notebooks={notebooksByProject[project.id] ?? []} timezone={timezone} />
        ))}
      </SimpleGrid>
    </Stack>
  );
}
