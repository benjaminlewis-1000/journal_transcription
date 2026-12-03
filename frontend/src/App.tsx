import { AppShell, Burger, Group, NavLink as MantineNavLink, Stack, Text } from "@mantine/core";
import { useDisclosure } from "@mantine/hooks";
import {
  IconLogout,
  IconNotebook,
  IconSettings,
  IconShieldLock,
  IconUserCircle,
} from "@tabler/icons-react";
import { useEffect, useState } from "react";
import { NavLink, Route, Routes, useLocation } from "react-router-dom";
import { api } from "./api/client";
import SetupStatusBanner from "./components/SetupStatusBanner";
import TimezoneReminderBanner from "./components/TimezoneReminderBanner";
import { SetupStatusProvider } from "./context/SetupStatusContext";
import AccountPage from "./pages/AccountPage";
import AdminPanel from "./pages/AdminPanel";
import DeferredPages from "./pages/DeferredPages";
import FailedPages from "./pages/FailedPages";
import EntryReader from "./pages/EntryReader";
import Forbidden from "./pages/Forbidden";
import ProjectList from "./pages/ProjectList";
import SettingsPage from "./pages/SettingsPage";
import SplitReview from "./pages/SplitReview";
import TranscriptionReview from "./pages/TranscriptionReview";

// Build-time env var (see frontend/.env.example) -- never hardcode a
// real domain here, since this is checked into a public-ish repo.
const AUTHELIA_URL = import.meta.env.VITE_AUTHELIA_URL ?? "https://auth.example.com";

export default function App() {
  const [isAdmin, setIsAdmin] = useState(false);
  const [displayName, setDisplayName] = useState<string | null>(null);
  const [timezone, setTimezone] = useState<string | null>(null);
  const location = useLocation();
  const [navOpened, { toggle: toggleNav, close: closeNav }] = useDisclosure();
  // The review screen's image/text/queue columns are tight on horizontal
  // space even on desktop, so the nav collapses to hamburger-only there
  // too instead of permanently reserving 240px the way it does elsewhere.
  const isReviewPage = /^\/projects\/[^/]+\/review$/.test(location.pathname);

  // A route change means the user just navigated -- on mobile the navbar
  // is an overlay drawer (see breakpoint/collapsed below), and leaving it
  // open over the page they just picked is more in the way than useful.
  useEffect(() => {
    closeNav();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [location.pathname]);

  useEffect(() => {
    api
      .me()
      .then((me) => {
        setIsAdmin(me.is_admin);
        setDisplayName(me.display_name);
        setTimezone(me.timezone);
      })
      .catch(() => undefined);
  }, []);

  const logoutUrl = `${AUTHELIA_URL}/logout?rd=${encodeURIComponent(window.location.origin)}`;

  return (
    <AppShell
      navbar={{ width: 240, breakpoint: "sm", collapsed: { mobile: !navOpened, desktop: isReviewPage ? !navOpened : false } }}
      header={{ height: 56 }}
      padding="lg"
    >
      <AppShell.Header>
        <Group h="100%" px="md" justify="space-between">
          <Group gap="xs">
            <Burger opened={navOpened} onClick={toggleNav} hiddenFrom={isReviewPage ? undefined : "sm"} size="sm" />
            <img src="/favicon.svg" alt="" width={24} height={24} />
            <Text fw={600}>Journal Transcription</Text>
          </Group>
          {displayName && (
            <Text size="sm" c="dimmed">
              {displayName}
            </Text>
          )}
        </Group>
      </AppShell.Header>

      <AppShell.Navbar p="md">
        <Stack gap={4} justify="space-between" h="100%">
          <Stack gap={4}>
            <MantineNavLink
              component={NavLink}
              to="/"
              label="Projects"
              leftSection={<IconNotebook size={18} />}
              active={location.pathname === "/"}
            />
            <MantineNavLink
              component={NavLink}
              to="/account"
              label="My Account"
              description="Timezone & personal preferences"
              leftSection={<IconUserCircle size={18} />}
              active={location.pathname === "/account"}
            />
            {isAdmin && (
              <>
                <Text size="xs" c="dimmed" fw={600} mt="md" px="xs">
                  ADMINISTRATION
                </Text>
                <MantineNavLink
                  component={NavLink}
                  to="/admin"
                  end
                  label="Admin"
                  description="Projects, users, usage, audit"
                  leftSection={<IconShieldLock size={18} />}
                  active={location.pathname === "/admin"}
                />
                <MantineNavLink
                  component={NavLink}
                  to="/admin/settings"
                  label="App API Settings"
                  description="Your credentials & defaults"
                  leftSection={<IconSettings size={18} />}
                  active={location.pathname === "/admin/settings"}
                />
              </>
            )}
          </Stack>
          <MantineNavLink
            component="a"
            href={logoutUrl}
            label="Log out"
            leftSection={<IconLogout size={18} />}
          />
        </Stack>
      </AppShell.Navbar>

      <AppShell.Main>
        <SetupStatusProvider isAdmin={isAdmin}>
          <SetupStatusBanner />
          <TimezoneReminderBanner timezone={timezone} />
          <Routes>
            <Route path="/" element={<ProjectList />} />
            <Route path="/forbidden" element={<Forbidden />} />
            <Route path="/account" element={<AccountPage />} />
            <Route path="/projects/:projectId/split" element={<SplitReview />} />
            <Route path="/projects/:projectId/deferred" element={<DeferredPages />} />
            <Route path="/projects/:projectId/failed" element={<FailedPages />} />
            <Route path="/projects/:projectId/review" element={<TranscriptionReview />} />
            <Route path="/projects/:projectId/notebooks/:notebookId/entries" element={<EntryReader />} />
            <Route path="/admin" element={<AdminPanel />} />
            <Route path="/admin/settings" element={<SettingsPage />} />
          </Routes>
        </SetupStatusProvider>
      </AppShell.Main>
    </AppShell>
  );
}
