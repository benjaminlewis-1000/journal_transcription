import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import AdminPanel from "./AdminPanel";
import { api } from "../api/client";
import { renderWithProviders } from "../test/renderWithProviders";

vi.mock("../api/client");

function mockEmptyLists() {
  vi.mocked(api.listUsers).mockResolvedValue([]);
  vi.mocked(api.listProjects).mockResolvedValue([]);
  vi.mocked(api.usageReport).mockResolvedValue([]);
  vi.mocked(api.auditLog).mockResolvedValue([]);
  vi.mocked(api.me).mockResolvedValue({ id: "u1", auth_subject: "root", display_name: "root", is_admin: true, timezone: "UTC" });
}

describe("AdminPanel", () => {
  it("creates a project with English defaulted in languages", async () => {
    mockEmptyLists();
    vi.mocked(api.createProject).mockResolvedValue({
      id: "p1",
      name: "New Project",
      source_type: "local",
      source_path_or_folder_id: "/scans",
      grouping_rule: "prefix",
      languages: ["en"],
      archived: false,
    });

    const user = userEvent.setup();
    renderWithProviders(<AdminPanel />);

    await waitFor(() => expect(screen.getByText("New project")).toBeInTheDocument());

    await user.type(screen.getByLabelText("Project name"), "New Project");
    await user.type(screen.getByLabelText("Folder path"), "/scans");
    await user.click(screen.getByRole("button", { name: "Create project" }));

    await waitFor(() => expect(api.createProject).toHaveBeenCalled());
    expect(api.createProject).toHaveBeenCalledWith(
      expect.objectContaining({ name: "New Project", source_path_or_folder_id: "/scans", languages: ["en"], grouping_rule: "subfolder" })
    );
  });

  it("disables project creation until name and source are filled in", async () => {
    mockEmptyLists();
    renderWithProviders(<AdminPanel />);

    await waitFor(() => expect(screen.getByText("New project")).toBeInTheDocument());
    expect(screen.getByRole("button", { name: "Create project" })).toBeDisabled();
  });

  it("lists existing users in the Users tab", async () => {
    vi.mocked(api.listUsers).mockResolvedValue([
      { id: "u1", auth_subject: "ben", display_name: "Ben", is_admin: true },
    ]);
    vi.mocked(api.listProjects).mockResolvedValue([]);
    vi.mocked(api.usageReport).mockResolvedValue([]);
    vi.mocked(api.auditLog).mockResolvedValue([]);

    const user = userEvent.setup();
    renderWithProviders(<AdminPanel />);

    await waitFor(() => expect(screen.getByText("New project")).toBeInTheDocument());
    await user.click(screen.getByRole("tab", { name: /users/i }));

    expect(await screen.findByText("ben")).toBeInTheDocument();
  });
});
