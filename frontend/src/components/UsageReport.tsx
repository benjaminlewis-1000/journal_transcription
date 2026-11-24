import { Button, Group, Select, Stack, Table, Text, Title } from "@mantine/core";
import { useMemo, useState } from "react";

export interface UsageRow {
  user_id: string;
  project_id: string | null;
  started_at: string;
  last_seen_at: string;
  seconds_active: number;
}

interface UsageReportProps {
  rows: UsageRow[];
  userName: (userId: string) => string;
  projectName: (projectId: string) => string;
}

type Period = "day" | "week" | "month" | "total";

export function formatDuration(totalSeconds: number): string {
  const totalMinutes = Math.round(totalSeconds / 60);
  const hours = Math.floor(totalMinutes / 60);
  const minutes = totalMinutes % 60;
  if (hours === 0) return `${minutes}m`;
  return `${hours}h ${minutes}m`;
}

function mondayOf(date: Date): Date {
  const d = new Date(date);
  const day = d.getDay(); // 0 = Sunday
  const diff = (day === 0 ? -6 : 1) - day; // shift to Monday
  d.setDate(d.getDate() + diff);
  d.setHours(0, 0, 0, 0);
  return d;
}

function bucketKey(startedAt: string, period: Period): string {
  const date = new Date(startedAt);
  switch (period) {
    case "day":
      return date.toISOString().slice(0, 10);
    case "week":
      return mondayOf(date).toISOString().slice(0, 10);
    case "month":
      return date.toISOString().slice(0, 7);
    case "total":
      return "all";
  }
}

interface GroupedRow {
  periodKey: string;
  userId: string;
  projectId: string | null;
  seconds: number;
}

function groupRows(rows: UsageRow[], period: Period): GroupedRow[] {
  const groups = new Map<string, GroupedRow>();
  for (const row of rows) {
    const periodKey = bucketKey(row.started_at, period);
    const key = `${periodKey}|${row.user_id}|${row.project_id ?? ""}`;
    const existing = groups.get(key);
    if (existing) {
      existing.seconds += row.seconds_active;
    } else {
      groups.set(key, { periodKey, userId: row.user_id, projectId: row.project_id, seconds: row.seconds_active });
    }
  }
  return [...groups.values()].sort((a, b) => b.periodKey.localeCompare(a.periodKey) || b.seconds - a.seconds);
}

/** The Usage tab's grand total is always visible at a glance; this is the
 * "generate a report" step for the breakdown by day/week/month/all-time
 * and by user/project, kept behind an explicit toggle rather than always
 * rendered, since the raw session list can get long.
 */
export default function UsageReport({ rows, userName, projectName }: UsageReportProps) {
  const [period, setPeriod] = useState<Period>("day");
  const [expanded, setExpanded] = useState(false);

  const totalSeconds = useMemo(() => rows.reduce((sum, r) => sum + r.seconds_active, 0), [rows]);
  const grouped = useMemo(() => groupRows(rows, period), [rows, period]);

  return (
    <Stack gap="md">
      <Group justify="space-between" align="baseline">
        <Stack gap={0}>
          <Text size="sm" c="dimmed">
            Total usage
          </Text>
          <Title order={2}>{formatDuration(totalSeconds)}</Title>
        </Stack>
        <Button variant="default" onClick={() => setExpanded((e) => !e)}>
          {expanded ? "Hide detailed report" : "Generate detailed report"}
        </Button>
      </Group>

      {expanded && (
        <Stack gap="sm">
          <Select
            label="Group by"
            value={period}
            onChange={(v) => v && setPeriod(v as Period)}
            data={[
              { value: "day", label: "Day" },
              { value: "week", label: "Week" },
              { value: "month", label: "Month" },
              { value: "total", label: "All time" },
            ]}
            w={200}
          />
          <Table striped withTableBorder>
            <Table.Thead>
              <Table.Tr>
                {period !== "total" && <Table.Th>{period === "day" ? "Day" : period === "week" ? "Week of" : "Month"}</Table.Th>}
                <Table.Th>User</Table.Th>
                <Table.Th>Project</Table.Th>
                <Table.Th>Time</Table.Th>
              </Table.Tr>
            </Table.Thead>
            <Table.Tbody>
              {grouped.map((g, i) => (
                <Table.Tr key={i}>
                  {period !== "total" && <Table.Td>{g.periodKey}</Table.Td>}
                  <Table.Td>{userName(g.userId)}</Table.Td>
                  <Table.Td>{g.projectId ? projectName(g.projectId) : "Admin tasks"}</Table.Td>
                  <Table.Td>{formatDuration(g.seconds)}</Table.Td>
                </Table.Tr>
              ))}
            </Table.Tbody>
          </Table>
        </Stack>
      )}
    </Stack>
  );
}
