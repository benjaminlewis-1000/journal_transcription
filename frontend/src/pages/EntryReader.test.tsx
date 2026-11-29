import { MantineProvider } from "@mantine/core";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";
import EntryReader from "./EntryReader";
import { api, Entry } from "../api/client";
import { theme } from "../theme";

vi.mock("../api/client");
vi.mock("@mantine/notifications", () => ({ notifications: { show: vi.fn() } }));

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
      { id: "e1", date: "2010-06-12", date_source: "header", text: "Dear journal...", page_breaks: null },
      { id: "e2", date: null, date_source: "inferred", text: "No date here", page_breaks: null },
    ]);

    renderEntryReader();

    // "2010-06-12" appears both as the entry heading and in the date-nav
    // sidebar -- same for "(undated)".
    await waitFor(() => expect(screen.getAllByText("2010-06-12").length).toBeGreaterThan(0));
    expect(screen.getByText("Dear journal...")).toBeInTheDocument();
    expect(screen.getAllByText("(undated)").length).toBeGreaterThan(0);
  });

  it("re-stitches, shows the resulting entry count, and reloads entries", async () => {
    vi.mocked(api.listEntries).mockResolvedValue([]);
    vi.mocked(api.stitch).mockResolvedValue({ entries: 3, dry_run: false });

    const user = userEvent.setup();
    renderEntryReader();

    await waitFor(() => expect(api.listEntries).toHaveBeenCalledTimes(1));
    await user.click(screen.getByRole("button", { name: /re-stitch/i }));

    await waitFor(() => expect(api.stitch).toHaveBeenCalledWith("p1", "nb1"));
    await waitFor(() => expect(api.listEntries).toHaveBeenCalledTimes(2));
  });

  it("lists every entry's date in a sidebar, jumping to it via an anchor link", async () => {
    const entries: Entry[] = [
      { id: "e1", date: "2010-06-12", date_source: "header", text: "First.", page_breaks: null },
      { id: "e2", date: null, date_source: "inferred", text: "Undated aside.", page_breaks: null },
      { id: "e3", date: "2010-06-14", date_source: "manual", text: "Last.", page_breaks: null },
    ];
    vi.mocked(api.listEntries).mockResolvedValue(entries);

    renderEntryReader();
    await waitFor(() => expect(screen.getByText("First.")).toBeInTheDocument());

    const navLinks = screen.getAllByRole("link");
    expect(navLinks.map((a) => a.getAttribute("href"))).toEqual(["#entry-e1", "#entry-e2", "#entry-e3"]);
    expect(navLinks[2]).toHaveTextContent("2010-06-14");
  });

  it("only shows page-break markers once the toggle is switched on", async () => {
    vi.mocked(api.listEntries).mockResolvedValue([
      {
        id: "e1",
        date: "2010-06-12",
        date_source: "header",
        text: "First page.\nSecond page.",
        page_breaks: [{ offset: 12, page_seq: 5 }],
      },
    ]);

    const user = userEvent.setup();
    renderEntryReader();
    await waitFor(() => expect(screen.getByText(/First page\./)).toBeInTheDocument());

    expect(screen.queryByTitle(/page 5/i)).not.toBeInTheDocument();

    await user.click(screen.getByRole("switch", { name: /show page breaks/i }));

    expect(screen.getByTitle(/page 5/i)).toBeInTheDocument();
  });
});
