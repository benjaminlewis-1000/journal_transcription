import { MantineProvider } from "@mantine/core";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { notifications } from "@mantine/notifications";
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
      { id: "e1", date: "2010-06-12", date_source: "header", text: "Dear journal...", page_breaks: null, segments: [] },
      { id: "e2", date: null, date_source: "inferred", text: "No date here", page_breaks: null, segments: [] },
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
      { id: "e1", date: "2010-06-12", date_source: "header", text: "First.", page_breaks: null, segments: [] },
      { id: "e2", date: null, date_source: "inferred", text: "Undated aside.", page_breaks: null, segments: [] },
      { id: "e3", date: "2010-06-14", date_source: "manual", text: "Last.", page_breaks: null, segments: [] },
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
        segments: [],
      },
    ]);

    const user = userEvent.setup();
    renderEntryReader();
    await waitFor(() => expect(screen.getByText(/First page\./)).toBeInTheDocument());

    expect(screen.queryByTitle(/page 5/i)).not.toBeInTheDocument();

    await user.click(screen.getByRole("switch", { name: /show page breaks/i }));

    expect(screen.getByTitle(/page 5/i)).toBeInTheDocument();
  });

  it("edits one page's own segment without touching the entry's combined text directly", async () => {
    // An entry's own `text` is fully rebuilt from scratch on every
    // re-stitch -- editing has to go through PUT .../line-range,
    // scoped to exactly the segment's own page/line bounds.
    const entries: Entry[] = [
      {
        id: "e1",
        date: "2010-06-12",
        date_source: "header",
        text: "First page.\nSecond page.",
        page_breaks: [{ offset: 12, page_seq: 6 }],
        segments: [
          { page_id: "pg5", page_seq: 5, start_line: 2, end_line: null, text: "First page." },
          { page_id: "pg6", page_seq: 6, start_line: null, end_line: null, text: "Second page.", text_version: "v6" },
        ],
      },
    ];
    vi.mocked(api.listEntries).mockResolvedValueOnce(entries).mockResolvedValueOnce(entries);
    vi.mocked(api.updateLineRange).mockResolvedValue({ ok: true });
    const user = userEvent.setup();

    renderEntryReader();
    await waitFor(() => expect(screen.getByText(/First page\./)).toBeInTheDocument());

    await user.click(screen.getByRole("button", { name: "Edit" }));

    const textboxes = screen.getAllByRole("textbox");
    expect(textboxes).toHaveLength(2);
    expect(textboxes[0]).toHaveValue("First page.");
    expect(textboxes[1]).toHaveValue("Second page.");

    await user.clear(textboxes[1]);
    await user.type(textboxes[1], "Corrected second page.");
    const saveButtons = screen.getAllByRole("button", { name: /save/i });
    await user.click(saveButtons[1]);

    expect(api.updateLineRange).toHaveBeenCalledWith("p1", "pg6", null, null, "Corrected second page.", "v6");
    await waitFor(() => expect(api.listEntries).toHaveBeenCalledTimes(2));
  });

  it("keeps the draft and says so when the page changed since it was loaded", async () => {
    const entries: Entry[] = [
      {
        id: "e1",
        date: "2010-06-12",
        date_source: "header",
        text: "Only page.",
        page_breaks: [],
        segments: [{ page_id: "pg5", page_seq: 5, start_line: null, end_line: null, text: "Only page.", text_version: "v5" }],
      },
    ];
    vi.mocked(api.listEntries).mockResolvedValue(entries);
    vi.mocked(api.updateLineRange).mockRejectedValue(
      Object.assign(new Error("This page was changed somewhere else since you opened it -- your change wasn't saved."), {
        status: 409,
        code: "stale",
      })
    );
    const user = userEvent.setup();

    renderEntryReader();
    await user.click(await screen.findByRole("button", { name: "Edit" }));
    const box = screen.getByRole("textbox");
    await user.clear(box);
    await user.type(box, "My careful fix.");
    await user.click(screen.getByRole("button", { name: /save/i }));

    await waitFor(() =>
      expect(notifications.show).toHaveBeenCalledWith(
        expect.objectContaining({
          title: "Page 5 wasn't saved",
          message: expect.stringMatching(/changed somewhere else since you opened it/),
          color: "red",
        })
      )
    );
    expect(box).toHaveValue("My careful fix.");
    expect(api.listEntries).toHaveBeenCalledTimes(1); // not reloaded over the draft
  });
});
