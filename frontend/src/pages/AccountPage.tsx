import { Stack, Text, Title } from "@mantine/core";
import { useEffect, useState } from "react";
import { api, Project } from "../api/client";
import TimezonePicker from "../components/TimezonePicker";
import UsageReport, { UsageRow } from "../components/UsageReport";

/** Personal preferences and self-service data every authenticated user
 * can see for themselves -- not admin-gated the way project/credential
 * Settings is, since none of this costs money or touches shared data.
 * Timezone is backed by User.timezone (PATCH /me); usage is the
 * caller's own ActivitySession rows (GET /me/usage) -- same shape and
 * component as the admin-wide Usage tab, just pre-scoped to one user
 * server-side rather than relying on the frontend to filter it.
 */
export default function AccountPage() {
  const [authSubject, setAuthSubject] = useState("");
  const [displayName, setDisplayName] = useState("");
  const [timezone, setTimezone] = useState<string | null>(null);
  const [usage, setUsage] = useState<UsageRow[]>([]);
  const [projects, setProjects] = useState<Project[]>([]);

  useEffect(() => {
    api.me().then((me) => {
      setAuthSubject(me.auth_subject);
      setDisplayName(me.display_name);
      setTimezone(me.timezone);
    });
    api.myUsage().then(setUsage);
    api.listProjects().then(setProjects);
  }, []);

  if (timezone === null) return <Text c="dimmed">Loading…</Text>;

  return (
    <Stack gap={40} maw={640}>
      <Title order={2}>My Account</Title>

      <Stack gap="sm">
        <Text size="sm" c="dimmed">
          Signed in as <Text span fw={500}>{authSubject}</Text>
        </Text>
      </Stack>

      <Stack gap="sm">
        <Title order={4}>Timezone</Title>
        <Text size="sm" c="dimmed">
          Every timestamp is stored and sent as UTC regardless -- this only controls which timezone day/week/month
          boundaries and dates are shown in for you throughout the app.
        </Text>
        <TimezonePicker
          value={timezone}
          onChange={(tz) => {
            setTimezone(tz);
            api.updateMyPreferences({ timezone: tz });
          }}
        />
      </Stack>

      <Stack gap="sm">
        <Title order={4}>My time usage</Title>
        <UsageReport
          rows={usage}
          userName={() => displayName}
          projectName={(id) => projects.find((p) => p.id === id)?.name ?? id.slice(0, 8)}
          timezone={timezone}
        />
      </Stack>
    </Stack>
  );
}
