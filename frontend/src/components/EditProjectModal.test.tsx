import { MantineProvider } from "@mantine/core";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";
import EditProjectModal from "./EditProjectModal";
import { api, Project } from "../api/client";
import { theme } from "../theme";

vi.mock("../api/client");

const PROJECT: Project = {
  id: "p1",
  name: "Brazil Mission",
  source_type: "local",
  source_path_or_folder_id: "/old/path",
  grouping_rule: "prefix",
  languages: ["en"],
  archived: false,
};

function renderModal(project: Project | null = PROJECT) {
  const onCancel = vi.fn();
  const onSave = vi.fn();
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter>
        <EditProjectModal opened={true} project={project} onCancel={onCancel} onSave={onSave} />
      </MemoryRouter>
    </MantineProvider>
  );
  return { onCancel, onSave };
}

describe("EditProjectModal", () => {
  it("pre-fills the form from the given project", () => {
    renderModal();

    expect(screen.getByDisplayValue("Brazil Mission")).toBeInTheDocument();
    expect(screen.getByDisplayValue("/old/path")).toBeInTheDocument();
  });

  it("saves the edited fields", async () => {
    const user = userEvent.setup();
    const { onSave } = renderModal();

    const nameInput = screen.getByLabelText("Project name");
    await user.clear(nameInput);
    await user.type(nameInput, "Renamed Mission");

    const pathInput = screen.getByLabelText("Folder path");
    await user.clear(pathInput);
    await user.type(pathInput, "/new/path");

    await user.click(screen.getByRole("button", { name: "Save changes" }));

    expect(onSave).toHaveBeenCalledWith(
      expect.objectContaining({ name: "Renamed Mission", source_path_or_folder_id: "/new/path", source_type: "local" })
    );
  });

  it("lets the admin change the grouping rule afterward", async () => {
    const user = userEvent.setup();
    const { onSave } = renderModal();

    await user.click(screen.getByRole("textbox", { name: "Group pages into notebooks by" }));
    await user.click(await screen.findByText("By folder"));
    await user.click(screen.getByRole("button", { name: "Save changes" }));

    expect(onSave).toHaveBeenCalledWith(expect.objectContaining({ grouping_rule: "subfolder" }));
  });

  it("switches to the Drive folder picker when source type changes", async () => {
    const user = userEvent.setup();
    renderModal();

    await user.click(screen.getByRole("textbox", { name: "Source" }));
    await user.click(await screen.findByText("Google Drive folder"));

    expect(screen.getByText("Drive folder")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /browse/i })).toBeInTheDocument();
  });

  it("has no Members tab for a project this admin doesn't manage", () => {
    renderModal({ ...PROJECT, can_manage: false });
    expect(screen.queryByRole("tab", { name: "Members" })).not.toBeInTheDocument();
    expect(screen.getByDisplayValue("Brazil Mission")).toBeInTheDocument();
  });

  it("gives its own admin a Members tab, and opens on it when asked", async () => {
    vi.mocked(api.listMembers).mockResolvedValue([
      { user_id: "u-root", auth_subject: "root", display_name: "root", role: "owner", project_admin: true },
    ]);
    vi.mocked(api.listUsers).mockResolvedValue([]);
    const onCancel = vi.fn();
    render(
      <MantineProvider theme={theme}>
        <MemoryRouter>
          <EditProjectModal opened={true} project={{ ...PROJECT, can_manage: true }} tab="members" onCancel={onCancel} onSave={vi.fn()} />
        </MemoryRouter>
      </MantineProvider>
    );

    expect(screen.getByRole("tab", { name: "Members" })).toHaveAttribute("aria-selected", "true");
    expect(await screen.findByText("Owner (admin)")).toBeInTheDocument();
    expect(api.listMembers).toHaveBeenCalledWith("p1");
    // The settings are a tab away, still with their own Save.
    const user = userEvent.setup();
    await user.click(screen.getByRole("tab", { name: "Settings" }));
    expect(screen.getByDisplayValue("Brazil Mission")).toBeInTheDocument();
    await user.click(screen.getByRole("tab", { name: "Members" }));
    await user.click(await screen.findByRole("button", { name: "Done" }));
    expect(onCancel).toHaveBeenCalled();
  });

  it("renders nothing when no project is given", () => {
    const { container } = render(
      <MantineProvider theme={theme}>
        <MemoryRouter>
          <EditProjectModal opened={true} project={null} onCancel={vi.fn()} onSave={vi.fn()} />
        </MemoryRouter>
      </MantineProvider>
    );
    expect(container.querySelector('[role="dialog"]')).not.toBeInTheDocument();
  });
});
