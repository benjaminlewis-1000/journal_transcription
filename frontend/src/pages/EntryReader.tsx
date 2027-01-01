import { Box, Button, Divider, Group, ScrollArea, Stack, Switch, Text, Textarea, Title } from "@mantine/core";
import { notifications } from "@mantine/notifications";
import { IconRefresh } from "@tabler/icons-react";
import { useEffect, useState } from "react";
import { useParams } from "react-router-dom";
import { api, Entry, EntrySegment, pictureImageUrl, ProjectRole } from "../api/client";
import PictureBoxEditor from "../components/PictureBoxEditor";
import { canEdit, roleOf } from "../utils/projectRole";
import { pageNumber } from "../utils/pageNumber";

function entryAnchorId(entryId: string): string {
  return `entry-${entryId}`;
}

// An entry's text with its boxed pictures where stitch put them (see
// Entry.pictures) -- alongside the text, the same spot as every export --
// and, if asked for, a colored "|" at each page boundary (see
// Entry.page_breaks): assessment-only, so a human can tell which page an
// inferred/undated stretch actually came from. Off by default; never in
// any export.
function renderEntryText(projectId: string, entry: Entry, showBreaks: boolean): React.ReactNode {
  type Mark = { offset: number; picture?: Entry["pictures"][number]; pageSeq?: number | null };
  const marks: Mark[] = [
    ...(entry.pictures ?? []).map((picture) => ({ offset: picture.offset, picture })),
    ...(showBreaks ? (entry.page_breaks ?? []).map((brk) => ({ offset: brk.offset, pageSeq: brk.page_seq })) : []),
  ].sort((a, b) => a.offset - b.offset);
  if (marks.length === 0) return entry.text;
  const parts: React.ReactNode[] = [];
  let cursor = 0;
  marks.forEach((mark, i) => {
    let slice = entry.text.slice(cursor, mark.offset);
    if (mark.picture) slice = slice.trimEnd(); // a picture stands on its own line
    if (i > 0 && marks[i - 1].picture) slice = slice.trimStart();
    parts.push(slice);
    if (mark.picture) {
      parts.push(
        <img
          key={`picture-${mark.picture.picture_id}`}
          src={pictureImageUrl(projectId, mark.picture.page_id, mark.picture.picture_id)}
          alt={mark.picture.page_seq !== null ? `A picture from page ${pageNumber(mark.picture.page_seq)}` : "A picture"}
          style={{ display: "block", maxWidth: "100%", margin: "8px 0" }}
        />
      );
    } else {
      parts.push(
        <Text
          key={`break-${i}`}
          span
          c="red"
          fw={700}
          title={mark.pageSeq != null ? `New page here (page ${pageNumber(mark.pageSeq)})` : "New page here"}
          style={{ cursor: "help" }}
        >
          {" | "}
        </Text>
      );
    }
    cursor = mark.offset;
  });
  let rest = entry.text.slice(cursor);
  if (marks[marks.length - 1].picture) rest = rest.trimStart();
  parts.push(rest);
  return parts;
}

// Per-page-segment editing (not one free-text box for the whole entry):
// an entry's combined `text` is rebuilt from scratch on every re-stitch,
// so editing it directly would be meaningless and, worse, ambiguous
// about which underlying page a change belongs to once an entry spans
// more than one. Each segment maps 1:1 to one page's own contribution
// (see Entry.segments / PUT .../line-range), so saving one only ever
// touches that page.
function EditableSegment({
  projectId,
  segment,
  onSaved,
  onPicturesChanged,
}: {
  projectId: string;
  segment: EntrySegment;
  onSaved: () => void;
  onPicturesChanged: () => void;
}) {
  const [draft, setDraft] = useState(segment.text);
  const [saving, setSaving] = useState(false);
  const [boxing, setBoxing] = useState(false);
  const dirty = draft !== segment.text;

  // Sends the page text version this segment was loaded with: if the page
  // was changed since (on the review screen, or another reading window),
  // the save is refused rather than overwriting that change -- the draft
  // stays in the box to copy, and the message says to reload first.
  const save = () => {
    setSaving(true);
    api
      .updateLineRange(projectId, segment.page_id, segment.start_line, segment.end_line, draft, segment.text_version)
      .then(() => {
        notifications.show({ message: `Page ${pageNumber(segment.page_seq)} updated`, color: "green" });
        onSaved();
      })
      .catch((err: Error & { code?: string }) => {
        notifications.show({
          title: `Page ${pageNumber(segment.page_seq)} wasn't saved`,
          message:
            err.code === "stale"
              ? "This page was changed somewhere else since you opened it. Copy your edit, reload this page to see the latest, then make it again."
              : err.message,
          color: "red",
          autoClose: false,
        });
      })
      .finally(() => setSaving(false));
  };

  return (
    <Stack gap={4}>
      <Text size="xs" c="dimmed">
        Page {pageNumber(segment.page_seq)}
      </Text>
      <Textarea value={draft} onChange={(e) => setDraft(e.currentTarget.value)} autosize minRows={2} />
      <Group gap="xs">
        <Button size="compact-xs" onClick={save} loading={saving} disabled={!dirty}>
          Save
        </Button>
        <Button size="compact-xs" variant="default" onClick={() => setDraft(segment.text)} disabled={!dirty}>
          Revert
        </Button>
        <Button size="compact-xs" variant="light" color="grape" onClick={() => setBoxing(true)}>
          Pictures
        </Button>
      </Group>
      {boxing && (
        <PictureBoxEditor
          projectId={projectId}
          pageId={segment.page_id}
          opened={boxing}
          onClose={() => {
            setBoxing(false);
            onPicturesChanged();
          }}
        />
      )}
    </Stack>
  );
}

