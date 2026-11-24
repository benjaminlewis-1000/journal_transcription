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
  /** IANA timezone name (e.g. "America/New_York") the viewing admin has
   * chosen in Settings -- day/week/month boundaries are computed in
   * this zone, not whatever the browser happens to be in, so the
   * report is stable across whichever device someone opens it from.
   */
  timezone: string;
}

type Period = "day" | "week" | "month" | "total";

export function formatDuration(totalSeconds: number): string {
  const totalMinutes = Math.round(totalSeconds / 60);
  const hours = Math.floor(totalMinutes / 60);
  const minutes = totalMinutes % 60;
  if (hours === 0) return `${minutes}m`;
  return `${hours}h ${minutes}m`;
}

/** YYYY-MM-DD for `date` as a calendar day in `timezone` -- deliberately
 * not `.toISOString()`, which is always UTC regardless of timezone and
 * is exactly the bug this replaced (see started_at's "Z" suffix note
 * in app/routers/admin.py for the other half of that fix).
 */
function localDateString(date: Date, timezone: string): string {
  return new Intl.DateTimeFormat("en-CA", { timeZone: timezone, year: "numeric", month: "2-digit", day: "2-digit" }).format(date);
}

function mondayOf(date: Date, timezone: string): string {
  // Parse the already-timezone-correct Y/M/D back into a date-only
  // value so "shift to Monday" arithmetic isn't re-skewed by the
  // browser's own local timezone (a plain `new Date(dateString)` at
  // midnight is UTC midnight, not this timezone's midnight, but since
  // we only need the weekday and a calendar-day shift here, not a real
  // instant, treating it as a date-only value is safe).
  const [y, m, d] = localDateString(date, timezone).split("-").map(Number);
  const dateOnly = new Date(Date.UTC(y, m - 1, d));
  const day = dateOnly.getUTCDay(); // 0 = Sunday
  const diff = (day === 0 ? -6 : 1) - day; // shift to Monday
  dateOnly.setUTCDate(dateOnly.getUTCDate() + diff);
  return dateOnly.toISOString().slice(0, 10);
}

function bucketKey(startedAt: string, period: Period, timezone: string): string {
  const date = new Date(startedAt);
  switch (period) {
    case "day":
      return localDateString(date, timezone);
    case "week":
      return mondayOf(date, timezone);
    case "month":
      return new Intl.DateTimeFormat("en-CA", { timeZone: timezone, year: "numeric", month: "2-digit" }).format(date);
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

function groupRows(rows: UsageRow[], period: Period, timezone: string): GroupedRow[] {
  const groups = new Map<string, GroupedRow>();
  for (const row of rows) {
    const periodKey = bucketKey(row.started_at, period, timezone);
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
export default function UsageReport({ rows, userName, projectName, timezone }: UsageReportProps) {
  const [period, setPeriod] = useState<Period>("day");
  const [expanded, setExpanded] = useState(false);

  const totalSeconds = useMemo(() => rows.reduce((sum, r) => sum + r.seconds_active, 0), [rows]);
  const grouped = useMemo(() => groupRows(rows, period, timezone), [rows, period, timezone]);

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
          <Text size="xs" c="dimmed">
            Day/week/month boundaries shown in {timezone} — change this with the timezone picker in the header.
          </Text>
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
