import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import AccountPage from "./AccountPage";
import { api } from "../api/client";
import { renderWithProviders } from "../test/renderWithProviders";

vi.mock("../api/client");

function mockUsageAndProjects() {
  vi.mocked(api.myUsage).mockResolvedValue([]);
  vi.mocked(api.listProjects).mockResolvedValue([]);
}

describe("AccountPage", () => {
  it("shows who's signed in and their current timezone", async () => {
    vi.mocked(api.me).mockResolvedValue({ id: "1", auth_subject: "mom", display_name: "Mom", is_admin: false, timezone: "America/New_York" });
    mockUsageAndProjects();

    renderWithProviders(<AccountPage />);

    await waitFor(() => expect(screen.getByText("mom")).toBeInTheDocument());
    expect(screen.getByRole("textbox", { name: "Your timezone" })).toHaveValue("America/New_York");
  });

  it("lets a non-admin user change and save their own timezone", async () => {
    vi.mocked(api.me).mockResolvedValue({ id: "1", auth_subject: "mom", display_name: "Mom", is_admin: false, timezone: "UTC" });
    vi.mocked(api.updateMyPreferences).mockResolvedValue({ id: "1", auth_subject: "mom", display_name: "Mom", is_admin: false, timezone: "Asia/Tokyo" });
    mockUsageAndProjects();
    const user = userEvent.setup();

    renderWithProviders(<AccountPage />);
    await waitFor(() => expect(screen.getByDisplayValue("UTC")).toBeInTheDocument());

    await user.click(screen.getByRole("textbox", { name: "Your timezone" }));
    await user.click(await screen.findByText("Asia/Tokyo"));

    expect(api.updateMyPreferences).toHaveBeenCalledWith({ timezone: "Asia/Tokyo" });
  });
});
