import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import SettingsPage from "./SettingsPage";
import { api } from "../api/client";
import { notifications } from "@mantine/notifications";
import { renderWithProviders } from "../test/renderWithProviders";

vi.mock("../api/client");
vi.mock("@mantine/notifications", () => ({ notifications: { show: vi.fn() } }));

beforeEach(() => {
  vi.mocked(api.me).mockResolvedValue({ id: "u1", auth_subject: "root", display_name: "root", is_admin: true, timezone: "UTC" });
  vi.mocked(api.cliUsage).mockResolvedValue({ windows: [] });
});

const BASE_SETTINGS = {
  authelia_user_header: "Remote-User",
  authelia_groups_header: "Remote-Groups",
  authelia_email_header: "Remote-Email",
  journal_admin_group: "admins",
  google_auth_mode: "service_account" as const,
  google_service_account_file: "/secrets/google_service_account.json",
  google_service_account_present: false,
  google_oauth_client_secret_file: "/secrets/google_client_secret.json",
  google_oauth_client_secret_present: false,
  google_oauth_token_cache: "/secrets/google_token.json",
  google_oauth_token_present: false,
  anthropic_api_key_set: false,
  anthropic_api_key_last4: null,
  claude_credentials_present: false,
  journal_default_engine: "batch" as const,
  journal_default_model: "claude-sonnet-5-5",
  google_vision_enabled: false,
  transcription_enabled: false,
  batch_min_pages: 20,
  cli_max_calls_per_5h: null,
  cli_max_calls_per_day: null,
  cli_max_calls_per_week: null,
  cli_week_reset_day: "monday",
  cli_week_reset_time: "00:00",
  cli_timezone: "UTC",
  cli_heartbeat_interval_hours: 24,
  cli_last_heartbeat_at: null,
  cli_credential_error: null,
};

