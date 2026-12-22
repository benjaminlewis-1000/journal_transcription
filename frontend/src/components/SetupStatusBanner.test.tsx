import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import SetupStatusBanner from "./SetupStatusBanner";
import { api } from "../api/client";
import { SetupStatusProvider } from "../context/SetupStatusContext";
import { renderWithProviders } from "../test/renderWithProviders";

vi.mock("../api/client");
vi.mock("@mantine/notifications", () => ({ notifications: { show: vi.fn() } }));

const ISSUE = {
  id: "anthropic_api_key",
  severity: "warning" as const,
  title: "No Anthropic API key configured",
  detail: "The Batch API engine needs it.",
  steps: ["Get a key.", "Paste it into Settings."],
  action: { label: "Open Settings", to: "/admin/settings" },
};

function renderBanner(isAdmin: boolean) {
  return renderWithProviders(
    <SetupStatusProvider isAdmin={isAdmin}>
      <SetupStatusBanner />
    </SetupStatusProvider>
  );
}

describe("SetupStatusBanner", () => {
  it("renders nothing for a non-admin", () => {
    renderBanner(false);
    expect(api.setupStatus).not.toHaveBeenCalled();
  });

  it("renders nothing when there are no issues", async () => {
    vi.mocked(api.setupStatus).mockResolvedValue([]);
    renderBanner(true);

    await waitFor(() => expect(api.setupStatus).toHaveBeenCalled());
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });

  it("shows the issue count for an admin and opens details", async () => {
    vi.mocked(api.setupStatus).mockResolvedValue([ISSUE]);
    const user = userEvent.setup();
    renderBanner(true);

    expect(await screen.findByText(/1 setup issue/)).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: /view details/i }));
    expect(await screen.findByText("No Anthropic API key configured")).toBeInTheDocument();
    expect(screen.getByText("Get a key.")).toBeInTheDocument();
  });

  it("can be dismissed", async () => {
    vi.mocked(api.setupStatus).mockResolvedValue([ISSUE]);
    const user = userEvent.setup();
    renderBanner(true);

    await screen.findByText(/1 setup issue/);
    await user.click(screen.getByRole("button", { name: "Close" }));

    await waitFor(() => expect(screen.queryByRole("alert")).not.toBeInTheDocument());
  });

  const RESEND = {
    id: "upload_unconfirmed_b1",
    severity: "error" as const,
    title: "Can't tell whether 2 pages in 'P' reached Anthropic",
    detail: "No clear answer.",
    steps: ["Send them again to have them transcribed."],
    action: {
      label: "Send them again",
      post: "/projects/p1/batches/b1/resend",
      confirm: "If these 2 pages did reach Anthropic, sending them again means paying for them twice. Send them again?",
    },
  };

  it("asks before a button that does something, then does it and refreshes", async () => {
    vi.mocked(api.setupStatus).mockResolvedValueOnce([RESEND]).mockResolvedValue([]);
    vi.mocked(api.runSetupAction).mockResolvedValue({ pages: 2 });
    const user = userEvent.setup();
    renderBanner(true);

    await user.click(await screen.findByRole("button", { name: /view details/i }));
    await user.click(await screen.findByRole("button", { name: "Send them again" }));

    expect(await screen.findByText(/paying for them twice/)).toBeInTheDocument();
    expect(api.runSetupAction).not.toHaveBeenCalled();
    const dialog = screen.getByRole("dialog", { name: "Send them again" });
    await user.click(within(dialog).getByRole("button", { name: "Send them again" }));

    await waitFor(() => expect(api.runSetupAction).toHaveBeenCalledWith("/projects/p1/batches/b1/resend"));
    await waitFor(() => expect(api.setupStatus).toHaveBeenCalledTimes(2));
  });

  it("does nothing when the question is cancelled", async () => {
    vi.mocked(api.setupStatus).mockResolvedValue([RESEND]);
    vi.mocked(api.runSetupAction).mockClear();
    const user = userEvent.setup();
    renderBanner(true);

    await user.click(await screen.findByRole("button", { name: /view details/i }));
    await user.click(await screen.findByRole("button", { name: "Send them again" }));
    await user.click(await screen.findByRole("button", { name: "Cancel" }));

    await waitFor(() => expect(screen.queryByText(/paying for them twice/)).not.toBeInTheDocument());
    expect(api.runSetupAction).not.toHaveBeenCalled();
  });

  it("shows why when the button's call fails", async () => {
    vi.mocked(api.setupStatus).mockResolvedValue([RESEND]);
    vi.mocked(api.runSetupAction).mockRejectedValue(new Error("This upload has already been settled"));
    const user = userEvent.setup();
    renderBanner(true);

    await user.click(await screen.findByRole("button", { name: /view details/i }));
    await user.click(await screen.findByRole("button", { name: "Send them again" }));
    const dialog = await screen.findByRole("dialog", { name: "Send them again" });
    await user.click(within(dialog).getByRole("button", { name: "Send them again" }));

    const { notifications } = await import("@mantine/notifications");
    await waitFor(() =>
      expect(notifications.show).toHaveBeenCalledWith(expect.objectContaining({ message: "This upload has already been settled", color: "red" }))
    );
    expect(screen.getByRole("dialog", { name: "Send them again" })).toBeInTheDocument(); // left open to try again or cancel
  });
});
