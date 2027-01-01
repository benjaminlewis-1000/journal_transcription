import { MantineProvider } from "@mantine/core";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { notifications } from "@mantine/notifications";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";
import EntryReader from "./EntryReader";
import { api, ApiError, Entry, Project } from "../api/client";
import { theme } from "../theme";

vi.mock("../api/client", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../api/client")>();
  return { ...actual, api: Object.fromEntries(Object.keys(actual.api).map((k) => [k, vi.fn()])) };
});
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

function asRole(my_role: Project["my_role"]) {
  vi.mocked(api.getProject).mockResolvedValue({
    id: "p1", name: "P", source_type: "drive", source_path_or_folder_id: "f", grouping_rule: "subfolder", languages: [], archived: false, my_role,
  });
}

describe("EntryReader", () => {
  beforeEach(() => asRole("owner"));

  it("renders each entry's date and text", async () => {
    vi.mocked(api.listEntries).mockResolvedValue([
      { id: "e1", date: "2010-06-12", date_source: "header", text: "Dear journal...", page_breaks: null, pictures: [], segments: [] },
      { id: "e2", date: null, date_source: "inferred", text: "No date here", page_breaks: null, pictures: [], segments: [] },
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

  it("shows a viewer the entries but nothing to change them with", async () => {
    // Audit #33: a viewer's Edit, or anyone's Re-stitch but an owner's,
    // was refused and sent them out of the app.
    asRole("viewer");
    vi.mocked(api.listEntries).mockResolvedValue([
      { id: "e1", date: "2010-06-12", date_source: "header", text: "Dear journal...", page_breaks: null, pictures: [], segments: [] },
    ]);

    renderEntryReader();

    await waitFor(() => expect(screen.getByText("Dear journal...")).toBeInTheDocument());
    await waitFor(() => expect(api.getProject).toHaveBeenCalledWith("p1"));
    expect(screen.queryByRole("button", { name: /re-stitch/i })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /^edit$/i })).not.toBeInTheDocument();
  });

  it("gives an editor Edit and Re-stitch", async () => {
    asRole("editor");
    vi.mocked(api.listEntries).mockResolvedValue([
      { id: "e1", date: "2010-06-12", date_source: "header", text: "Dear journal...", page_breaks: null, pictures: [], segments: [] },
    ]);

    renderEntryReader();

    expect(await screen.findByRole("button", { name: /re-stitch/i })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /^edit$/i })).toBeInTheDocument();
  });

  it("shows why a re-stitch was refused, and stays on the page", async () => {
    vi.mocked(api.listEntries).mockResolvedValue([]);
    vi.mocked(api.stitch).mockRejectedValue(new ApiError("Requires editor role on this project", 403));

    const user = userEvent.setup();
    renderEntryReader();

    await user.click(await screen.findByRole("button", { name: /re-stitch/i }));

    await waitFor(() =>
      expect(notifications.show).toHaveBeenCalledWith(expect.objectContaining({ message: "Requires editor role on this project", color: "red" }))
    );
    expect(screen.getByRole("button", { name: /re-stitch/i })).toBeInTheDocument();
  });

  it("lists every entry's date in a sidebar, jumping to it via an anchor link", async () => {
    const entries: Entry[] = [
      { id: "e1", date: "2010-06-12", date_source: "header", text: "First.", page_breaks: null, pictures: [], segments: [] },
      { id: "e2", date: null, date_source: "inferred", text: "Undated aside.", page_breaks: null, pictures: [], segments: [] },
      { id: "e3", date: "2010-06-14", date_source: "manual", text: "Last.", page_breaks: null, pictures: [], segments: [] },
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
        page_breaks: [{ offset: 12, page_seq: 5 }], pictures: [],
        segments: [],
      },
    ]);

    const user = userEvent.setup();
    renderEntryReader();
    await waitFor(() => expect(screen.getByText(/First page\./)).toBeInTheDocument());

    expect(screen.queryByTitle(/new page here/i)).not.toBeInTheDocument();

    await user.click(screen.getByRole("switch", { name: /show page breaks/i }));

    expect(screen.getByTitle("New page here (page 6)")).toBeInTheDocument(); // page_seq 5, counted from 1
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
        page_breaks: [{ offset: 12, page_seq: 6 }], pictures: [],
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
    expect(screen.getByText("Page 6")).toBeInTheDocument(); // page_seq 5 and 6, counted from 1
    expect(screen.getByText("Page 7")).toBeInTheDocument();

    await user.clear(textboxes[1]);
    await user.type(textboxes[1], "Corrected second page.");
    const saveButtons = screen.getAllByRole("button", { name: /save/i });
    await user.click(saveButtons[1]);

    expect(api.updateLineRange).toHaveBeenCalledWith("p1", "pg6", null, null, "Corrected second page.", "v6");
    await waitFor(() => expect(api.listEntries).toHaveBeenCalledTimes(2));
    expect(notifications.show).toHaveBeenCalledWith(expect.objectContaining({ message: "Page 7 updated" }));
  });

  it("shows a boxed picture where it goes in the entry, alongside the text", async () => {
    vi.mocked(api.listEntries).mockResolvedValue([
      {
        id: "e1",
        date: "2012-03-04",
        date_source: "manual",
        text: 'in "secret" code: Q/x |3.141.. Music, art.',
        page_breaks: [],
        pictures: [{ offset: 'in "secret" code: Q/x |3.141..'.length, picture_id: "pic1", page_id: "pg9", page_seq: 9 }],
        segments: [],
      },
    ]);

    renderEntryReader();

    const img = await screen.findByAltText("A picture from page 10");
    expect(img).toHaveAttribute("src", "/api/projects/p1/pages/pg9/pictures/pic1/image");
    const body = img.parentElement!;
    expect(body.textContent).toBe('in "secret" code: Q/x |3.141..Music, art.'); // text all there, picture in between
    expect(body.childNodes[0].textContent).toBe('in "secret" code: Q/x |3.141..');
  });

  it("opens the picture window for a page from Edit, and re-stitches when it closes", async () => {
    const entries: Entry[] = [
      {
        id: "e1",
        date: "2010-06-12",
        date_source: "header",
        text: "One page.",
        page_breaks: [],
        pictures: [],
        segments: [{ page_id: "pg5", page_seq: 5, start_line: null, end_line: null, text: "One page.", text_version: "v5" }],
      },
    ];
    vi.mocked(api.listEntries).mockResolvedValue(entries);
    vi.mocked(api.listPictures).mockResolvedValue([]);
    vi.mocked(api.stitch).mockResolvedValue({ entries: 1, dry_run: false });
    const user = userEvent.setup();

    renderEntryReader();
    await user.click(await screen.findByRole("button", { name: "Edit" }));
    await user.click(screen.getByRole("button", { name: "Pictures" }));

    expect(await screen.findByText("Pictures on this page")).toBeInTheDocument();
    await waitFor(() => expect(api.listPictures).toHaveBeenCalledWith("p1", "pg5"));
    await user.keyboard("{Escape}");
    await waitFor(() => expect(api.stitch).toHaveBeenCalledWith("p1", "nb1"));
  });

  it("keeps the draft and says so when the page changed since it was loaded", async () => {
    const entries: Entry[] = [
      {
        id: "e1",
        date: "2010-06-12",
        date_source: "header",
        text: "Only page.",
        page_breaks: [], pictures: [],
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
          title: "Page 6 wasn't saved",
          message: expect.stringMatching(/changed somewhere else since you opened it/),
          color: "red",
        })
      )
    );
    expect(box).toHaveValue("My careful fix.");
    expect(api.listEntries).toHaveBeenCalledTimes(1); // not reloaded over the draft
  });
});
