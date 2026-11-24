import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import SetupStatusBanner from "./SetupStatusBanner";
import { api } from "../api/client";
import { SetupStatusProvider } from "../context/SetupStatusContext";
import { renderWithProviders } from "../test/renderWithProviders";

vi.mock("../api/client");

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
});
