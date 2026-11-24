import { MantineProvider } from "@mantine/core";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";
import DriveFolderPicker from "./DriveFolderPicker";
import { api } from "../api/client";
import { theme } from "../theme";

vi.mock("../api/client");

function renderPicker(onSelect = vi.fn()) {
  const onClose = vi.fn();
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter>
        <DriveFolderPicker opened={true} onClose={onClose} onSelect={onSelect} />
      </MemoryRouter>
    </MantineProvider>
  );
  return { onSelect, onClose };
}

describe("DriveFolderPicker", () => {
  it("shows a not-configured prompt when Drive has no credentials yet", async () => {
    vi.mocked(api.listDriveFolders).mockResolvedValue({ configured: false });

    renderPicker();

    expect(await screen.findByText(/isn't configured yet/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Open Settings" })).toBeInTheDocument();
  });

  it("lists shared folders at the root and descends into one", async () => {
    vi.mocked(api.listDriveFolders).mockImplementation(async (parentId) => {
      if (!parentId) return { configured: true, folders: [{ id: "f1", name: "Family Journals" }] };
      return { configured: true, folders: [{ id: "f2", name: "Brazil Mission" }] };
    });

    const user = userEvent.setup();
    renderPicker();

    expect(await screen.findByText("Family Journals")).toBeInTheDocument();
    await user.click(screen.getByText("Family Journals"));

    expect(await screen.findByText("Brazil Mission")).toBeInTheDocument();
    expect(screen.getByText("Family Journals")).toBeInTheDocument(); // now a breadcrumb
  });

  it("disables selecting the root (not a real folder) but allows selecting a subfolder", async () => {
    vi.mocked(api.listDriveFolders).mockImplementation(async (parentId) => {
      if (!parentId) return { configured: true, folders: [{ id: "f1", name: "Family Journals" }] };
      return { configured: true, folders: [] };
    });

    const user = userEvent.setup();
    const { onSelect } = renderPicker();

    await screen.findByText("Family Journals");
    expect(screen.getByRole("button", { name: /select "shared with me"/i })).toBeDisabled();

    await user.click(screen.getByText("Family Journals"));
    await waitFor(() => expect(screen.getByRole("button", { name: /select "family journals"/i })).toBeEnabled());
    await user.click(screen.getByRole("button", { name: /select "family journals"/i }));

    expect(onSelect).toHaveBeenCalledWith({ id: "f1", name: "Family Journals" });
  });
});
