import { MantineProvider } from "@mantine/core";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";
import EntryReader from "./EntryReader";
import { api } from "../api/client";
import { theme } from "../theme";

vi.mock("../api/client");

function renderEntryReader() {
  return render(
    <MantineProvider theme={theme}>
      <MemoryRouter initialEntries={["/projects/p1/notebooks/nb1/entries"]}>
        <Routes>
          <Route path="/projects/:projectId/notebooks/:notebookId/entries" element={<EntryReader />} />
        </Routes>
      </MemoryRouter>
    </MantineProvider>
  );
}

describe("EntryReader", () => {
  it("renders each entry's date and text", async () => {
    vi.mocked(api.listEntries).mockResolvedValue([
      { id: "e1", date: "2010-06-12", date_source: "header", text: "Dear journal..." },
      { id: "e2", date: null, date_source: "inferred", text: "No date here" },
    ]);

    renderEntryReader();

    await waitFor(() => expect(screen.getByText("2010-06-12")).toBeInTheDocument());
    expect(screen.getByText("Dear journal...")).toBeInTheDocument();
    expect(screen.getByText("(undated)")).toBeInTheDocument();
  });

  it("re-stitches and reloads entries", async () => {
    vi.mocked(api.listEntries).mockResolvedValue([]);
    vi.mocked(api.stitch).mockResolvedValue(undefined);

    const user = userEvent.setup();
    renderEntryReader();

    await waitFor(() => expect(api.listEntries).toHaveBeenCalledTimes(1));
    await user.click(screen.getByRole("button", { name: /re-stitch/i }));

    await waitFor(() => expect(api.stitch).toHaveBeenCalledWith("p1", "nb1"));
    await waitFor(() => expect(api.listEntries).toHaveBeenCalledTimes(2));
  });
});
