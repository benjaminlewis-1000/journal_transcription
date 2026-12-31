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

  it("opens a project's members from its row, in the edit window's Members tab", async () => {
    mockEmptyLists();
    vi.mocked(api.listProjects).mockResolvedValue([
      { id: "p1", name: "Mine", source_type: "local", source_path_or_folder_id: "/scans", grouping_rule: "subfolder", languages: ["en"], archived: false, can_manage: true },
      { id: "p2", name: "Theirs", source_type: "local", source_path_or_folder_id: "/other", grouping_rule: "subfolder", languages: ["en"], archived: false, can_manage: false },
    ]);
    vi.mocked(api.listMembers).mockResolvedValue([
      { user_id: "u1", auth_subject: "root", display_name: "root", role: "owner", project_admin: true },
      { user_id: "u2", auth_subject: "mom", display_name: "Mom", role: "viewer", project_admin: false },
    ]);
    const user = userEvent.setup();
    renderWithProviders(<AdminPanel />);

    await screen.findByText("Theirs");
    // One Members button: for the project this admin manages.
    expect(screen.getAllByRole("button", { name: "Members" })).toHaveLength(1);
    // The old form at the bottom of the tab is gone.
    expect(screen.queryByText("Project membership")).not.toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Members" }));
    expect(await screen.findByRole("tab", { name: "Members" })).toHaveAttribute("aria-selected", "true");
    expect(api.listMembers).toHaveBeenCalledWith("p1");
    expect(await screen.findByText("Owner (admin)")).toBeInTheDocument();

    // A change there is saved at once, and the panel's lists (users, audit
    // log) are fetched again to show it.
    vi.mocked(api.addMember).mockResolvedValue({ ok: true });
    const auditFetches = vi.mocked(api.auditLog).mock.calls.length;
    await user.click(screen.getByRole("textbox", { name: "Role for mom" }));
    await user.click(screen.getByRole("option", { name: "Editor" }));
    await waitFor(() => expect(api.addMember).toHaveBeenCalledWith("p1", "mom", "editor"));
    await waitFor(() => expect(vi.mocked(api.auditLog).mock.calls.length).toBeGreaterThan(auditFetches));
  });

  it("opens Edit on the Settings tab", async () => {
    mockEmptyLists();
    vi.mocked(api.listProjects).mockResolvedValue([
      { id: "p1", name: "Mine", source_type: "local", source_path_or_folder_id: "/scans", grouping_rule: "subfolder", languages: ["en"], archived: false, can_manage: true },
    ]);
    const user = userEvent.setup();
    renderWithProviders(<AdminPanel />);

    await user.click(await screen.findByRole("button", { name: "Edit" }));
    expect(await screen.findByRole("tab", { name: "Settings" })).toHaveAttribute("aria-selected", "true");
    expect(screen.getByDisplayValue("Mine")).toBeInTheDocument();
  });
});
