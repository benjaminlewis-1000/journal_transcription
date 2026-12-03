import { Button, Group, Stack, Text, Title } from "@mantine/core";
import { Link, useSearchParams } from "react-router-dom";

// Same env var App.tsx's logout link and api/client.ts's 401 redirect
// use -- never hardcode a real domain here, since this is checked into
// a public-ish repo.
const AUTHELIA_URL = import.meta.env.VITE_AUTHELIA_URL ?? "https://auth.example.com";

export default function Forbidden() {
  const [params] = useSearchParams();
  const detail = params.get("detail") ?? "You don't have access to this.";
  // Where the 403 actually happened -- logging back in as someone else
  // and landing right back there is a lot more useful than dumping them
  // on the projects list and making them re-navigate by hand.
  const from = params.get("from") ?? "/";

  const switchUserUrl = `${AUTHELIA_URL}/logout?rd=${encodeURIComponent(window.location.origin + from)}`;

  return (
    <Stack align="center" justify="center" gap="md" mih="60vh" ta="center">
      <Title order={2}>Access denied</Title>
      <Text c="dimmed" maw={420}>
        {detail}
      </Text>
      <Text size="sm" c="dimmed" maw={420}>
        You're signed in, but this Authelia account doesn't have access to it. If this should belong to a different
        account, log out and sign back in as that one.
      </Text>
      <Group>
        <Button component="a" href={switchUserUrl}>
          Log out and sign in as someone else
        </Button>
        <Button component={Link} to="/" variant="default">
          Back to projects
        </Button>
      </Group>
    </Stack>
  );
}
