import { Stack, Text, Title } from "@mantine/core";
import { useEffect, useState } from "react";
import { api } from "../api/client";
import TimezonePicker from "../components/TimezonePicker";

/** Personal preferences every authenticated user can set for
 * themselves -- not admin-gated the way project/credential Settings
 * is, since this is about how the app displays things for *this*
 * user, not anything that costs money or touches shared data. Backed
 * by User.timezone (PATCH /me), not the per-admin settings-overrides
 * mechanism the Admin "My Settings" page uses.
 */
export default function AccountPage() {
  const [authSubject, setAuthSubject] = useState("");
  const [timezone, setTimezone] = useState<string | null>(null);

  useEffect(() => {
    api.me().then((me) => {
      setAuthSubject(me.auth_subject);
      setTimezone(me.timezone);
    });
  }, []);

  if (timezone === null) return <Text c="dimmed">Loading…</Text>;

  return (
    <Stack gap={40} maw={480}>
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
          boundaries and dates are shown in for you (e.g. the admin Usage and Audit Log tabs).
        </Text>
        <TimezonePicker
          value={timezone}
          onChange={(tz) => {
            setTimezone(tz);
            api.updateMyPreferences({ timezone: tz });
          }}
        />
      </Stack>
    </Stack>
  );
}