describe("SettingsPage", () => {
  it("shows the Anthropic key as not set initially", async () => {
    vi.mocked(api.getSettings).mockResolvedValue(BASE_SETTINGS);

    renderWithProviders(<SettingsPage />);

    expect(await screen.findByText(/not set/)).toBeInTheDocument();
  });

  it("saves a new Anthropic key and shows the masked status", async () => {
    vi.mocked(api.getSettings).mockResolvedValue(BASE_SETTINGS);
    vi.mocked(api.updateSettings).mockResolvedValue({
      ...BASE_SETTINGS,
      anthropic_api_key_set: true,
      anthropic_api_key_last4: "6789",
    });

    const user = userEvent.setup();
    renderWithProviders(<SettingsPage />);

    await screen.findByText(/not set/);
    await user.type(screen.getByPlaceholderText("New API key"), "sk-abcd-6789");
    await user.click(screen.getByRole("button", { name: "Save key" }));

    await waitFor(() => expect(api.updateSettings).toHaveBeenCalledWith({ anthropic_api_key: "sk-abcd-6789" }));
    expect(await screen.findByText(/ending in ...6789/)).toBeInTheDocument();
  });

  it("shows the app-wide Authelia fields read-only and never saves them", async () => {
    // Env-only since audit 2026-12-15 #7: the backend rejects them on PUT.
    vi.mocked(api.getSettings).mockResolvedValue(BASE_SETTINGS);

    const user = userEvent.setup();
    renderWithProviders(<SettingsPage />);

    const adminGroup = await screen.findByLabelText("Admin group");
    expect(adminGroup).toHaveValue("admins");
    expect(adminGroup).toHaveAttribute("readonly");
    for (const label of ["User header", "Groups header", "Email header"]) {
      expect(screen.getByLabelText(label)).toHaveAttribute("readonly");
    }
    await user.type(adminGroup, "everyone");
    await user.tab();
    expect(adminGroup).toHaveValue("admins");
    expect(api.updateSettings).not.toHaveBeenCalled();
  });

  it("saves the daily call cap only once, on blur -- not on every keystroke", async () => {
    vi.mocked(api.getSettings).mockResolvedValue(BASE_SETTINGS);
    vi.mocked(api.updateSettings).mockResolvedValue({ ...BASE_SETTINGS, cli_max_calls_per_day: 50 });

    const user = userEvent.setup();
    renderWithProviders(<SettingsPage />);

    const input = await screen.findByLabelText("Max calls per day");
    await user.type(input, "50");
    expect(api.updateSettings).not.toHaveBeenCalled();

    await user.tab();

    await waitFor(() => expect(api.updateSettings).toHaveBeenCalledWith({ cli_max_calls_per_day: 50 }));
    expect(api.updateSettings).toHaveBeenCalledTimes(1);
  });

  it("doesn't re-save the call cap on blur if the value never actually changed", async () => {
    vi.mocked(api.getSettings).mockResolvedValue({ ...BASE_SETTINGS, cli_max_calls_per_day: 50 });

    const user = userEvent.setup();
    renderWithProviders(<SettingsPage />);

    const input = await screen.findByLabelText("Max calls per day");
    await user.click(input);
    await user.tab();

    expect(api.updateSettings).not.toHaveBeenCalled();
  });

  it("surfaces the backend's rejection when a saved key turns out invalid", async () => {
    vi.mocked(api.getSettings).mockResolvedValue(BASE_SETTINGS);
    vi.mocked(api.updateSettings).mockRejectedValue(new Error("This key doesn't look valid: Key is invalid, revoked, or past its expiration date"));

    const user = userEvent.setup();
    renderWithProviders(<SettingsPage />);

    await screen.findByText(/not set/);
    await user.type(screen.getByPlaceholderText("New API key"), "sk-bad");
    await user.click(screen.getByRole("button", { name: "Save key" }));

    await waitFor(() =>
      expect(notifications.show).toHaveBeenCalledWith(expect.objectContaining({ message: expect.stringContaining("doesn't look valid") }))
    );
  });

  it("lets an admin recheck an already-saved key and shows it's since gone invalid", async () => {
    vi.mocked(api.getSettings).mockResolvedValue({
      ...BASE_SETTINGS,
      anthropic_api_key_set: true,
      anthropic_api_key_last4: "6789",
    });
    vi.mocked(api.checkAnthropicApiStatus).mockResolvedValue({
      valid: false,
      detail: "Key is invalid, revoked, or past its expiration date",
    });

    const user = userEvent.setup();
    renderWithProviders(<SettingsPage />);

    await screen.findByText(/ending in ...6789/);
    await user.click(screen.getByRole("button", { name: /check key now/i }));

    expect(await screen.findByText("Invalid or expired")).toBeInTheDocument();
    expect(screen.getByText(/generate a new key/)).toBeInTheDocument();
  });

  it("shows Drive and Vision merged into one credential section, with a Vision toggle", async () => {
    vi.mocked(api.getSettings).mockResolvedValue(BASE_SETTINGS);

    renderWithProviders(<SettingsPage />);

    await screen.findByText("Google credential — Drive & Vision OCR", { exact: false });
    expect(screen.getByText("Vision OCR enabled")).toBeInTheDocument();
    expect(screen.queryByText("Phase 2: Google Vision OCR")).not.toBeInTheDocument();
  });

  it("opens the setup-help modal instead of always showing the full instructions inline", async () => {
    vi.mocked(api.getSettings).mockResolvedValue(BASE_SETTINGS);

    const user = userEvent.setup();
    renderWithProviders(<SettingsPage />);

    await screen.findByText(/not set/);
    expect(screen.queryByText(/Cloud Vision API/)).not.toBeInTheDocument();

    await user.click(screen.getByText("How do I set this up?"));

    expect(await screen.findByText(/Cloud Vision API/)).toBeInTheDocument();
  });

  it("checks both APIs' status and shows the result as badges", async () => {
    vi.mocked(api.getSettings).mockResolvedValue(BASE_SETTINGS);
    vi.mocked(api.checkGoogleApiStatus).mockResolvedValue({
      drive: { enabled: true, detail: null },
      vision: { enabled: false, detail: "API is not enabled for this Google Cloud project." },
    });

    const user = userEvent.setup();
    renderWithProviders(<SettingsPage />);

    await screen.findByText(/not set/);
    await user.click(screen.getByRole("button", { name: /check apis are enabled/i }));

    expect(await screen.findByText(/Drive: enabled/)).toBeInTheDocument();
    expect(screen.getByText(/Vision: not enabled/)).toBeInTheDocument();
    expect(screen.getByText(/API is not enabled for this Google Cloud project/)).toBeInTheDocument();
  });

  it("shows the share-acknowledgment modal before uploading, and does not upload until confirmed", async () => {
    vi.mocked(api.getSettings).mockResolvedValue(BASE_SETTINGS);
    vi.mocked(api.uploadGoogleCredential).mockResolvedValue({ ok: true, path: "/secrets/google_service_account.json" });

    const user = userEvent.setup();
    renderWithProviders(<SettingsPage />);

    await screen.findByText(/not set/);
    const file = new File([JSON.stringify({ type: "service_account" })], "sa.json", { type: "application/json" });
    const input = document.querySelector('input[type="file"]') as HTMLInputElement;
    await user.upload(input, file);

    expect(await screen.findByText("will make it the one Google credential for", { exact: false })).toBeInTheDocument();
    expect(api.uploadGoogleCredential).not.toHaveBeenCalled();

    const dialog = screen.getByRole("dialog");
    const confirmButton = within(dialog).getByRole("button", { name: "Upload" });
    expect(confirmButton).toBeDisabled();
    await user.click(within(dialog).getByRole("checkbox"));
    expect(confirmButton).toBeEnabled();
    await user.click(confirmButton);

    await waitFor(() => expect(api.uploadGoogleCredential).toHaveBeenCalledWith("service_account", file, true));
  });

  it("cancelling the acknowledgment modal does not upload anything", async () => {
    vi.mocked(api.getSettings).mockResolvedValue(BASE_SETTINGS);

    const user = userEvent.setup();
    renderWithProviders(<SettingsPage />);

    await screen.findByText(/not set/);
    const file = new File([JSON.stringify({ type: "service_account" })], "sa.json", { type: "application/json" });
    const input = document.querySelector('input[type="file"]') as HTMLInputElement;
    await user.upload(input, file);

    await screen.findByText("will make it the one Google credential for", { exact: false });
    await user.click(screen.getByRole("button", { name: "Cancel" }));

    expect(api.uploadGoogleCredential).not.toHaveBeenCalled();
  });

  it("automatically re-checks API status right after a confirmed service-account upload", async () => {
    vi.mocked(api.getSettings).mockResolvedValue(BASE_SETTINGS);
    vi.mocked(api.uploadGoogleCredential).mockResolvedValue({ ok: true, path: "/secrets/google_service_account.json" });
    vi.mocked(api.checkGoogleApiStatus).mockResolvedValue({
      drive: { enabled: true, detail: null },
      vision: { enabled: true, detail: null },
    });

    const user = userEvent.setup();
    renderWithProviders(<SettingsPage />);

    await screen.findByText(/not set/);
    const file = new File([JSON.stringify({ type: "service_account" })], "sa.json", { type: "application/json" });
    const input = document.querySelector('input[type="file"]') as HTMLInputElement;
    await user.upload(input, file);
    await screen.findByText("will make it the one Google credential for", { exact: false });
    const dialog = screen.getByRole("dialog");
    await user.click(within(dialog).getByRole("checkbox"));
    await user.click(within(dialog).getByRole("button", { name: "Upload" }));

    await waitFor(() => expect(api.checkGoogleApiStatus).toHaveBeenCalled());
    expect(await screen.findByText(/Vision: enabled/)).toBeInTheDocument();
  });

  it("switches the Google auth mode and shows the OAuth fields", async () => {
    vi.mocked(api.getSettings).mockResolvedValue(BASE_SETTINGS);
    vi.mocked(api.updateSettings).mockResolvedValue({ ...BASE_SETTINGS, google_auth_mode: "oauth" });

    const user = userEvent.setup();
    renderWithProviders(<SettingsPage />);

    await screen.findByText(/not set/);
    await user.click(screen.getAllByLabelText("Auth mode")[0]);
    await user.click(await screen.findByText("OAuth"));

    await waitFor(() => expect(api.updateSettings).toHaveBeenCalledWith({ google_auth_mode: "oauth" }));
  });

  it("shows a usage limit from Check it works as a limit, not a failed credential", async () => {
    // Audit #8: a plan limit used to show (and be stored) as a broken credential.
    vi.mocked(api.getSettings).mockResolvedValue({ ...BASE_SETTINGS, claude_credentials_present: true });
    vi.mocked(api.checkClaudeCli).mockResolvedValue({
      ok: false,
      detail: "You've hit your session limit · resets 3pm",
      usage_limit: true,
    });

    const user = userEvent.setup();
    renderWithProviders(<SettingsPage />);
    await user.click(await screen.findByRole("button", { name: "Check it works" }));

    expect(await screen.findByText(/Signed in, but at a usage limit: You've hit your session limit/)).toBeInTheDocument();
    expect(screen.queryByText(/^Failed:/)).not.toBeInTheDocument();
  });

  it("still shows a real credential failure as failed", async () => {
    vi.mocked(api.getSettings).mockResolvedValue({ ...BASE_SETTINGS, claude_credentials_present: true });
    vi.mocked(api.checkClaudeCli).mockResolvedValue({ ok: false, detail: "Not logged in · Please run /login", usage_limit: false });

    const user = userEvent.setup();
    renderWithProviders(<SettingsPage />);
    await user.click(await screen.findByRole("button", { name: "Check it works" }));

    expect(await screen.findByText("Failed: Not logged in · Please run /login")).toBeInTheDocument();
  });

});