export default function EntryReader() {
  const { projectId, notebookId } = useParams();
  const [entries, setEntries] = useState<Entry[]>([]);
  const [showBreaks, setShowBreaks] = useState(false);
  const [stitching, setStitching] = useState(false);
  const [editingEntryId, setEditingEntryId] = useState<string | null>(null);
  // Viewers only read: no Edit, no Re-stitch (audit #33). Unknown until
  // the project loads, so nothing editable shows for a moment first.
  const [role, setRole] = useState<ProjectRole | null>(null);
  const mayEdit = canEdit(role);

  useEffect(() => {
    if (!projectId) return;
    api
      .getProject(projectId)
      .then((project) => setRole(roleOf(project)))
      .catch(() => setRole(null));
  }, [projectId]);

  const reload = () => {
    if (!projectId || !notebookId) return;
    api.listEntries(projectId, notebookId).then(setEntries);
  };

  useEffect(reload, [projectId, notebookId]);

  const restitch = () => {
    if (!projectId || !notebookId) return;
    setStitching(true);
    api
      .stitch(projectId, notebookId)
      .then((result) => {
        notifications.show({ message: `Stitched ${result.entries} entries`, color: "green" });
        reload();
      })
      .catch((err: Error) => notifications.show({ message: err.message, color: "red" }))
      .finally(() => setStitching(false));
  };

  // After pictures are drawn or changed: the server re-stitches on its own,
  // after answering; this does it now, so the reload shows them.
  const restitchQuietly = () => {
    if (!projectId || !notebookId) return;
    api
      .stitch(projectId, notebookId)
      .catch((err: Error) => notifications.show({ message: err.message, color: "red" }))
      .finally(reload);
  };

  if (!projectId || !notebookId) return null;

  return (
    <Group align="flex-start" gap="lg" wrap="nowrap">
      <Stack gap="lg" style={{ flex: 1, minWidth: 0 }}>
        <Title order={2}>Entries</Title>
        <Group gap="sm">
          {mayEdit && (
            <Button variant="light" w="fit-content" leftSection={<IconRefresh size={16} />} onClick={restitch} loading={stitching}>
              Re-stitch from current pages
            </Button>
          )}
          <Switch
            label="Show page breaks"
            checked={showBreaks}
            onChange={(e) => setShowBreaks(e.currentTarget.checked)}
          />
        </Group>
        <Stack gap="xl">
          {entries.map((entry) => {
            const isEditing = editingEntryId === entry.id;
            return (
              <Stack key={entry.id} gap={4} id={entryAnchorId(entry.id)}>
                <Group justify="space-between" align="center">
                  <Title order={4}>
                    {entry.date ?? "(undated)"}{" "}
                    <Text span size="sm" c="dimmed">
                      {entry.date_source}
                    </Text>
                  </Title>
                  {mayEdit && (
                    <Button size="compact-xs" variant="subtle" onClick={() => setEditingEntryId(isEditing ? null : entry.id)}>
                      {isEditing ? "Done" : "Edit"}
                    </Button>
                  )}
                </Group>
                {isEditing && mayEdit ? (
                  <Stack gap="md">
                    {entry.segments.map((segment) => (
                      <EditableSegment
                        key={segment.page_id}
                        projectId={projectId}
                        segment={segment}
                        onSaved={reload}
                        onPicturesChanged={restitchQuietly}
                      />
                    ))}
                  </Stack>
                ) : (
                  <Text component="div" style={{ whiteSpace: "pre-wrap" }}>
                    {renderEntryText(projectId, entry, showBreaks)}
                  </Text>
                )}
                <Divider mt="md" />
              </Stack>
            );
          })}
        </Stack>
      </Stack>

      {/* Date navigation -- jumps straight to an entry instead of
          scrolling through potentially hundreds of them one at a time. */}
      {entries.length > 0 && (
        <Box style={{ position: "sticky", top: 16, flexShrink: 0, width: 160 }} visibleFrom="sm">
          <Text size="xs" fw={600} c="dimmed" mb={4}>
            Jump to date
          </Text>
          <ScrollArea.Autosize mah="80vh">
            <Stack gap={2}>
              {entries.map((entry) => (
                <Text
                  key={entry.id}
                  component="a"
                  href={`#${entryAnchorId(entry.id)}`}
                  size="xs"
                  c={entry.date ? undefined : "dimmed"}
                >
                  {entry.date ?? "(undated)"}
                </Text>
              ))}
            </Stack>
          </ScrollArea.Autosize>
        </Box>
      )}
    </Group>
  );
}
