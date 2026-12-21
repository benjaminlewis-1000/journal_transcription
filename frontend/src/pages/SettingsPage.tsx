import {
  Anchor,
  Badge,
  Button,
  Checkbox,
  Code,
  FileInput,
  Group,
  NumberInput,
  PasswordInput,
  Select,
  Stack,
  Text,
  TextInput,
  Title,
} from "@mantine/core";
import { notifications } from "@mantine/notifications";
import { IconCheck, IconRefresh, IconUpload, IconX } from "@tabler/icons-react";
import { useEffect, useState } from "react";
import { api, type ClaudeCliCheck } from "../api/client";
import CredentialShareAcknowledgment from "../components/CredentialShareAcknowledgment";
import GoogleCredentialHelpModal from "../components/GoogleCredentialHelpModal";
import { listTimezones } from "../constants/timezones";
import { useSetupStatus } from "../context/SetupStatusContext";
import { useActivityHeartbeat } from "../hooks/useActivityHeartbeat";

const TIMEZONE_OPTIONS = listTimezones();

type SettingsState = Awaited<ReturnType<typeof api.getSettings>>;
type ApiStatus = Awaited<ReturnType<typeof api.checkGoogleApiStatus>>;
type AnthropicStatus = Awaited<ReturnType<typeof api.checkAnthropicApiStatus>>;
type CredentialKind = "service_account" | "oauth_client_secret";

