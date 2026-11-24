import { MantineProvider } from "@mantine/core";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import DeleteProjectModal from "./DeleteProjectModal";
import { theme } from "../theme";

function renderModal(projectName = "Brazil Mission") {
  const onCancel = vi.fn();
  const onConfirm = vi.fn();
  render(
    <MantineProvider theme={theme}>
      <DeleteProjectModal opened={true} projectName={projectName} onCancel={onCancel} onConfirm={onConfirm} />
    </MantineProvider>
  );
  return { onCancel, onConfirm };
}

describe("DeleteProjectModal", () => {
  it("disables the delete button until the exact project name is typed", async () => {
    const user = userEvent.setup();
    renderModal("Brazil Mission");

    const deleteButton = screen.getByRole("button", { name: "Delete permanently" });
    expect(deleteButton).toBeDisabled();

    const input = screen.getByLabelText(/type/i);
    await user.type(input, "Brazil Missio"); // close but not exact
    expect(deleteButton).toBeDisabled();

    await user.type(input, "n");
    expect(deleteButton).toBeEnabled();
  });

  it("calls onConfirm only once the name matches exactly", async () => {
    const user = userEvent.setup();
    const { onConfirm } = renderModal("Brazil Mission");

    await user.type(screen.getByLabelText(/type/i), "Brazil Mission");
    await user.click(screen.getByRole("button", { name: "Delete permanently" }));

    expect(onConfirm).toHaveBeenCalled();
  });

  it("calls onCancel without confirming when Cancel is clicked", async () => {
    const user = userEvent.setup();
    const { onCancel, onConfirm } = renderModal("Brazil Mission");

    await user.click(screen.getByRole("button", { name: "Cancel" }));

    expect(onCancel).toHaveBeenCalled();
    expect(onConfirm).not.toHaveBeenCalled();
  });
});
