import { MantineProvider } from "@mantine/core";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import ProjectMembers from "./ProjectMembers";
import { api, AppUser, ProjectMemberInfo } from "../api/client";
import { theme } from "../theme";

vi.mock("../api/client");

const MEMBERS: ProjectMemberInfo[] = [
  { user_id: "u-root", auth_subject: "root", display_name: "root", role: "owner", project_admin: true },
  { user_id: "u-mom", auth_subject: "mom", display_name: "Mom", role: "viewer", project_admin: false },
];
const USERS: AppUser[] = [
  { id: "u-root", auth_subject: "root", display_name: "root", is_admin: true },
  { id: "u-mom", auth_subject: "mom", display_name: "Mom", is_admin: false },
  { id: "u-bea", auth_subject: "bea", display_name: "Bea", is_admin: false },
  { id: "u-cy", auth_subject: "cy", display_name: "cy", is_admin: false },
];

function show() {
  const onChanged = vi.fn();
  render(
    <MantineProvider theme={theme}>
      <ProjectMembers projectId="p1" onChanged={onChanged} />
    </MantineProvider>
  );
  return onChanged;
}

const optionTexts = () => screen.getAllByRole("option").map((option) => option.textContent);
// A role picker's box (a Select's label also names its list of choices).
const roleBox = (name: string) => screen.getByRole("textbox", { name });

describe("ProjectMembers", () => {
  beforeEach(() => {
    vi.mocked(api.listMembers).mockReset();
    vi.mocked(api.listMembers).mockResolvedValue(MEMBERS);
    vi.mocked(api.listUsers).mockReset();
    vi.mocked(api.listUsers).mockResolvedValue(USERS);
    vi.mocked(api.addMember).mockReset();
    vi.mocked(api.addMember).mockResolvedValue({ ok: true });
    vi.mocked(api.removeMember).mockReset();
    vi.mocked(api.removeMember).mockResolvedValue({ ok: true });
  });

  it("lists the members, with no role picker or Remove for the project's own admin", async () => {
    show();
    const rows = await screen.findAllByTestId("member-row");
    expect(rows).toHaveLength(2);
    expect(within(rows[0]).getByText("Owner (admin)")).toBeInTheDocument();
    expect(within(rows[0]).queryByRole("button", { name: "Remove" })).not.toBeInTheDocument();
    expect(within(rows[1]).getByText("Mom")).toBeInTheDocument();
    expect(within(rows[1]).getByText("mom")).toBeInTheDocument();
    expect(within(rows[1]).getByRole("textbox", { name: "Role for mom" })).toHaveValue("Viewer");
  });

  it("offers everyone who has logged in and isn't in the project yet, and adds one as an editor", async () => {
    const onChanged = show();
    const user = userEvent.setup();
    await screen.findAllByTestId("member-row");

    await user.click(screen.getByLabelText("Person"));
    expect(optionTexts()).toEqual(["Bea (bea)", "cy"]);
    await user.click(screen.getByRole("option", { name: "Bea (bea)" }));
    expect(screen.getByLabelText("Person")).toHaveValue("Bea (bea)");
    await user.click(screen.getByRole("button", { name: "Add to project" }));

    await waitFor(() => expect(api.addMember).toHaveBeenCalledWith("p1", "bea", "editor"));
    await waitFor(() => expect(onChanged).toHaveBeenCalled());
    expect(api.listMembers).toHaveBeenCalledTimes(2); // shown again with them in it
    expect(screen.getByLabelText("Person")).toHaveValue(""); // ready for the next one
  });

  it("finds someone by part of their name or username, whatever the case", async () => {
    show();
    const user = userEvent.setup();
    await screen.findAllByTestId("member-row");
    await user.type(screen.getByLabelText("Person"), "BE");
    // Her first; "BE" could still be a new username.
    expect(optionTexts()).toEqual(["Bea (bea)", "Add “BE”, who hasn't logged in yet"]);
  });

  it("adds a username typed in for someone who hasn't logged in yet, with the role picked", async () => {
    show();
    const user = userEvent.setup();
    await screen.findAllByTestId("member-row");

    await user.type(screen.getByLabelText("Person"), " dana ");
    await user.click(screen.getByRole("option", { name: "Add “dana”, who hasn't logged in yet" }));
    expect(screen.getByText("They'll have access once they log in as “dana”.")).toBeInTheDocument();
    await user.click(roleBox("Role"));
    await user.click(screen.getByRole("option", { name: "Viewer" }));
    await user.click(screen.getByRole("button", { name: "Add to project" }));

    await waitFor(() => expect(api.addMember).toHaveBeenCalledWith("p1", "dana", "viewer"));
  });

  it("doesn't offer a name with a space in it as a username, or someone's username as a new person", async () => {
    show();
    const user = userEvent.setup();
    await screen.findAllByTestId("member-row");

    await user.type(screen.getByLabelText("Person"), "Dana Smith");
    expect(screen.queryAllByRole("option")).toHaveLength(0);
    expect(screen.getByText(/a username has no spaces/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Add to project" })).toBeDisabled();

    await user.clear(screen.getByLabelText("Person"));
    await user.type(screen.getByLabelText("Person"), "Bea");
    expect(optionTexts()).toEqual(["Bea (bea)"]); // her, not "Add “Bea”"

    await user.clear(screen.getByLabelText("Person"));
    await user.type(screen.getByLabelText("Person"), "Mom");
    expect(screen.queryAllByRole("option")).toHaveLength(0);
    expect(screen.getByText("Mom (mom) is in this project already.")).toBeInTheDocument();
  });

  it("changes a member's role straight away", async () => {
    const onChanged = show();
    const user = userEvent.setup();
    await screen.findAllByTestId("member-row");
    await user.click(roleBox("Role for mom"));
    await user.click(screen.getByRole("option", { name: "Editor" }));

    await waitFor(() => expect(api.addMember).toHaveBeenCalledWith("p1", "mom", "editor"));
    expect(roleBox("Role for mom")).toHaveValue("Editor");
    await waitFor(() => expect(onChanged).toHaveBeenCalled());
  });

  it("shows the role as it was again if changing it fails", async () => {
    vi.mocked(api.addMember).mockRejectedValue(new Error("Server error"));
    show();
    const user = userEvent.setup();
    await screen.findAllByTestId("member-row");
    await user.click(roleBox("Role for mom"));
    await user.click(screen.getByRole("option", { name: "Owner" }));

    await waitFor(() => expect(api.listMembers).toHaveBeenCalledTimes(2));
    await waitFor(() => expect(roleBox("Role for mom")).toHaveValue("Viewer"));
  });

  it("removes a member only once that's confirmed", async () => {
    const onChanged = show();
    const user = userEvent.setup();
    const rows = await screen.findAllByTestId("member-row");

    await user.click(within(rows[1]).getByRole("button", { name: "Remove" }));
    expect(await screen.findByText(/Remove Mom \(mom\) from this project\?/)).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Cancel" }));
    expect(api.removeMember).not.toHaveBeenCalled();

    await user.click(within(rows[1]).getByRole("button", { name: "Remove" }));
    await screen.findByText(/Remove Mom \(mom\) from this project\?/);
    const confirm = screen.getAllByRole("button", { name: "Remove" }).find((button) => !rows[1].contains(button))!;
    await user.click(confirm);
    await waitFor(() => expect(api.removeMember).toHaveBeenCalledWith("p1", "u-mom"));
    await waitFor(() => expect(onChanged).toHaveBeenCalled());
  });
});