export default function SettingsPage() {
  useActivityHeartbeat(null);

  const [settings, setSettings] = useState<SettingsState | null>(null);
  const [myAuthSubject, setMyAuthSubject] = useState<string | null>(null);
  const [newApiKey, setNewApiKey] = useState("");
  const [apiStatus, setApiStatus] = useState<ApiStatus | null>(null);
  const [checkingApiStatus, setCheckingApiStatus] = useState(false);
  const [anthropicStatus, setAnthropicStatus] = useState<AnthropicStatus | null>(null);
  const [checkingAnthropicStatus, setCheckingAnthropicStatus] = useState(false);
  const [pendingUpload, setPendingUpload] = useState<{ kind: CredentialKind; file: File } | null>(null);
  const [fileInputKey, setFileInputKey] = useState(0); // bumped to force-clear the FileInput's displayed filename after cancel/confirm
  const [helpOpened, setHelpOpened] = useState(false);
  const [claudeCliBusy, setClaudeCliBusy] = useState(false);
  const [claudeCliCheck, setClaudeCliCheck] = useState<ClaudeCliCheck | null>(null);
  const [claudeFileInputKey, setClaudeFileInputKey] = useState(0);
  const [cliUsage, setCliUsage] = useState<Awaited<ReturnType<typeof api.cliUsage>> | null>(null);
  const { refresh: refreshSetupStatus } = useSetupStatus();

  const reload = () => {
    api.getSettings().then(setSettings);
    api.cliUsage().then(setCliUsage);
  };
  useEffect(reload, []);
  useEffect(() => {
    api.me().then((me) => setMyAuthSubject(me.auth_subject));
  }, []);

  const checkApiStatus = () => {
    setCheckingApiStatus(true);
    api
      .checkGoogleApiStatus()
      .then(setApiStatus)
      .finally(() => setCheckingApiStatus(false));
  };

  const checkAnthropicStatus = () => {
    setCheckingAnthropicStatus(true);
    api
      .checkAnthropicApiStatus()
      .then(setAnthropicStatus)
      .catch((err: Error) => notifications.show({ message: err.message, color: "red", icon: <IconX size={16} /> }))
      .finally(() => setCheckingAnthropicStatus(false));
  };

  const uploadClaudeCredential = (file: File) => {
    setClaudeCliBusy(true);
    api
      .uploadClaudeCredential(file)
      .then(() => {
        notifications.show({ message: "Credential uploaded", color: "green", icon: <IconCheck size={16} /> });
        setClaudeCliCheck(null);
        reload();
        refreshSetupStatus();
      })
      .catch((err: Error) => notifications.show({ message: err.message, color: "red", icon: <IconX size={16} /> }))
      .finally(() => {
        setClaudeCliBusy(false);
        setClaudeFileInputKey((k) => k + 1);
      });
  };

  const checkClaudeCli = () => {
    setClaudeCliBusy(true);
    api
      .checkClaudeCli()
      .then((result) => {
        setClaudeCliCheck(result);
        refreshSetupStatus();
      })
      .catch((err: Error) => notifications.show({ message: err.message, color: "red", icon: <IconX size={16} /> }))
      .finally(() => setClaudeCliBusy(false));
  };

  if (!settings) return <Text c="dimmed">Loading…</Text>;

  const save = (updates: Record<string, unknown>) => {
    api
      .updateSettings(updates)
      .then((updated) => {
        setSettings(updated as SettingsState);
        if (updated.canceled_batches?.length) {
          notifications.show({
            message: `Asked Anthropic to cancel ${updated.canceled_batches.length} in-flight batch${updated.canceled_batches.length === 1 ? "" : "es"} -- anything already completed is still billed and will still be collected normally.`,
            color: "yellow",
            icon: <IconCheck size={16} />,
          });
        }
        notifications.show({
          message: "Saved — takes effect immediately, no restart needed.",
          color: "green",
          icon: <IconCheck size={16} />,
        });
        refreshSetupStatus();
        api.cliUsage().then(setCliUsage);
        // A just-saved key is already known good -- reflect that without
        // a second round-trip, and clear any stale failure from before.
        if ("anthropic_api_key" in updates) setAnthropicStatus({ valid: true, detail: null });
      })
      .catch((err: Error) =>
        notifications.show({ message: err.message, color: "red", icon: <IconX size={16} /> })
      );
  };

  // Matches cli_week_reset_time's own pattern below: an uncontrolled
  // input (defaultValue, not value) that only saves on blur, with a
  // "did it actually change" guard -- confirmed as a real problem
  // without this: value+onChange on a NumberInput fired a save (and a
  // notification) on every single keystroke while typing a number.
  const saveCapOnBlur = (key: "cli_max_calls_per_5h" | "cli_max_calls_per_day" | "cli_max_calls_per_week") => (
    e: React.FocusEvent<HTMLInputElement>
  ) => {
    const raw = e.target.value;
    const parsed = raw === "" ? null : Number(raw);
    if (parsed !== null && Number.isNaN(parsed)) return;
    if (parsed === (settings[key] ?? null)) return;
    save({ [key]: parsed });
  };

  const confirmUpload = () => {
    if (!pendingUpload) return;
    const { kind, file } = pendingUpload;
    api
      .uploadGoogleCredential(kind, file, true)
      .then(() => {
        notifications.show({ message: "Credential uploaded", color: "green" });
        reload();
        refreshSetupStatus();
        // Only meaningful right away in service-account mode -- an OAuth
        // client secret still needs the one-time consent flow before
        // there's a usable token to trial-call either API with.
        if (kind === "service_account") checkApiStatus();
      })
      .catch(() =>
        notifications.show({ message: "Upload failed — check the file is valid JSON", color: "red", icon: <IconX size={16} /> })
      )
      .finally(() => {
        setPendingUpload(null);
        setFileInputKey((k) => k + 1);
      });
  };

  const cancelUpload = () => {
    setPendingUpload(null);
    setFileInputKey((k) => k + 1);
  };

  return (
    <Stack gap={40} maw={640}>
      <Title order={2}>App API Settings</Title>

      <Stack gap="sm">
        <Title order={4}>Anthropic API</Title>
        <Group gap="xs">
          <Text size="sm" c={settings.anthropic_api_key_set ? "green" : "red"}>
            Status: {settings.anthropic_api_key_set ? `set, ending in ...${settings.anthropic_api_key_last4}` : "not set"}
          </Text>
          {settings.anthropic_api_key_set && anthropicStatus && (
            <Badge color={anthropicStatus.valid ? "green" : "red"} variant="light">
              {anthropicStatus.valid ? "Valid" : "Invalid or expired"}
            </Badge>
          )}
        </Group>
        {anthropicStatus && !anthropicStatus.valid && (
          <Text size="sm" c="red">
            {anthropicStatus.detail} — generate a new key at{" "}
            <Anchor href="https://console.anthropic.com/settings/keys" target="_blank" rel="noreferrer">
              console.anthropic.com
            </Anchor>{" "}
            and paste it below.
          </Text>
        )}
        {settings.anthropic_api_key_set && (
          <Button
            variant="default"
            size="xs"
            leftSection={<IconRefresh size={14} />}
            onClick={checkAnthropicStatus}
            loading={checkingAnthropicStatus}
            w="fit-content"
          >
            Check key now
          </Button>
        )}
        <PasswordInput
          placeholder="New API key"
          value={newApiKey}
          onChange={(e) => setNewApiKey(e.target.value)}
        />
        <Button
          onClick={() => {
            save({ anthropic_api_key: newApiKey });
            setNewApiKey("");
          }}
          disabled={!newApiKey}
          w="fit-content"
        >
          Save key
        </Button>
      </Stack>

      <Stack gap="sm">
        <Group gap="xs" align="baseline">
          <Title order={4}>Google credential — Drive &amp; Vision OCR</Title>
          <Anchor size="sm" onClick={() => setHelpOpened(true)}>
            How do I set this up?
          </Anchor>
        </Group>
        <Text size="sm" c="dimmed">
          One credential for both — Drive access and Vision OCR below always use the exact same Google Cloud
          project, never a separate one for each. This is <Text span fw={600}>your own</Text> credential: it
          applies to every project you create and everyone (including another admin) you invite into those
          projects — a different admin brings their own, under their own account, with no overlap with yours.
        </Text>
        <GoogleCredentialHelpModal
          opened={helpOpened}
          onClose={() => setHelpOpened(false)}
          authSubject={myAuthSubject ?? "<your-authelia-username>"}
        />
        <Select
          label="Auth mode"
          value={settings.google_auth_mode}
          onChange={(v) => v && save({ google_auth_mode: v })}
          data={[
            { value: "service_account", label: "Service account" },
            { value: "oauth", label: "OAuth" },
          ]}
          w={260}
        />

        {settings.google_auth_mode === "service_account" ? (
          <Stack gap={4}>
            <Text size="sm" c={settings.google_service_account_present ? "green" : "red"}>
              Service account key: {settings.google_service_account_present ? "present" : "missing"} (
              {settings.google_service_account_file})
            </Text>
            <FileInput
              key={`sa-${fileInputKey}`}
              placeholder="Upload service_account.json"
              accept="application/json"
              leftSection={<IconUpload size={16} />}
              onChange={(file) => file && setPendingUpload({ kind: "service_account", file })}
              w={320}
            />
          </Stack>
        ) : (
          <Stack gap={4}>
            <Text size="sm" c={settings.google_oauth_client_secret_present ? "green" : "red"}>
              OAuth client secret: {settings.google_oauth_client_secret_present ? "present" : "missing"} (
              {settings.google_oauth_client_secret_file})
            </Text>
            <FileInput
              key={`oauth-${fileInputKey}`}
              placeholder="Upload client_secret.json"
              accept="application/json"
              leftSection={<IconUpload size={16} />}
              onChange={(file) => file && setPendingUpload({ kind: "oauth_client_secret", file })}
              w={320}
            />
            <Text size="sm" c={settings.google_oauth_token_present ? "green" : "yellow"}>
              Browser consent: {settings.google_oauth_token_present ? "completed" : "not completed yet"} — run{" "}
              <Text component="code" fz="sm">
                docker compose run --rm api python -m cli auth google --user {myAuthSubject ?? "<your-authelia-username>"}
              </Text>{" "}
              after uploading the client secret.
            </Text>
          </Stack>
        )}

        <CredentialShareAcknowledgment
          opened={pendingUpload !== null}
          fileName={pendingUpload?.file.name ?? ""}
          onCancel={cancelUpload}
          onConfirm={confirmUpload}
        />

        <Group gap="sm" mt="xs">
          <Button
            size="xs"
            variant="default"
            leftSection={<IconRefresh size={14} />}
            loading={checkingApiStatus}
            onClick={checkApiStatus}
          >
            Check APIs are enabled
          </Button>
          {apiStatus && (
            <Group gap="xs">
              <Badge color={apiStatus.drive.enabled ? "green" : "red"} variant="light">
                Drive: {apiStatus.drive.enabled ? "enabled" : "not enabled"}
              </Badge>
              <Badge color={apiStatus.vision.enabled ? "green" : "red"} variant="light">
                Vision: {apiStatus.vision.enabled ? "enabled" : "not enabled"}
              </Badge>
            </Group>
          )}
        </Group>
        {apiStatus && !apiStatus.drive.enabled && apiStatus.drive.detail && (
          <Text size="xs" c="red">
            Drive: {apiStatus.drive.detail}
          </Text>
        )}
        {apiStatus && !apiStatus.vision.enabled && apiStatus.vision.detail && (
          <Text size="xs" c="red">
            Vision: {apiStatus.vision.detail}
          </Text>
        )}

        <Checkbox
          label="Vision OCR enabled"
          description="A second, independent transcription signal per page (word-level boxes and confidence), to help catch where the main transcription engine might be wrong. Runs automatically on every page once it's past split review — nothing to trigger manually."
          checked={settings.google_vision_enabled}
          onChange={(e) => save({ google_vision_enabled: e.target.checked })}
          mt="xs"
        />
      </Stack>

      <Stack gap="sm">
        <Title order={4}>Claude Pro/Max account (claude -p engine)</Title>
        <Text size="sm" c="dimmed">
          Needed only if "Default engine" below is set to claude -p -- it rides on your Pro/Max plan's usage
          instead of paying per token like the Anthropic API key above. This is <Text span fw={600}>your own</Text>{" "}
          account's login, separate from the Anthropic API key. On your own machine, run{" "}
          <Text component="code" fz="sm">claude login</Text> (a real terminal, not this page -- the alternative
          headless methods turned out to be broken upstream), then find and upload the resulting{" "}
          <Text component="code" fz="sm">~/.claude/.credentials.json</Text> below.
        </Text>
        <Text size="sm" c={settings.claude_credentials_present ? "green" : "red"}>
          Credential: {settings.claude_credentials_present ? "uploaded" : "not uploaded"}
        </Text>
        {claudeCliCheck && claudeCliCheck.usage_limit && (
          <Text size="sm" c="yellow.8">
            Signed in, but at a usage limit: {claudeCliCheck.detail}. Nothing to fix -- auto-submit waits it out and
            resumes by itself.
          </Text>
        )}
        {claudeCliCheck && !claudeCliCheck.usage_limit && (
          <Badge color={claudeCliCheck.ok ? "green" : "red"} variant="light" w="fit-content">
            {claudeCliCheck.ok ? "Verified working" : `Failed: ${claudeCliCheck.detail}`}
          </Badge>
        )}
        {settings.cli_credential_error && (
          <Text size="sm" c="red">
            Paused: {settings.cli_credential_error}. Auto-submit for projects using this engine waits until "Check
            it works" (or the daily check) succeeds -- re-upload the credential below if it's a login problem. It
            never falls back to the Batch API (that only ever runs when explicitly chosen).
          </Text>
        )}
        {settings.claude_credentials_present && (
          <NumberInput
            label="Heartbeat interval (hours)"
            description={
              "A cheap \"reply with one word\" claude -p call the worker runs on this schedule to keep the credential " +
              "exercised even on a day with no real transcription traffic. Blank disables it." +
              (settings.cli_last_heartbeat_at
                ? ` Last ran: ${new Date(settings.cli_last_heartbeat_at).toLocaleString()}.`
                : " Hasn't run yet.")
            }
            value={settings.cli_heartbeat_interval_hours ?? ""}
            onChange={(v) => save({ cli_heartbeat_interval_hours: typeof v === "number" ? v : null })}
            min={1}
            w={420}
          />
        )}
        <FileInput
          key={`claude-${claudeFileInputKey}`}
          placeholder="Upload .credentials.json"
          accept="application/json"
          leftSection={<IconUpload size={16} />}
          onChange={(file) => file && uploadClaudeCredential(file)}
          w={320}
        />
        {settings.claude_credentials_present && (
          <Button
            size="xs"
            variant="default"
            leftSection={<IconRefresh size={14} />}
            onClick={checkClaudeCli}
            loading={claudeCliBusy}
            w="fit-content"
          >
            Check it works
          </Button>
        )}
      </Stack>

      <Stack gap="sm">
        <Title order={4}>Transcription defaults</Title>
        <Select
          label="Default engine"
          description="Controls manual submits (the Submit button below, and `cli submit`) and the automatic background worker once Transcription enabled is on below -- both actually read this now, not just the UI."
          value={settings.journal_default_engine}
          onChange={(v) => v && save({ journal_default_engine: v })}
          data={[
            { value: "batch", label: "Batch API" },
            { value: "cli", label: "claude -p (Pro plan)" },
          ]}
          w={420}
        />
        <Select
          label="Default model"
          value={settings.journal_default_model}
          onChange={(v) => v && save({ journal_default_model: v })}
          data={[
            { value: "claude-opus-5-5", label: "Claude Opus 5.5 — most capable, $4/$20 per MTok" },
            { value: "claude-sonnet-5-5", label: "Claude Sonnet 5.5 — balanced, $2/$10 per MTok" },
            { value: "claude-haiku-5-5", label: "Claude Haiku 5.5 — fastest/cheapest, $0.10/$0.50 per MTok" },
            { value: "claude-fable-5-1", label: "Claude Fable 5.1 — highest quality, $10/$50 per MTok" },
          ]}
          // Batch API (this app's default engine) runs at 50% of these
          // per-token rates -- the figures shown are the standard rate.
          description="Prices shown are standard per-token rates; the Batch API runs at 50% of these."
          w={420}
        />
      </Stack>

      <Stack gap="sm">
        <Title order={4}>Transcription spend</Title>
        <Checkbox
          label="Transcription enabled"
          description={
            settings.transcription_enabled
              ? settings.journal_default_engine === "cli"
                ? "On -- not a one-time action: the background worker automatically submits a few reviewed+ready pages to claude -p every minute, on its own, for as long as this stays on -- spending your Pro/Max plan usage as it goes. (\"Reviewed+ready\" means a human approved that page's split in Split Review -- a page can show as ready without being eligible yet.)"
                : "On -- not a one-time action: the background worker automatically submits every reviewed+ready page to the Batch API the moment enough accumulate (see the threshold below), on its own, for as long as this stays on -- spending real API credit. (\"Reviewed+ready\" means a human approved that page's split in Split Review -- a page can show as ready without being eligible yet.)"
              : "Off -- submitting is blocked server-side (not just hidden in the UI) until you turn this on."
          }
          checked={settings.transcription_enabled}
          onChange={(e) => save({ transcription_enabled: e.target.checked })}
        />
        <NumberInput
          label="Minimum pages before a batch submits"
          description={
            settings.journal_default_engine === "cli"
              ? "Doesn't apply to claude -p -- it submits one page at a time regardless of how many are ready, so there's no inefficiently-small-batch cost to avoid. Only takes effect if you switch the default engine back to Batch API."
              : "Below this, a submit is held rather than fired immediately (an inefficient tiny batch costs about the same overhead as a well-sized one) -- unless it's forced, or a page has been waiting more than 24 hours."
          }
          value={settings.batch_min_pages}
          onChange={(v) => typeof v === "number" && save({ batch_min_pages: v })}
          min={1}
          w={320}
          disabled={settings.journal_default_engine === "cli"}
        />
        <Text size="xs" c="dimmed">
          Two safety guards apply only to the Batch API, since that's the engine that spends real API credit the instant a
          submit fires: turning "Transcription enabled" on doesn't let the worker actually submit for a full minute
          afterward (an accidental click can be caught and undone first), and turning it back off asks Anthropic to
          cancel any batch still in flight -- whatever had already completed by then is still billed and still
          collected normally.
        </Text>
      </Stack>

      <Stack gap="sm">
        <Title order={4}>claude -p usage caps</Title>
        <Text size="sm" c="dimmed">
          Hard ceilings this app tracks and enforces itself on real claude -p calls -- not a read of your actual Pro/Max
          plan limits (there's no API for that), just a separate, self-imposed stop so this app can't run past a number
          you've set. Leave a field blank for no cap on that window.
        </Text>
        <Group gap="md">
          <NumberInput
            label="Max calls per 5-hour window"
            description="Fixed blocks from local midnight (00:00, 05:00, ...), not a rolling window."
            defaultValue={settings.cli_max_calls_per_5h ?? undefined}
            onBlur={saveCapOnBlur("cli_max_calls_per_5h")}
            min={0}
            w={260}
          />
          <NumberInput
            label="Max calls per day"
            description="Resets at local midnight."
            defaultValue={settings.cli_max_calls_per_day ?? undefined}
            onBlur={saveCapOnBlur("cli_max_calls_per_day")}
            min={0}
            w={220}
          />
          <NumberInput
            label="Max calls per week"
            description="Resets at the day/time below."
            defaultValue={settings.cli_max_calls_per_week ?? undefined}
            onBlur={saveCapOnBlur("cli_max_calls_per_week")}
            min={0}
            w={220}
          />
        </Group>
        <Group gap="md">
          <Select
            label="Week resets on"
            value={settings.cli_week_reset_day}
            onChange={(v) => v && save({ cli_week_reset_day: v })}
            data={["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"].map((d) => ({
              value: d,
              label: d[0].toUpperCase() + d.slice(1),
            }))}
            w={180}
          />
          <TextInput
            label="Reset time"
            placeholder="00:00"
            defaultValue={settings.cli_week_reset_time}
            onBlur={(e) => e.target.value !== settings.cli_week_reset_time && save({ cli_week_reset_time: e.target.value })}
            w={140}
          />
          <Select
            label="Time zone"
            placeholder="Search time zones..."
            data={TIMEZONE_OPTIONS}
            value={settings.cli_timezone}
            onChange={(v) => v && save({ cli_timezone: v })}
            searchable
            nothingFoundMessage="No matching time zone"
            w={280}
          />
        </Group>
        {cliUsage && (
          <Group gap="lg">
            {cliUsage.windows.map((w) => (
              <Text size="xs" c="dimmed" key={w.window}>
                {{ "5h": "5-hour", day: "Daily", week: "Weekly" }[w.window]}: {w.used}
                {w.max !== null ? ` / ${w.max}` : ""} used, resets {new Date(w.resets_at).toLocaleString()}
              </Text>
            ))}
          </Group>
        )}
      </Stack>

      <Stack gap="sm">
        <Title order={4}>Authelia</Title>
        <Text size="sm" c="dimmed">
          Header names Authelia's verify response returns, and which Authelia group grants admin access here. Shown for
          reference only: they apply to every admin, so they're set in the server's <Code>.env</Code> (
          <Code>AUTHELIA_USER_HEADER</Code>, <Code>AUTHELIA_GROUPS_HEADER</Code>, <Code>AUTHELIA_EMAIL_HEADER</Code>,{" "}
          <Code>JOURNAL_ADMIN_GROUP</Code>) and take effect once the containers are recreated.
        </Text>
        <TextInput label="User header" value={settings.authelia_user_header} readOnly variant="filled" w={260} />
        <TextInput label="Groups header" value={settings.authelia_groups_header} readOnly variant="filled" w={260} />
        <TextInput label="Email header" value={settings.authelia_email_header} readOnly variant="filled" w={260} />
        <TextInput label="Admin group" value={settings.journal_admin_group} readOnly variant="filled" w={260} />
      </Stack>
    </Stack>
  );
}
