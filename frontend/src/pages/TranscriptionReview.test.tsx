import { MantineProvider } from "@mantine/core";
import { notifications } from "@mantine/notifications";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { Profiler, StrictMode } from "react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi, type MockInstance } from "vitest";
import TranscriptionReview, { IDLE_RELEASE_MS } from "./TranscriptionReview";
import { SAVE_BAR_INSET } from "../components/review/DesktopReview";
import { QUEUE_REFRESH_MS } from "../hooks/review/useReviewQueue";
import { neighborPlacement } from "../utils/lineSpacing";
import { api, DateCandidate, PageTextSaved, ReviewFlag, ReviewPage } from "../api/client";
import { answerReviewNextFromQueue } from "../test/reviewNextFromQueue";
import { theme } from "../theme";

vi.mock("../api/client");
vi.mock("../hooks/useActivityHeartbeat", () => ({ useActivityHeartbeat: () => undefined }));
// Which page comes next is the server's answer (api.reviewNext): here, the
// next free page of the mocked queue.
beforeEach(() => {
  vi.mocked(api.reviewNext).mockReset();
  answerReviewNextFromQueue();
});
// Counts each time the queue's list is drawn (it asks for its rows once a time).
const queueListDrawn = vi.hoisted(() => vi.fn());
vi.mock("@tanstack/react-virtual", async (importOriginal) => {
  const real = await importOriginal<typeof import("@tanstack/react-virtual")>();
  return {
    ...real,
    useVirtualizer: ((options: Parameters<typeof real.useVirtualizer>[0]) => {
      queueListDrawn();
      return real.useVirtualizer(options);
    }) as typeof real.useVirtualizer,
  };
});

// Counts each time a line's row is drawn on the computer screen: every row
// draws its date chip, which calls dateChipLook once each time.
const lineRowDrawn = vi.hoisted(() => vi.fn());
vi.mock("../components/review/DateChoices", async (importOriginal) => {
  const real = await importOriginal<typeof import("../components/review/DateChoices")>();
  return {
    ...real,
    dateChipLook: ((...args: Parameters<typeof real.dateChipLook>) => {
      lineRowDrawn();
      return real.dateChipLook(...args);
    }) as typeof real.dateChipLook,
  };
});

const PAGE: ReviewPage = {
  page_id: "pg1",
  status: "transcribed",
  text_version: "v1",
  model: "claude-sonnet-5-5",
  engine: "cli",
  lines: [
    { n: 1, text: "Hello wrld", new_paragraph: true, y: null },
    { n: 2, text: "second line", new_paragraph: false, y: null },
  ],
  flags: [{ id: "f1", line: 1, text: "wrld", alts: ["world"], reason: "unclear", status: "open", kind: "uncertain", lang: null, bbox: null, bbox_approx: false }],
};

function renderReview() {
  return render(
    <MantineProvider theme={theme}>
      <MemoryRouter initialEntries={["/projects/p1/review"]}>
        <Routes>
          <Route path="/" element={<div>Projects home</div>} />
          <Route path="/projects/:projectId/review" element={<TranscriptionReview />} />
        </Routes>
      </MemoryRouter>
    </MantineProvider>
  );
}

async function openQueuePage(idPattern: RegExp) {
  fireEvent.click(await screen.findByText(idPattern));
}

/** The window going out of view (another tab, the computer locked) or
 * coming back. `showAgain` undoes it for the next test. */
function setVisibility(state: "visible" | "hidden") {
  Object.defineProperty(document, "visibilityState", { configurable: true, get: () => state });
  fireEvent(document, new Event("visibilitychange"));
}
const showAgain = () => Reflect.deleteProperty(document, "visibilityState");

describe("TranscriptionReview", () => {
  // Every test gets a free, unleased page by default -- acquirePageLease
  // resolving means "yours now," matching the common case where no other
  // reviewer is involved at all. Tests about leasing itself override
  // these individually.
  beforeEach(() => {
    vi.mocked(api.me).mockResolvedValue({ id: "me", auth_subject: "me", display_name: "Me", is_admin: false, timezone: "UTC" });
    vi.mocked(api.acquirePageLease).mockResolvedValue({ ok: true });
    vi.mocked(api.releasePageLease).mockResolvedValue({ ok: true });
    vi.mocked(api.releasePageLeaseBeacon).mockReturnValue(undefined);
    vi.mocked(api.updatePageText).mockResolvedValue({ ok: true });
    vi.mocked(api.pageNeighbors).mockReset();
    vi.mocked(api.pageNeighbors).mockResolvedValue({ previous: null, next: null });
    vi.mocked(api.listPictures).mockReset();
    vi.mocked(api.listPictures).mockResolvedValue([]);
  });

  it("opens a queued page and shows its lines with the flagged word highlighted", async () => {
    vi.mocked(api.reviewQueue).mockResolvedValue([{ page_id: "pg1", open_flags: 1, model: "claude-sonnet-5-5" }]);
    vi.mocked(api.getPage).mockResolvedValue(PAGE);

    const user = userEvent.setup();
    renderReview();

    await openQueuePage(/pg1/);

    expect(await screen.findByText("wrld")).toBeInTheDocument();
    expect(screen.getByText("second line")).toBeInTheDocument();
    expect(api.acquirePageLease).toHaveBeenCalledWith("p1", "pg1", false);
  });

  it("greys out a page another reviewer has leased, labels who holds it, and skips it on auto-open", async () => {
    vi.mocked(api.reviewQueue).mockResolvedValue([
      { page_id: "pg1", open_flags: 1, model: "claude-sonnet-5-5", leased_by: "other-user", leased_by_name: "Alex" },
      { page_id: "pg2", open_flags: 0, model: "claude-sonnet-5-5", leased_by: null, leased_by_name: null },
    ]);
    vi.mocked(api.getPage).mockResolvedValue({ ...PAGE, page_id: "pg2" });

    renderReview();

    // Auto-open landed on the free page, not the reserved one.
    await screen.findByText("wrld");
    expect(api.acquirePageLease).toHaveBeenCalledWith("p1", "pg2", false);
    expect(api.acquirePageLease).not.toHaveBeenCalledWith("p1", "pg1", false);

    expect(await screen.findByText(/Reserved by Alex/)).toBeInTheDocument();
  });

  it("rejects opening a page someone else already holds and falls through to the next one", async () => {
    vi.mocked(api.reviewQueue).mockResolvedValue([
      { page_id: "pg1", open_flags: 1, model: "claude-sonnet-5-5", leased_by: null, leased_by_name: null },
      { page_id: "pg2", open_flags: 0, model: "claude-sonnet-5-5", leased_by: null, leased_by_name: null },
    ]);
    vi.mocked(api.getPage).mockImplementation((_projectId, pageId) =>
      Promise.resolve({ ...PAGE, page_id: pageId })
    );
    // pg1 looked free in the last queue poll, but someone else actually
    // grabbed it a moment before this click landed -- the race the
    // queue's own 30s staleness can't close, only the acquire call can.
    vi.mocked(api.acquirePageLease).mockImplementation((_projectId, pageId) =>
      pageId === "pg1" ? Promise.reject(conflictWithCode("This page is already being reviewed by Alex.", "lease_held")) : Promise.resolve({ ok: true })
    );

    renderReview();

    // Auto-open tries pg1 first (both look free), gets rejected, and
    // falls through to pg2 instead of leaving the screen empty.
    await screen.findByText("wrld");
    expect(api.acquirePageLease).toHaveBeenCalledWith("p1", "pg2", false);
  });

  it("auto-opens the first queued page only once under StrictMode's double-invoked mount effect", async () => {
    // Confirmed live (2026-12-15): the dev domain runs under StrictMode,
    // which deliberately runs a mount effect twice -- this fired the
    // "open the first page automatically" effect twice, each with its
    // own openPage()/apply() call. Since apply() unconditionally reset
    // imgNaturalSize/imgRenderedSize to null, the second (duplicate)
    // apply wiped out the measurements the first one's image had already
    // loaded and sized correctly, and because the image's src never
    // actually changed between the two applies, onLoad never refired to
    // recompute them -- the page was stuck looking unspaced until a real
    // navigation away and back forced a fresh image load.
    vi.mocked(api.reviewQueue).mockResolvedValue([{ page_id: "pg1", open_flags: 1, model: "claude-sonnet-5-5" }]);
    vi.mocked(api.getPage).mockResolvedValue(PAGE);

    render(
      <StrictMode>
        <MantineProvider theme={theme}>
          <MemoryRouter initialEntries={["/projects/p1/review"]}>
            <Routes>
              <Route path="/projects/:projectId/review" element={<TranscriptionReview />} />
            </Routes>
          </MemoryRouter>
        </MantineProvider>
      </StrictMode>
    );

    expect(await screen.findByText("wrld")).toBeInTheDocument();
    expect(api.getPage).toHaveBeenCalledTimes(1);
  });

  // 626fcd61: "Because" and "Because he acted totally" on one line, their
  // boxes apart (the phrase's an estimate two lines down).
  const nestedFlags = (second: { text: string; reason: string }): ReviewPage => ({
    ...PAGE,
    lines: [{ n: 1, text: "were all laughing. Because he acted totally oblivious", new_paragraph: false, y: null }],
    flags: [
      { id: "fa", line: 1, text: "Because", alts: ["because"], reason: "odd capital", status: "open", kind: "uncertain", lang: null, bbox: { x0: 600, y0: 100, x1: 900, y1: 200 }, bbox_approx: false },
      { id: "fb", line: 1, text: second.text, alts: [], reason: second.reason, status: "open", kind: "awkward", lang: null, bbox: { x0: 100, y0: 400, x1: 800, y1: 500 }, bbox_approx: true },
    ],
  });

  it("shows a flag lying inside another flag's words as one highlight with both reasons, not as not found", async () => {
    vi.mocked(api.reviewQueue).mockResolvedValue([{ page_id: "pg1", open_flags: 2, model: "claude-sonnet-5-5" }]);
    vi.mocked(api.getPage).mockResolvedValue(nestedFlags({ text: "Because he acted totally", reason: "fragment" }));
    vi.mocked(api.resolveFlag).mockReset();
    vi.mocked(api.resolveFlag).mockResolvedValue(undefined);
    vi.mocked(api.updatePageText).mockClear();

    const user = userEvent.setup();
    renderReview();
    await openQueuePage(/pg1/);
    const highlight = await screen.findByText("Because he acted totally");
    expect(screen.queryByText(/⚠/)).not.toBeInTheDocument();

    await user.click(highlight);
    expect(await screen.findByText("Uncertain: odd capital")).toBeInTheDocument();
    expect(screen.getByText("Reads awkwardly: fragment")).toBeInTheDocument();
    const box = screen.getByDisplayValue("Because he acted totally");
    await user.clear(box);
    await user.type(box, "because he acted totally");
    await user.click(screen.getByRole("button", { name: "Use this" }));

    // One choice settles both, and the words go in once.
    await waitFor(() => expect(api.resolveFlag).toHaveBeenCalledTimes(2));
    expect(vi.mocked(api.resolveFlag).mock.calls.map((c) => c[2]).sort()).toEqual(["fa", "fb"]);
    await waitFor(() => expect(api.updatePageText).toHaveBeenCalled());
    const saved = vi.mocked(api.updatePageText).mock.calls[vi.mocked(api.updatePageText).mock.calls.length - 1][2];
    expect(saved[0].text).toBe("were all laughing. because he acted totally oblivious");
  });

  it("lights up every box of a joined flag group on the page picture while its choices are open", async () => {
    vi.mocked(api.reviewQueue).mockResolvedValue([{ page_id: "pg1", open_flags: 2, model: "claude-sonnet-5-5" }]);
    vi.mocked(api.getPage).mockResolvedValue(nestedFlags({ text: "Because he acted totally", reason: "fragment" }));

    const user = userEvent.setup();
    renderReview();
    await openQueuePage(/pg1/);
    const img = screen.getByAltText("scan");
    Object.defineProperty(img, "naturalWidth", { value: 1000 });
    Object.defineProperty(img, "naturalHeight", { value: 1400 });
    fireEvent.load(img);
    const border = (id: string) => screen.getByTestId(`page-box-${id}`).style.border;
    expect(border("fa")).toContain("yellow-6");
    expect(border("fb")).toContain("yellow-6");

    await user.click(await screen.findByText("Because he acted totally"));
    await screen.findByText("Uncertain: odd capital");
    expect(border("fa")).toContain("blue-6");
    expect(border("fb")).toContain("blue-6");
    // An estimated box stays dashed and faint.
    expect(border("fb")).toContain("dashed");
    expect(screen.getByTestId("page-box-fb").style.opacity).toBe("0.6");
  });

  it("still lists a flag whose words only partly overlap another's after the line", async () => {
    vi.mocked(api.reviewQueue).mockResolvedValue([{ page_id: "pg1", open_flags: 2, model: "claude-sonnet-5-5" }]);
    const page = nestedFlags({ text: "acted totally oblivious", reason: "fragment" });
    page.flags[0] = { ...page.flags[0], text: "Because he acted" };
    vi.mocked(api.getPage).mockResolvedValue(page);

    renderReview();
    await openQueuePage(/pg1/);
    expect(await screen.findByText("Because he acted")).toBeInTheDocument();
    expect(screen.getByText(/⚠.*acted totally oblivious/)).toBeInTheDocument();
  });

  it("doesn't draw the queue again when a flag's choices open or a line is edited", async () => {
    // Drawing the whole queue on every click made a flag take 1.3 s to
    // open with 1,492 pages in it.
    vi.mocked(api.reviewQueue).mockResolvedValue([
      { page_id: "pg1", open_flags: 1, model: "claude-sonnet-5-5" },
      { page_id: "pg2", open_flags: 0, model: "claude-sonnet-5-5" },
    ]);
    vi.mocked(api.getPage).mockResolvedValue(PAGE);
    const user = userEvent.setup();
    renderReview();
    await openQueuePage(/pg1/);
    await screen.findByText("wrld");
    await waitFor(() => expect(screen.getByText("pg1").closest("a, button")).toHaveAttribute("data-active"));
    const before = queueListDrawn.mock.calls.length;
    await user.click(screen.getByText("wrld"));
    expect(await screen.findByRole("button", { name: "Accept as-is" })).toBeInTheDocument();
    await user.click(screen.getByText("second line"));
    expect(await screen.findByDisplayValue("second line")).toBeInTheDocument();
    expect(queueListDrawn.mock.calls.length).toBe(before);
  });

  // The 2026-12-15 speed fix: a click used to redraw every line on the page,
  // and each line's Mantine pieces made that slow. Each row is memoized and
  // its handlers are the same functions every time, so only the rows a
  // click changes are drawn again.
  const TWELVE_LINES: ReviewPage = {
    ...PAGE,
    lines: Array.from({ length: 12 }, (_, i) => ({ n: i + 1, text: i === 2 ? "Hello wrld" : `plain line ${i + 1}`, new_paragraph: i === 0, y: null })),
    flags: [{ ...PAGE.flags[0], line: 3 }],
  };

  it("draws again only the line a click is about, not all twelve", async () => {
    vi.mocked(api.reviewQueue).mockResolvedValue([{ page_id: "pg1", open_flags: 1, model: "claude-sonnet-5-5" }]);
    vi.mocked(api.getPage).mockResolvedValue(TWELVE_LINES);
    const user = userEvent.setup();
    renderReview();
    await openQueuePage(/pg1/);
    await screen.findByText("wrld");
    await waitFor(() => expect(api.pageNeighbors).toHaveBeenCalled());
    await waitFor(() => expect(api.listPictures).toHaveBeenCalled());

    lineRowDrawn.mockClear();
    await user.click(screen.getByText("wrld"));
    expect(await screen.findByRole("button", { name: "Accept as-is" })).toBeInTheDocument();
    expect(lineRowDrawn.mock.calls.length).toBeLessThanOrEqual(2);

    lineRowDrawn.mockClear();
    await user.click(screen.getByText("plain line 8"));
    expect(await screen.findByDisplayValue("plain line 8")).toBeInTheDocument();
    expect(lineRowDrawn.mock.calls.length).toBeLessThanOrEqual(3); // the one now being edited, and the flag's, closing
  });

  it("typing in a line draws nothing at all, not even that line", async () => {
    // The edit box keeps its text to itself until the edit ends (2026-12-14):
    // routing each keystroke through the screen's state redrew the queue,
    // the toolbar and the rest on every character.
    vi.mocked(api.reviewQueue).mockResolvedValue([{ page_id: "pg1", open_flags: 1, model: "claude-sonnet-5-5" }]);
    vi.mocked(api.getPage).mockResolvedValue(TWELVE_LINES);
    const commits = vi.fn();
    const user = userEvent.setup();
    render(
      <MantineProvider theme={theme}>
        <MemoryRouter initialEntries={["/projects/p1/review"]}>
          <Routes>
            <Route
              path="/projects/:projectId/review"
              element={
                <Profiler id="review" onRender={commits}>
                  <TranscriptionReview />
                </Profiler>
              }
            />
          </Routes>
        </MemoryRouter>
      </MantineProvider>
    );
    await openQueuePage(/pg1/);
    await user.click(await screen.findByText("plain line 8"));
    const box = await screen.findByDisplayValue("plain line 8");
    await waitFor(() => expect(api.pageNeighbors).toHaveBeenCalled());
    await waitFor(() => expect(api.listPictures).toHaveBeenCalled());
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 50));
    });

    commits.mockClear();
    await user.type(box, " and more");

    expect(box).toHaveValue("plain line 8 and more");
    expect(commits).not.toHaveBeenCalled();
  });

  it("clicking a flagged word offers alternatives and resolves it", async () => {
    vi.mocked(api.reviewQueue).mockResolvedValue([{ page_id: "pg1", open_flags: 1, model: "claude-sonnet-5-5" }]);
    vi.mocked(api.getPage).mockResolvedValue(PAGE);
    vi.mocked(api.resolveFlag).mockResolvedValue(undefined);

    const user = userEvent.setup();
    renderReview();
    await openQueuePage(/pg1/);
    await user.click(await screen.findByText("wrld"));

    // The box starts as the line's own text, offered as-is.
    expect(await screen.findByDisplayValue("wrld")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Accept as-is" })).toBeInTheDocument();

    // Picking an alternative fills the box rather than applying it...
    const altButton = await screen.findByRole("button", { name: "world" });
    await user.click(altButton);
    expect(screen.getByDisplayValue("world")).toBeInTheDocument();
    expect(api.resolveFlag).not.toHaveBeenCalled();

    // ...and the box's button applies it.
    await user.click(screen.getByRole("button", { name: "Use this" }));
    await waitFor(() => expect(api.resolveFlag).toHaveBeenCalledWith("p1", "pg1", "f1", { acceptAlt: 0, customText: undefined }));
    expect(await screen.findByText("world")).toBeInTheDocument();
    expect(screen.queryByText("wrld")).not.toBeInTheDocument();
  });

  it("disables Save until the open flag is resolved and the detected date is addressed", async () => {
    const page: ReviewPage = {
      ...PAGE,
      date_markers: [],
      date_candidates: [{ line_n: 2, raw: "second line", iso: "2010-03-25", confidence: "high", ambiguous_isos: null, weekday_note: null }],
    };
    vi.mocked(api.reviewQueue).mockResolvedValue([{ page_id: "pg1", open_flags: 1, model: "claude-sonnet-5-5" }]);
    vi.mocked(api.getPage).mockResolvedValue(page);
    vi.mocked(api.resolveFlag).mockResolvedValue(undefined);
    vi.mocked(api.createDateMarker).mockResolvedValue({ id: "m1", line_n: 2, date: "2010-03-25", raw_text: "second line" });

    const user = userEvent.setup();
    renderReview();
    await openQueuePage(/pg1/);

    const saveButton = await screen.findByRole("button", { name: /save/i });
    expect(saveButton).toBeDisabled();

    await user.click(await screen.findByText("wrld"));
    await user.click(await screen.findByRole("button", { name: "world" }));
    await user.click(screen.getByRole("button", { name: "Use this" }));
    await waitFor(() => expect(api.resolveFlag).toHaveBeenCalled());
    expect(saveButton).toBeDisabled(); // flag resolved, but the date candidate is still unaddressed

    await user.click(await screen.findByText(/2010-03-25/));
    await user.click(await screen.findByRole("button", { name: "Confirm" }));
    await waitFor(() => expect(api.createDateMarker).toHaveBeenCalled());

    expect(saveButton).not.toBeDisabled();
  });

  it("clicking elsewhere on a line makes the whole line editable, and saves per-line", async () => {
    const page: ReviewPage = { ...PAGE, flags: [] }; // no open flags -- save gating is covered by its own test below
    vi.mocked(api.reviewQueue).mockResolvedValue([{ page_id: "pg1", open_flags: 1, model: "claude-sonnet-5-5" }]);
    vi.mocked(api.getPage).mockResolvedValue(page);
    vi.mocked(api.updatePageText).mockResolvedValue(undefined);

    const user = userEvent.setup();
    renderReview();
    await openQueuePage(/pg1/);
    await user.click(await screen.findByText("second line"));

    const input = await screen.findByDisplayValue("second line");
    await user.clear(input);
    await user.type(input, "edited second line");
    await user.click(screen.getByRole("button", { name: /save/i }));

    await waitFor(() =>
      expect(api.updatePageText).toHaveBeenCalledWith("p1", "pg1", [
        { n: 1, text: "Hello wrld", new_paragraph: true },
        { n: 2, text: "edited second line", new_paragraph: false },
      ], true, "v1")
    );
  });

  it("keeps another line's flagged word intact and clickable while typing in this one", async () => {
    // The actual bug: layoutLineFlags's fuzzy-match fallback re-ran for
    // every flagged line on every keystroke anywhere on the page,
    // dragging typing itself down. Frozen via layoutLines (only synced
    // once editing starts/switches/ends, never mid-keystroke) -- this
    // doesn't prove the timing, but does prove line 1's flag survives
    // several keystrokes in line 2 untouched and still resolvable.
    vi.mocked(api.reviewQueue).mockResolvedValue([{ page_id: "pg1", open_flags: 1, model: "claude-sonnet-5-5" }]);
    vi.mocked(api.getPage).mockResolvedValue(PAGE);
    vi.mocked(api.resolveFlag).mockResolvedValue(undefined);

    const user = userEvent.setup();
    renderReview();
    await openQueuePage(/pg1/);
    await user.click(await screen.findByText("second line"));
    const input = await screen.findByDisplayValue("second line");
    await user.type(input, " plus more");

    expect(screen.getByText("wrld")).toBeInTheDocument();
    await user.click(screen.getByText("wrld"));
    await user.click(await screen.findByRole("button", { name: "world" }));
    await user.click(screen.getByRole("button", { name: "Use this" }));
    expect(await screen.findByText("world")).toBeInTheDocument();
  });

  it("clicking a line to edit it places the cursor at the clicked point, not wherever focus defaults to", async () => {
    // jsdom has neither of the precise caret-position DOM APIs real
    // browsers use here, and its getBoundingClientRect always reports a
    // zero-size rect -- clickedCharIndex's documented fallback for
    // exactly that case is "treat it as the end of the line," which is
    // also the specific case called out as most important to get right
    // (a long line whose edit box used to end short of the real text).
    vi.mocked(api.reviewQueue).mockResolvedValue([{ page_id: "pg1", open_flags: 1, model: "claude-sonnet-5-5" }]);
    vi.mocked(api.getPage).mockResolvedValue(PAGE);

    const user = userEvent.setup();
    renderReview();
    await openQueuePage(/pg1/);
    await user.click(await screen.findByText("second line"));

    const input = (await screen.findByDisplayValue("second line")) as HTMLInputElement;
    expect(input.selectionStart).toBe("second line".length);
    expect(input.selectionEnd).toBe("second line".length);
  });

  it("auto-saves an edited line when clicking a different line to edit it instead", async () => {
    vi.mocked(api.reviewQueue).mockResolvedValue([{ page_id: "pg1", open_flags: 1, model: "claude-sonnet-5-5" }]);
    vi.mocked(api.getPage).mockResolvedValue(PAGE);
    vi.mocked(api.updatePageText).mockResolvedValue(undefined);

    const user = userEvent.setup();
    renderReview();
    await openQueuePage(/pg1/);
    await user.click(await screen.findByText("second line"));

    const input = await screen.findByDisplayValue("second line");
    await user.clear(input);
    await user.type(input, "edited second line");
    await user.click(await screen.findByText(/Hello/)); // click a different line, without blurring first

    await waitFor(() =>
      expect(api.updatePageText).toHaveBeenCalledWith(
        "p1",
        "pg1",
        [
          { n: 1, text: "Hello wrld", new_paragraph: true },
          { n: 2, text: "edited second line", new_paragraph: false },
        ],
        false, "v1"
      )
    );
  });

  it("auto-saves an edited line, without marking the page reviewed, when navigating away before clicking Save", async () => {
    // Confirmed happening for real: editing a non-flagged word only
    // updated local state until the explicit "Save & mark reviewed"
    // button was clicked, so navigating to another page first silently
    // discarded the edit.
    const page2: ReviewPage = { ...PAGE, page_id: "pg2", lines: [{ n: 1, text: "a different page", new_paragraph: true, y: null }], flags: [] };
    vi.mocked(api.reviewQueue).mockResolvedValue([
      { page_id: "pg1", open_flags: 1, model: "claude-sonnet-5-5" },
      { page_id: "pg2", open_flags: 0, model: "claude-sonnet-5-5" },
    ]);
    vi.mocked(api.getPage).mockImplementation((_projectId, pageId) => Promise.resolve(pageId === "pg2" ? page2 : PAGE));
    vi.mocked(api.updatePageText).mockResolvedValue(undefined);

    const user = userEvent.setup();
    renderReview();
    await openQueuePage(/pg1/);
    await user.click(await screen.findByText("second line"));

    const input = await screen.findByDisplayValue("second line");
    await user.clear(input);
    await user.type(input, "edited second line");
    await openQueuePage(/pg2/); // navigate away without clicking Save

    await waitFor(() =>
      expect(api.updatePageText).toHaveBeenCalledWith(
        "p1",
        "pg1",
        [
          { n: 1, text: "Hello wrld", new_paragraph: true },
          { n: 2, text: "edited second line", new_paragraph: false },
        ],
        false, "v1"
      )
    );
  });

  it("shows the end of the previous page and the start of the next one, read-only, around the lines", async () => {
    vi.mocked(api.reviewQueue).mockResolvedValue([{ page_id: "pg1", open_flags: 1, model: "claude-sonnet-5-5" }]);
    vi.mocked(api.getPage).mockResolvedValue(PAGE);
    vi.mocked(api.pageNeighbors).mockResolvedValue({
      previous: { page_seq: 38, text: "so we had to leave early. When", cut: true, source: "reviewed" },
      next: { page_seq: 40, text: "the river. We had such", cut: true, source: "ocr" },
    });

    renderReview();
    await openQueuePage(/pg1/);

    // Just the words; which page, and how far to trust them, is in the tooltip.
    const before = await screen.findByText("…so we had to leave early. When");
    expect(before).toHaveAttribute("title", expect.stringContaining("End of page 39"));
    const after = screen.getByText("the river. We had such…");
    expect(after).toHaveAttribute("title", expect.stringContaining("Start of page 41, a rough reading by Vision OCR"));
    expect(within(screen.getByTestId("neighbor-before")).queryByRole("button")).toBeNull(); // nothing to click or edit
  });

  it("shows nothing when there's no page before, or the next one has no words yet", async () => {
    vi.mocked(api.reviewQueue).mockResolvedValue([{ page_id: "pg1", open_flags: 1, model: "claude-sonnet-5-5" }]);
    vi.mocked(api.getPage).mockResolvedValue(PAGE);
    vi.mocked(api.pageNeighbors).mockResolvedValue({
      previous: null,
      next: { page_seq: 2, text: null, cut: false, source: "none" },
    });

    renderReview();
    await openQueuePage(/pg1/);

    await screen.findByText("second line");
    await waitFor(() => expect(api.pageNeighbors).toHaveBeenCalledWith("p1", "pg1"));
    expect(screen.queryByTestId("neighbor-before")).toBeNull();
    expect(screen.queryByTestId("neighbor-after")).toBeNull();
  });

  it("puts the neighbouring words one line-gap above the first line and below the last", () => {
    // Lines at 100, 130, 160 px with a 30 px gap: the words go at 70 and 190.
    expect(neighborPlacement([100, 130, 160], 30, true)).toEqual({ shift: 0, before: 70, after: 190 });
    // First line only 10 px from the top of the scan: the scan and every
    // line move down 20 px so there's a full gap above it.
    expect(neighborPlacement([10, 40], 30, true)).toEqual({ shift: 20, before: 0, after: 90 });
    // No page before: nothing moves.
    expect(neighborPlacement([10, 40], 30, false)).toEqual({ shift: 0, before: -20, after: 70 });
    // Lines not positioned against the scan: the words just flow before and after them.
    expect(neighborPlacement([null, null], 30, true)).toEqual({ shift: 0, before: null, after: null });
  });

  it("fetches the neighbouring words only once the page just left has finished saving", async () => {
    // So a just-edited last line (a removed page number, say) shows as it
    // is now, not as the server had it a moment ago.
    const page2: ReviewPage = { ...PAGE, page_id: "pg2", lines: [{ n: 1, text: "a different page", new_paragraph: true, y: null }], flags: [] };
    vi.mocked(api.reviewQueue).mockResolvedValue([
      { page_id: "pg1", open_flags: 1, model: "claude-sonnet-5-5" },
      { page_id: "pg2", open_flags: 0, model: "claude-sonnet-5-5" },
    ]);
    vi.mocked(api.getPage).mockImplementation((_projectId, pageId) => Promise.resolve(pageId === "pg2" ? page2 : PAGE));
    let finishSave!: () => void;
    vi.mocked(api.updatePageText).mockImplementation(() => new Promise((resolve) => (finishSave = () => resolve({ ok: true }))));

    const user = userEvent.setup();
    renderReview();
    await openQueuePage(/pg1/);
    await user.click(await screen.findByText("second line"));
    const input = await screen.findByDisplayValue("second line");
    await user.clear(input);
    await user.type(input, "edited second line");
    await openQueuePage(/pg2/);
    await screen.findByText("a different page");
    await waitFor(() => expect(api.updatePageText).toHaveBeenCalled());

    expect(api.pageNeighbors).not.toHaveBeenCalledWith("p1", "pg2");
    finishSave();
    await waitFor(() => expect(api.pageNeighbors).toHaveBeenCalledWith("p1", "pg2"));
  });

  it("has a Pictures button that says how many boxes the page has and opens the drawing window", async () => {
    vi.mocked(api.reviewQueue).mockResolvedValue([{ page_id: "pg1", open_flags: 1, model: "claude-sonnet-5-5" }]);
    vi.mocked(api.getPage).mockResolvedValue(PAGE);
    vi.mocked(api.listPictures).mockResolvedValue([{ id: "b1", x0: 1, y0: 1, x1: 100, y1: 100 }]);
    const user = userEvent.setup();

    renderReview();
    await openQueuePage(/pg1/);

    await user.click(await screen.findByRole("button", { name: "Pictures (1)" }));
    expect(await screen.findByText("Pictures on this page")).toBeInTheDocument();
    expect(api.listPictures).toHaveBeenCalledWith("p1", "pg1");
  });

  it("auto-saves an edited line on unmount, when navigating away from the Review route entirely", async () => {
    // Confirmed a real gap: the openPage-based autosave above only
    // covers switching to a different page *within this same screen* --
    // leaving the Review route for a different part of the app (and
    // back) unmounts this component instead, with no guarantee a blur
    // event fires in time to save first.
    vi.mocked(api.reviewQueue).mockResolvedValue([{ page_id: "pg1", open_flags: 1, model: "claude-sonnet-5-5" }]);
    vi.mocked(api.getPage).mockResolvedValue(PAGE);
    vi.mocked(api.updatePageText).mockResolvedValue(undefined);

    const user = userEvent.setup();
    const result = renderReview();
    await openQueuePage(/pg1/);
    await user.click(await screen.findByText("second line"));

    const input = await screen.findByDisplayValue("second line");
    await user.clear(input);
    await user.type(input, "edited second line");
    result.unmount(); // leaves the route entirely, without blurring the input first

    await waitFor(() =>
      expect(api.updatePageText).toHaveBeenCalledWith(
        "p1",
        "pg1",
        [
          { n: 1, text: "Hello wrld", new_paragraph: true },
          { n: 2, text: "edited second line", new_paragraph: false },
        ],
        false, "v1"
      )
    );
  });

  it("highlights every matching flag on a line, and still surfaces one whose text doesn't match verbatim", async () => {
    // Confirmed happening on a real page: a line with two flagged words
    // used to only show the first, and a flag whose "text" field
    // disagreed with the line's actual spelling used to vanish
    // entirely with no indication it existed.
    const page: ReviewPage = {
      ...PAGE,
      lines: [{ n: 1, text: "the Estrela. Syphus and I got ice cream", new_paragraph: true, y: null }],
      flags: [
        { id: "f1", line: 1, text: "the Estrela", alts: [], reason: "unclear", status: "open", kind: "uncertain", lang: null, bbox: null, bbox_approx: false },
        { id: "f2", line: 1, text: "Syphus", alts: [], reason: "unclear", status: "open", kind: "uncertain", lang: null, bbox: null, bbox_approx: false },
        { id: "f3", line: 1, text: "Elisabete", alts: ["Elizabete"], reason: "unclear", status: "open", kind: "uncertain", lang: null, bbox: null, bbox_approx: false },
      ],
    };
    vi.mocked(api.reviewQueue).mockResolvedValue([{ page_id: "pg1", open_flags: 3, model: "claude-sonnet-5-5" }]);
    vi.mocked(api.getPage).mockResolvedValue(page);

    const user = userEvent.setup();
    renderReview();
    await openQueuePage(/pg1/);

    expect(await screen.findByText("the Estrela")).toBeInTheDocument();
    expect(await screen.findByText("Syphus")).toBeInTheDocument();
    expect(await screen.findByText(/⚠.*Elisabete/)).toBeInTheDocument();
  });

  it("locates and resolves a flag via one of its alts when its own text doesn't match the line verbatim", async () => {
    // Reproduces a real page: flag.text was "L.D!" but the line actually
    // read "LD!" -- not a substring match -- while one of the flag's own
    // alts, "LD!", matched the line exactly. Before this fix the flag
    // showed up as an "unlocated" badge tacked onto the end of the line
    // instead of inline over the real "LD!", and resolving it silently
    // did nothing to the line's text (split() never found "L.D!" to
    // split on).
    const page: ReviewPage = {
      ...PAGE,
      lines: [{ n: 1, text: "LD! It was still difficult to get up.", new_paragraph: true, y: null }],
      flags: [
        { id: "f1", line: 1, text: "L.D!", alts: ["LD!", "L.D!"], reason: "unclear", status: "open", kind: "uncertain", lang: null, bbox: null, bbox_approx: false },
      ],
    };
    vi.mocked(api.reviewQueue).mockResolvedValue([{ page_id: "pg1", open_flags: 1, model: "claude-sonnet-5-5" }]);
    vi.mocked(api.getPage).mockResolvedValue(page);
    vi.mocked(api.resolveFlag).mockResolvedValue(undefined);
    vi.mocked(api.updatePageText).mockResolvedValue(undefined);

    const user = userEvent.setup();
    renderReview();
    await openQueuePage(/pg1/);

    // Located inline (as "LD!", not tacked on as an unlocated "⚠" badge).
    const flaggedSpan = await screen.findByText("LD!");
    expect(screen.queryByText(/⚠/)).not.toBeInTheDocument();

    await user.click(flaggedSpan);
    await user.click(await screen.findByRole("button", { name: "L.D!" }));
    await user.click(screen.getByRole("button", { name: "Use this" }));

    await waitFor(() => expect(api.resolveFlag).toHaveBeenCalledWith("p1", "pg1", "f1", { acceptAlt: 1, customText: undefined }));

    // Re-rendered inline as "L.D!" now (the resolved reading), split
    // across its own flag span and the rest of the line's plain text --
    // checking the actual underlying line state (via what a save would
    // persist) rather than a single findByText, since RTL can't match a
    // string that spans multiple sibling elements.
    expect(await screen.findByText("L.D!")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: /save/i }));
    await waitFor(() =>
      expect(api.updatePageText).toHaveBeenCalledWith("p1", "pg1", [
        { n: 1, text: "L.D! It was still difficult to get up.", new_paragraph: true },
      ], true, "v1")
    );
  });

  it("merges two flags sharing the same bbox into one popover and resolves both with one click", async () => {
    // Reproduces a real page (95ed77af): an "uncertain spelling" flag
    // ("Tunnel Singing", already resolved to that spelling) and a
    // separate "reads awkwardly" flag ("Funnel Singing" -- the pre-edit
    // wording) both pointed at the exact same bbox. Before merging,
    // resolving the first stranded the second forever: its own text
    // described wording that no longer existed anywhere in the line once
    // the first flag's resolution changed it.
    const sharedBbox = { x0: 822, y0: 316, x1: 1439, y1: 447 };
    const page: ReviewPage = {
      ...PAGE,
      lines: [{ n: 1, text: "met a guy at Tunnel Singing who came back", new_paragraph: true, y: null }],
      flags: [
        { id: "f1", line: 1, text: "Tunnel Singing", alts: ["Funnel Singing", "Fennel Singing"], reason: "unclear spelling", status: "edited", kind: "uncertain", lang: null, bbox: sharedBbox, bbox_approx: false },
        { id: "f2", line: 1, text: "Funnel Singing", alts: ["Fennel Singing", "Funnel Sing-ing"], reason: "odd phrase for this context", status: "open", kind: "awkward", lang: null, bbox: sharedBbox, bbox_approx: false },
      ],
    };
    vi.mocked(api.reviewQueue).mockResolvedValue([{ page_id: "pg1", open_flags: 1, model: "claude-sonnet-5-5" }]);
    vi.mocked(api.getPage).mockResolvedValue(page);
    vi.mocked(api.resolveFlag).mockResolvedValue(undefined);
    vi.mocked(api.updatePageText).mockResolvedValue(undefined);

    const user = userEvent.setup();
    renderReview();
    await openQueuePage(/pg1/);

    // Only ONE highlighted span for the shared phrase, not two, and no
    // stranded "⚠" badge for the second flag.
    const flaggedSpan = await screen.findByText("Tunnel Singing");
    expect(screen.queryByText(/⚠/)).not.toBeInTheDocument();

    await user.click(flaggedSpan);
    // Both flags' reasons are visible in the one popover.
    expect(await screen.findByText(/unclear spelling/)).toBeInTheDocument();
    expect(screen.getByText(/odd phrase for this context/)).toBeInTheDocument();

    await user.click(await screen.findByRole("button", { name: "Fennel Singing" }));
    await user.click(screen.getByRole("button", { name: "Use this" }));

    await waitFor(() => {
      expect(api.resolveFlag).toHaveBeenCalledWith("p1", "pg1", "f1", { acceptAlt: 1, customText: undefined });
      expect(api.resolveFlag).toHaveBeenCalledWith("p1", "pg1", "f2", { acceptAlt: 0, customText: undefined });
    });

    await user.click(screen.getByRole("button", { name: /save/i }));
    await waitFor(() =>
      expect(api.updatePageText).toHaveBeenCalledWith("p1", "pg1", [
        { n: 1, text: "met a guy at Fennel Singing who came back", new_paragraph: true },
      ], true, "v1")
    );
  });

  it("locates and resolves a flag via a close spelling when neither its text nor any alt matches the line verbatim", async () => {
    // Reproduces a real page (ecdad421): flag.text was "Elisabete" (alts
    // ["Elisabete", "Elizabeth"]) but the line itself actually read
    // "Elizabete" -- a one-letter spelling slip the model made between
    // its own flag and its own transcription, so none of the three
    // spellings are a verbatim substring match. Before this fix that
    // meant an unlocated "⚠" badge with no way to resolve it.
    const page: ReviewPage = {
      ...PAGE,
      lines: [{ n: 1, text: "After the baptism, we had a party. Elizabete had", new_paragraph: true, y: null }],
      flags: [
        { id: "f1", line: 1, text: "Elisabete", alts: ["Elisabete", "Elizabeth"], reason: "unclear", status: "open", kind: "uncertain", lang: null, bbox: null, bbox_approx: false },
      ],
    };
    vi.mocked(api.reviewQueue).mockResolvedValue([{ page_id: "pg1", open_flags: 1, model: "claude-sonnet-5-5" }]);
    vi.mocked(api.getPage).mockResolvedValue(page);
    vi.mocked(api.resolveFlag).mockResolvedValue(undefined);
    vi.mocked(api.updatePageText).mockResolvedValue(undefined);

    const user = userEvent.setup();
    renderReview();
    await openQueuePage(/pg1/);

    const flaggedSpan = await screen.findByText("Elizabete");
    expect(screen.queryByText(/⚠/)).not.toBeInTheDocument();

    await user.click(flaggedSpan);
    await user.click(await screen.findByRole("button", { name: "Elizabeth" }));
    await user.click(screen.getByRole("button", { name: "Use this" }));

    await waitFor(() => expect(api.resolveFlag).toHaveBeenCalledWith("p1", "pg1", "f1", { acceptAlt: 1, customText: undefined }));
    await user.click(screen.getByRole("button", { name: /save/i }));
    await waitFor(() =>
      expect(api.updatePageText).toHaveBeenCalledWith("p1", "pg1", [
        { n: 1, text: "After the baptism, we had a party. Elizabeth had", new_paragraph: true },
      ], true, "v1")
    );
  });

  it("surfaces a struck-through word and removes it cleanly from the line", async () => {
    // TRANSCRIPTION_PROMPT has always asked the model for a
    // "strikethrough" list, but it was silently discarded -- never
    // turned into a flag, so a crossed-out word never surfaced
    // anywhere in the review UI at all.
    const page: ReviewPage = {
      ...PAGE,
      lines: [{ n: 1, text: "went to the old store yesterday", new_paragraph: true, y: null }],
      flags: [
        { id: "f1", line: 1, text: "old", alts: [], reason: "struck through in the handwriting", status: "open", kind: "struck", lang: null, bbox: null, bbox_approx: false },
      ],
    };
    vi.mocked(api.reviewQueue).mockResolvedValue([{ page_id: "pg1", open_flags: 1, model: "claude-sonnet-5-5" }]);
    vi.mocked(api.getPage).mockResolvedValue(page);
    vi.mocked(api.resolveFlag).mockResolvedValue(undefined);
    vi.mocked(api.updatePageText).mockResolvedValue(undefined);

    const user = userEvent.setup();
    renderReview();
    await openQueuePage(/pg1/);

    const struckSpan = await screen.findByText("old");
    await user.click(struckSpan);
    await user.click(await screen.findByRole("button", { name: "Remove" }));

    await waitFor(() => expect(api.resolveFlag).toHaveBeenCalledWith("p1", "pg1", "f1", { acceptAlt: undefined, customText: "" }));
    // Gone from the line entirely, not left as a double space.
    expect(screen.queryByText("old")).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: /save/i }));
    await waitFor(() =>
      expect(api.updatePageText).toHaveBeenCalledWith("p1", "pg1", [{ n: 1, text: "went to the store yesterday", new_paragraph: true }], true, "v1")
    );
  });

  it("still offers Remove when a struck flag overlaps a differently-kinded flag on the same text", async () => {
    // Reproduces a real page (f05fd8fe): the model flagged the exact
    // same placeholder text ("[struck word]") as both `struck` (from
    // `strikethrough[]`) and `uncertain` (from `uncertain[]`, with its
    // own alt guesses) -- same bbox, so they land in one merged popover
    // group. The old `isStruck = flags.every(...)` check went false for
    // a mixed group, so the Remove button never rendered at all and the
    // placeholder got committed into the final text verbatim with no way
    // to strip it.
    const bbox = { x0: 10, y0: 10, x1: 50, y1: 20 };
    const page: ReviewPage = {
      ...PAGE,
      lines: [{ n: 1, text: "something [struck word] me", new_paragraph: true, y: null }],
      flags: [
        { id: "f1", line: 1, text: "[struck word]", alts: [], reason: "struck through in the handwriting", status: "open", kind: "struck", lang: null, bbox, bbox_approx: false },
        { id: "f2", line: 1, text: "[struck word]", alts: ["to", "it"], reason: "illegible", status: "open", kind: "uncertain", lang: null, bbox, bbox_approx: false },
      ],
    };
    vi.mocked(api.reviewQueue).mockResolvedValue([{ page_id: "pg1", open_flags: 1, model: "claude-sonnet-5-5" }]);
    vi.mocked(api.getPage).mockResolvedValue(page);
    vi.mocked(api.resolveFlag).mockResolvedValue(undefined);
    vi.mocked(api.updatePageText).mockResolvedValue(undefined);

    const user = userEvent.setup();
    renderReview();
    await openQueuePage(/pg1/);

    const struckSpan = await screen.findByText("[struck word]");
    await user.click(struckSpan);
    // Both this and the alt options are now offered side by side.
    expect(await screen.findByRole("button", { name: "Remove" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "to" })).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Remove" }));

    expect(screen.queryByText("[struck word]")).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: /save/i }));
    await waitFor(() =>
      expect(api.updatePageText).toHaveBeenCalledWith("p1", "pg1", [{ n: 1, text: "something me", new_paragraph: true }], true, "v1")
    );
  });

  it("toggles a paragraph break on and off, saving immediately", async () => {
    // The model sometimes guesses a paragraph break wrong in either
    // direction -- previously new_paragraph was only ever shown
    // read-only (the indent cue), with no way to correct it.
    vi.mocked(api.reviewQueue).mockResolvedValue([{ page_id: "pg1", open_flags: 1, model: "claude-sonnet-5-5" }]);
    vi.mocked(api.getPage).mockResolvedValue(PAGE);
    vi.mocked(api.updatePageText).mockResolvedValue(undefined);

    const user = userEvent.setup();
    renderReview();
    await openQueuePage(/pg1/);
    await screen.findByText("second line");

    // Line 2 starts as new_paragraph: false -- add a break.
    await user.click(screen.getByTitle(/continues the previous line's paragraph/i));
    await waitFor(() =>
      expect(api.updatePageText).toHaveBeenLastCalledWith(
        "p1",
        "pg1",
        [
          { n: 1, text: "Hello wrld", new_paragraph: true },
          { n: 2, text: "second line", new_paragraph: true },
        ],
        false, "v1"
      )
    );

    // Line 1 starts as new_paragraph: true -- remove it (merge with
    // whatever precedes it on the page). Line 2 is now also true (just
    // toggled above), so both share this title -- line 1 is first in
    // DOM order.
    await user.click(screen.getAllByTitle(/starts a new paragraph here/i)[0]);
    await waitFor(() =>
      expect(api.updatePageText).toHaveBeenLastCalledWith(
        "p1",
        "pg1",
        [
          { n: 1, text: "Hello wrld", new_paragraph: false },
          { n: 2, text: "second line", new_paragraph: true },
        ],
        false, "v1"
      )
    );
  });

  it("marks an existing flag as non-English without changing its text", async () => {
    // Reproduces a real page (028a6b16): "mole" was flagged as both
    // uncertain and awkward -- it's actually a correctly-spelled
    // Portuguese word, not a misreading, so there's no better spelling to
    // pick. The fix is to confirm the text as-is while tagging it.
    const page: ReviewPage = {
      ...PAGE,
      lines: [{ n: 1, text: "he's kind of mole, but", new_paragraph: true, y: null }],
      flags: [
        { id: "f1", line: 1, text: "mole", alts: ["male", "mule"], reason: "unclear word", status: "open", kind: "uncertain", lang: null, bbox: null, bbox_approx: false },
      ],
    };
    vi.mocked(api.reviewQueue).mockResolvedValue([{ page_id: "pg1", open_flags: 1, model: "claude-sonnet-5-5" }]);
    vi.mocked(api.getPage).mockResolvedValue(page);
    vi.mocked(api.resolveFlag).mockResolvedValue(undefined);

    const user = userEvent.setup();
    renderReview();
    await openQueuePage(/pg1/);

    await user.click(await screen.findByText("mole"));
    const select = await screen.findByPlaceholderText("Search language...");
    await user.click(select);
    await user.type(select, "Portug");
    await user.click(await screen.findByText("Portuguese"));

    await waitFor(() =>
      expect(api.resolveFlag).toHaveBeenCalledWith("p1", "pg1", "f1", { acceptAlt: undefined, customText: undefined, lang: "pt" })
    );
    // Text unchanged -- this was never a spelling correction.
    const resolvedSpan = screen.getByText("mole");
    expect(resolvedSpan).toBeInTheDocument();
    // Distinct from an ordinary resolved (green) flag -- confirming a
    // language tag is a different kind of "resolved" than confirming a
    // spelling, and should read differently at a glance.
    expect(resolvedSpan.style.backgroundColor).toBe("var(--mantine-color-grape-2)");
  });

  it("tags an arbitrary selected word as non-English, independent of any existing flag", async () => {
    const page: ReviewPage = {
      ...PAGE,
      lines: [{ n: 1, text: "we met Paulo Cesar yesterday", new_paragraph: true, y: null }],
      flags: [],
    };
    vi.mocked(api.reviewQueue).mockResolvedValue([{ page_id: "pg1", open_flags: 0, model: "claude-sonnet-5-5" }]);
    vi.mocked(api.getPage).mockResolvedValue(page);
    vi.mocked(api.createNonEnglishFlag).mockResolvedValue({
      id: "f1",
      line: 1,
      text: "Paulo Cesar",
      alts: [],
      reason: 'marked non-English ("pt")',
      status: "accepted",
      kind: "non_english",
      lang: "pt",
      bbox: null,
      bbox_approx: false,
    });

    const user = userEvent.setup();
    renderReview();
    await openQueuePage(/pg1/);

    await user.click(await screen.findByText("we met Paulo Cesar yesterday"));
    const input = screen.getByDisplayValue("we met Paulo Cesar yesterday") as HTMLInputElement;
    input.setSelectionRange(7, 18); // "Paulo Cesar"

    await user.click(screen.getByTitle("Tag selected text as non-English"));
    const select = await screen.findByPlaceholderText("Search language...");
    await user.click(select);
    await user.type(select, "Portug");
    await user.click(await screen.findByText("Portuguese"));

    await waitFor(() => expect(api.createNonEnglishFlag).toHaveBeenCalledWith("p1", "pg1", 1, "Paulo Cesar", "pt"));
    expect(await screen.findByText("Paulo Cesar")).toBeInTheDocument();
  });

  it("prefers a longer phrase tag over a shorter one already flagged at the same starting point", async () => {
    // Confirmed live on a real page (2026-12-15): tagging the full phrase
    // "Eu gosto machinas" as Portuguese kept silently losing to an
    // earlier, shorter "Eu gosto " flag that happened to come first in
    // the flags array -- both start at character 0, and the layout
    // picked whichever was first in array order rather than the one
    // that actually covers more text.
    const shortFlag: ReviewFlag = {
      id: "short1",
      line: 1,
      text: "Eu gosto ",
      alts: [],
      reason: 'marked non-English ("pt")',
      status: "accepted",
      kind: "non_english",
      lang: "pt",
      bbox: null,
      bbox_approx: false,
    };
    const page: ReviewPage = {
      ...PAGE,
      lines: [{ n: 1, text: "Eu gosto machinas", new_paragraph: true, y: null }],
      flags: [shortFlag],
    };
    vi.mocked(api.reviewQueue).mockResolvedValue([{ page_id: "pg1", open_flags: 0, model: "claude-sonnet-5-5" }]);
    vi.mocked(api.getPage).mockResolvedValue(page);
    vi.mocked(api.createNonEnglishFlag).mockResolvedValue({
      ...shortFlag,
      id: "long1",
      text: "Eu gosto machinas",
    });

    const user = userEvent.setup();
    renderReview();
    await openQueuePage(/pg1/);

    // The shorter flag already wins the inline slot on page load.
    expect(await screen.findByText("Eu gosto")).toBeInTheDocument();

    await user.click(screen.getByText("Eu gosto"));
    // Clicking the already-flagged segment opens its own popover rather
    // than starting a line edit -- enter edit mode from the plain-text
    // tail of the line instead, same as a real reviewer would.
    await user.click(screen.getByText("machinas"));
    const input = screen.getByDisplayValue("Eu gosto machinas") as HTMLInputElement;
    input.setSelectionRange(0, 18); // the whole phrase

    await user.click(screen.getByTitle("Tag selected text as non-English"));
    const select = await screen.findByPlaceholderText("Search language...");
    await user.click(select);
    await user.type(select, "Portug");
    await user.click(await screen.findByText("Portuguese"));

    await waitFor(() =>
      expect(api.createNonEnglishFlag).toHaveBeenCalledWith("p1", "pg1", 1, "Eu gosto machinas", "pt")
    );
    // The full phrase now renders as one inline unit, not split with the
    // shorter flag still occupying the first 9 characters.
    expect(await screen.findByText("Eu gosto machinas")).toBeInTheDocument();
  });

  it("prefers the longest candidate within a single bbox-merged group of flags", async () => {
    // Confirmed live on page 74e41ae8 (2026-12-15): an old, already-
    // resolved "machinas" flag (left over from the original
    // transcription) shares a bbox with a new phrase-level "Eu gosto
    // machinas" Portuguese tag -- real values pulled from that page --
    // so groupOverlappingFlags merges them into ONE group. Within that
    // group, anchorTextForCandidates used to return whichever candidate
    // text happened to come first (the short, older "machinas"),
    // discarding the longer phrase entirely even though it's also a
    // valid match in the very same group.
    const oldWordFlag: ReviewFlag = {
      id: "old-word",
      line: 1,
      text: "machinas",
      alts: [],
      reason: "uncertain spelling",
      status: "edited",
      kind: "uncertain",
      lang: null,
      bbox: { x0: 1137, y0: 1171, x1: 1436, y1: 1259 },
      bbox_approx: true,
    };
    const phraseFlag: ReviewFlag = {
      id: "phrase",
      line: 1,
      text: "Eu gosto machinas",
      alts: [],
      reason: 'marked non-English ("pt")',
      status: "accepted",
      kind: "non_english",
      lang: "pt",
      bbox: { x0: 802, y0: 1171, x1: 1436, y1: 1264 },
      bbox_approx: true,
    };
    const page: ReviewPage = {
      ...PAGE,
      lines: [{ n: 1, text: "Eu gosto machinas", new_paragraph: true, y: null }],
      flags: [oldWordFlag, phraseFlag],
    };
    vi.mocked(api.reviewQueue).mockResolvedValue([{ page_id: "pg1", open_flags: 0, model: "claude-sonnet-5-5" }]);
    vi.mocked(api.getPage).mockResolvedValue(page);

    renderReview();
    await openQueuePage(/pg1/);

    expect(await screen.findByText("Eu gosto machinas")).toBeInTheDocument();
    expect(screen.queryByText("Eu gosto")).not.toBeInTheDocument();
  });

  it("shows a detected date candidate and confirms it into a marker", async () => {
    const page: ReviewPage = {
      ...PAGE,
      lines: [{ n: 1, text: "October 27, 2008", new_paragraph: true, y: null }],
      flags: [],
      date_markers: [],
      date_candidates: [{ line_n: 1, raw: "October 27, 2008", iso: "2008-10-27", confidence: "high", ambiguous_isos: null, weekday_note: null }],
    };
    vi.mocked(api.reviewQueue).mockResolvedValue([{ page_id: "pg1", open_flags: 0, model: "claude-sonnet-5-5" }]);
    vi.mocked(api.getPage).mockResolvedValue(page);
    vi.mocked(api.createDateMarker).mockResolvedValue({ id: "m1", line_n: 1, date: "2008-10-27", raw_text: "October 27, 2008" });

    const user = userEvent.setup();
    renderReview();
    await openQueuePage(/pg1/);

    const chip = await screen.findByText(/2008-10-27/);
    await user.click(chip);
    await user.click(await screen.findByRole("button", { name: "Confirm" }));

    await waitFor(() => expect(api.createDateMarker).toHaveBeenCalledWith("p1", "pg1", 1, "2008-10-27", "October 27, 2008"));
  });

  // 2027-01-01: a date line fixed by hand showed no suggestion until the
  // page was opened again, so the date was set by hand too.
  const typedDate: DateCandidate = { line_n: 2, raw: "14 Setembro", iso: "2010-09-14", confidence: "high", ambiguous_isos: null, weekday_note: null };

  it("suggests a date typed into a line as soon as its save comes back", async () => {
    vi.mocked(api.reviewQueue).mockResolvedValue([{ page_id: "pg1", open_flags: 0, model: "claude-sonnet-5-5" }]);
    vi.mocked(api.getPage).mockResolvedValue({ ...PAGE, flags: [], date_markers: [], date_candidates: [] });
    vi.mocked(api.updatePageText).mockResolvedValue({ ok: true, text_version: "v2", date_candidates: [typedDate] });

    const user = userEvent.setup();
    renderReview();
    await openQueuePage(/pg1/);
    const saveButton = await screen.findByRole("button", { name: /save/i });
    expect(saveButton).not.toBeDisabled();
    await user.click(await screen.findByText("second line"));
    const input = await screen.findByDisplayValue("second line");
    await user.clear(input);
    await user.type(input, "14 Setembro 2010{Enter}");

    await user.click(await screen.findByText(/2010-09-14/));
    expect(await screen.findByText('Detected from "14 Setembro"')).toBeInTheDocument();
    // Like a date found when the page opened: settled before the page is done.
    expect(saveButton).toBeDisabled();
  });

  it("waits for the newest save's answer before suggesting a date", async () => {
    vi.mocked(api.reviewQueue).mockResolvedValue([{ page_id: "pg1", open_flags: 0, model: "claude-sonnet-5-5" }]);
    vi.mocked(api.getPage).mockResolvedValue({ ...PAGE, flags: [], date_markers: [], date_candidates: [] });
    const answers: ((saved: PageTextSaved) => void)[] = [];
    vi.mocked(api.updatePageText).mockImplementation(() => new Promise<PageTextSaved>((resolve) => answers.push(resolve)));

    const user = userEvent.setup();
    renderReview();
    await openQueuePage(/pg1/);
    await user.click(await screen.findByText("second line"));
    const input = await screen.findByDisplayValue("second line");
    await user.clear(input);
    await user.type(input, "14 Setembro 2010{Enter}");
    await waitFor(() => expect(answers).toHaveLength(1));
    // Changed again while that save is still going: the year taken out.
    await user.click(await screen.findByText("14 Setembro 2010"));
    const again = await screen.findByDisplayValue("14 Setembro 2010");
    await user.clear(again);
    await user.type(again, "14 Setembro{Enter}");

    // The first answer shows the line as it was.
    await act(async () => answers[0]({ ok: true, text_version: "v2", date_candidates: [typedDate] }));
    await waitFor(() => expect(answers).toHaveLength(2));
    expect(screen.queryByText(/2010-09-14/)).not.toBeInTheDocument();
    await act(async () => answers[1]({ ok: true, text_version: "v3", date_candidates: [] }));
    expect(screen.queryByText(/2010-09-14/)).not.toBeInTheDocument();
  });

  it("doesn't put a save's dates on the next page when the answer lands while it opens", async () => {
    vi.mocked(api.reviewQueue).mockResolvedValue([
      { page_id: "pg1", open_flags: 0, model: "claude-sonnet-5-5" },
      { page_id: "pg2", open_flags: 0, model: "claude-sonnet-5-5" },
    ]);
    vi.mocked(api.getPage).mockImplementation((_p, id) => Promise.resolve({ ...PAGE, page_id: id, flags: [], date_markers: [], date_candidates: [] }));
    let answer: (saved: PageTextSaved) => void = () => undefined;
    vi.mocked(api.updatePageText).mockImplementation(() => new Promise<PageTextSaved>((resolve) => (answer = resolve)));
    let grantPg2: (granted: { ok: true }) => void = () => undefined;
    vi.mocked(api.acquirePageLease).mockImplementation((_p, id) =>
      id === "pg2" ? new Promise((resolve) => (grantPg2 = resolve)) : Promise.resolve({ ok: true })
    );

    const user = userEvent.setup();
    renderReview();
    await openQueuePage(/pg1/);
    await user.click(await screen.findByText("second line"));
    const input = await screen.findByDisplayValue("second line");
    await user.clear(input);
    await user.type(input, "14 Setembro 2010{Enter}");
    await waitFor(() => expect(api.updatePageText).toHaveBeenCalledTimes(1));
    await openQueuePage(/pg2/);
    await waitFor(() => expect(api.acquirePageLease).toHaveBeenCalledWith("p1", "pg2", false));

    // pg2 is handed to the screen, and pg1's answer lands before pg2 is
    // drawn (nothing is drawn until this act is over).
    await act(async () => {
      grantPg2({ ok: true });
      for (let i = 0; i < 10; i++) await Promise.resolve();
      answer({ ok: true, text_version: "v2", date_candidates: [typedDate] });
      for (let i = 0; i < 10; i++) await Promise.resolve();
    });
    await waitFor(() => expect(screen.queryByDisplayValue("14 Setembro 2010")).not.toBeInTheDocument());
    expect(await screen.findByText("second line")).toBeInTheDocument(); // pg2's own line 2
    expect(screen.queryByText(/2010-09-14/)).not.toBeInTheDocument();
  });

  it("doesn't put a save's dates on the page being left when going back to the page they're for", async () => {
    vi.mocked(api.reviewQueue).mockResolvedValue([
      { page_id: "pg1", open_flags: 0, model: "claude-sonnet-5-5" },
      { page_id: "pg2", open_flags: 0, model: "claude-sonnet-5-5" },
    ]);
    let holdPg1 = false;
    let showPg1: () => void = () => undefined;
    vi.mocked(api.getPage).mockImplementation((_p, id) => {
      const page = { ...PAGE, page_id: id, flags: [], date_markers: [], date_candidates: [] };
      if (id !== "pg1" || !holdPg1) return Promise.resolve(page);
      // pg1 as saved, with its date, once the test lets it arrive.
      const saved = { ...page, lines: PAGE.lines.map((l) => (l.n === 2 ? { ...l, text: "14 Setembro 2010" } : l)), date_candidates: [typedDate] };
      return new Promise<ReviewPage>((resolve) => (showPg1 = () => resolve(saved)));
    });
    let answer: (saved: PageTextSaved) => void = () => undefined;
    vi.mocked(api.updatePageText).mockImplementation(() => new Promise<PageTextSaved>((resolve) => (answer = resolve)));

    const user = userEvent.setup();
    renderReview();
    await openQueuePage(/pg1/);
    await user.click(await screen.findByText("second line"));
    const input = await screen.findByDisplayValue("second line");
    await user.clear(input);
    await user.type(input, "14 Setembro 2010{Enter}");
    await waitFor(() => expect(api.updatePageText).toHaveBeenCalledTimes(1));
    await openQueuePage(/pg2/);
    expect(await screen.findByText("second line")).toBeInTheDocument(); // pg2's own line 2

    // Back to pg1 while its save is still going: the screen waits for it,
    // with pg2 still showing.
    holdPg1 = true;
    await openQueuePage(/pg1/);
    await waitFor(() => expect(api.acquirePageLease).toHaveBeenLastCalledWith("p1", "pg1", false));
    await act(async () => answer({ ok: true, text_version: "v2", date_candidates: [typedDate] }));
    await waitFor(() => expect(vi.mocked(api.getPage).mock.calls.filter(([, id]) => id === "pg1").length).toBeGreaterThan(1));
    expect(screen.getByText("second line")).toBeInTheDocument(); // still pg2
    expect(screen.queryByText(/2010-09-14/)).not.toBeInTheDocument();
    await act(async () => showPg1());
    expect(await screen.findByText("14 Setembro 2010")).toBeInTheDocument(); // pg1, as saved
    expect(screen.getByText(/2010-09-14/)).toBeInTheDocument(); // and its date, on the right page
  });

  it("doesn't put a save's dates on the next page when the answer comes after moving on", async () => {
    vi.mocked(api.reviewQueue).mockResolvedValue([
      { page_id: "pg1", open_flags: 0, model: "claude-sonnet-5-5" },
      { page_id: "pg2", open_flags: 0, model: "claude-sonnet-5-5" },
    ]);
    vi.mocked(api.getPage).mockImplementation((_p, id) => Promise.resolve({ ...PAGE, page_id: id, flags: [], date_markers: [], date_candidates: [] }));
    let answer: (saved: PageTextSaved) => void = () => undefined;
    vi.mocked(api.updatePageText).mockImplementation(() => new Promise<PageTextSaved>((resolve) => (answer = resolve)));

    const user = userEvent.setup();
    renderReview();
    await openQueuePage(/pg1/);
    await user.click(await screen.findByText("second line"));
    const input = await screen.findByDisplayValue("second line");
    await user.clear(input);
    await user.type(input, "14 Setembro 2010{Enter}");
    await waitFor(() => expect(api.updatePageText).toHaveBeenCalledTimes(1));

    await openQueuePage(/pg2/);
    await waitFor(() => expect(screen.getByText("second line")).toBeInTheDocument()); // pg2's own line 2
    await act(async () => answer({ ok: true, text_version: "v2", date_candidates: [typedDate] }));
    await waitFor(() => expect(api.releasePageLease).toHaveBeenCalledWith("p1", "pg1")); // pg1's save has landed
    expect(screen.queryByText(/2010-09-14/)).not.toBeInTheDocument();
  });

  it("inserts a blank line before an existing one and saves the full array", async () => {
    vi.mocked(api.reviewQueue).mockResolvedValue([{ page_id: "pg1", open_flags: 1, model: "claude-sonnet-5-5" }]);
    vi.mocked(api.getPage).mockResolvedValue(PAGE);
    vi.mocked(api.updatePageText).mockResolvedValue(undefined);

    const user = userEvent.setup();
    renderReview();
    await openQueuePage(/pg1/);
    await screen.findByText("second line");

    const insertButtons = screen.getAllByTitle(/Insert a line above this one/);
    await user.click(insertButtons[0]); // before line 1 (n: 1), new line lands at n: 0.5

    await waitFor(() =>
      expect(api.updatePageText).toHaveBeenCalledWith(
        "p1",
        "pg1",
        [
          { n: 0.5, text: "", new_paragraph: false },
          { n: 1, text: "Hello wrld", new_paragraph: true },
          { n: 2, text: "second line", new_paragraph: false },
        ],
        false, "v1"
      )
    );
  });

  it("removes an inserted line but not a real transcribed one", async () => {
    // Real bug reported live: tapping "+ date" twice by mistake left two
    // blank inserted lines stacked on each other with no way back out
    // except leaving one permanently blank.
    vi.mocked(api.reviewQueue).mockResolvedValue([{ page_id: "pg1", open_flags: 1, model: "claude-sonnet-5-5" }]);
    vi.mocked(api.getPage).mockResolvedValue(PAGE);
    vi.mocked(api.updatePageText).mockResolvedValue(undefined);

    const user = userEvent.setup();
    renderReview();
    await openQueuePage(/pg1/);
    await screen.findByText("second line");

    // A real transcribed line never gets a remove button -- only an
    // inserted one does.
    expect(screen.queryAllByTitle(/Remove this inserted line/)).toHaveLength(0);

    const insertButtons = screen.getAllByTitle(/Insert a line above this one/);
    await user.click(insertButtons[0]); // adds an inserted line at n: 0.5
    await waitFor(() => expect(api.updatePageText).toHaveBeenCalledTimes(1));

    const removeButtons = screen.getAllByTitle(/Remove this inserted line/);
    expect(removeButtons).toHaveLength(1); // only the one inserted line, not line 1 or 2
    await user.click(removeButtons[0]);

    await waitFor(() =>
      expect(api.updatePageText).toHaveBeenLastCalledWith(
        "p1",
        "pg1",
        [
          { n: 1, text: "Hello wrld", new_paragraph: true },
          { n: 2, text: "second line", new_paragraph: false },
        ],
        false, "v1"
      )
    );
    expect(screen.queryAllByTitle(/Remove this inserted line/)).toHaveLength(0);
  });

  it("leaves an inserted line empty when nothing is typed in it, not with the last edited line's words", async () => {
    // The words typed into a line live in one place until it's saved, and
    // that still held the last line edited: a line inserted after it and
    // left without typing got that line's words.
    vi.mocked(api.reviewQueue).mockResolvedValue([{ page_id: "pg1", open_flags: 1, model: "claude-sonnet-5-5" }]);
    vi.mocked(api.getPage).mockResolvedValue(PAGE);
    vi.mocked(api.updatePageText).mockResolvedValue(undefined);

    const user = userEvent.setup();
    renderReview();
    await openQueuePage(/pg1/);
    await user.click(await screen.findByText("second line"));
    await user.type(screen.getByDisplayValue("second line"), " too{Enter}");
    await user.click(screen.getAllByTitle(/Insert a line above this one/)[0]);
    const box = document.activeElement as HTMLInputElement;
    expect(box).toHaveValue("");
    fireEvent.blur(box);

    await waitFor(() =>
      expect(api.updatePageText).toHaveBeenLastCalledWith(
        "p1",
        "pg1",
        [
          { n: 0.5, text: "", new_paragraph: false },
          { n: 1, text: "Hello wrld", new_paragraph: true },
          { n: 2, text: "second line too", new_paragraph: false },
        ],
        false, "v1"
      )
    );
  });

  it("finishing a page opens the one after it in the queue, not the first one", async () => {
    // Real bug: finishing pg2 (the middle page) used to reopen pg1 --
    // "the first item of the filtered queue" isn't the same thing as
    // "the item that came after the one just finished."
    const pageFor = (id: string): ReviewPage => ({ ...PAGE, page_id: id, flags: [], lines: [{ n: 1, text: "x", new_paragraph: true, y: null }] });
    vi.mocked(api.reviewQueue).mockResolvedValue([
      { page_id: "pg1", open_flags: 0, model: "claude-sonnet-5-5" },
      { page_id: "pg2", open_flags: 0, model: "claude-sonnet-5-5" },
      { page_id: "pg3", open_flags: 0, model: "claude-sonnet-5-5" },
    ]);
    vi.mocked(api.getPage).mockImplementation((_projectId: string, pageId: string) => Promise.resolve(pageFor(pageId)));
    vi.mocked(api.updatePageText).mockResolvedValue(undefined);

    const user = userEvent.setup();
    renderReview();
    await screen.findByText("pg1"); // auto-opened as the queue's first page

    await user.click(screen.getByText("pg2"));
    await screen.findByText("x");
    await waitFor(() => expect(api.getPage).toHaveBeenCalledWith("p1", "pg2"));

    await user.click(await screen.findByRole("button", { name: /save/i }));

    await waitFor(() => expect(api.getPage).toHaveBeenCalledWith("p1", "pg3"));
  });

  it("surfaces a flag anchored to a line that doesn't exist on the page, and resolves it", async () => {
    // Real bug this guards against: a flag whose `line` matches nothing
    // in `lines` (e.g. the old date-header weekday check's line: 0
    // sentinel) used to never render anywhere, yet still counted as an
    // open flag blocking Save.
    const page: ReviewPage = {
      ...PAGE,
      flags: [
        {
          id: "orphan1",
          line: 0,
          text: "10/27/2008",
          alts: ["10/27/2000"],
          reason: "year digit uncertain",
          status: "open",
          kind: "uncertain",
          lang: null,
          bbox: null,
          bbox_approx: false,
        },
      ],
    };
    vi.mocked(api.reviewQueue).mockResolvedValue([{ page_id: "pg1", open_flags: 1, model: "claude-sonnet-5-5" }]);
    vi.mocked(api.getPage).mockResolvedValue(page);
    vi.mocked(api.resolveFlag).mockResolvedValue(undefined);

    const user = userEvent.setup();
    renderReview();
    await openQueuePage(/pg1/);

    const saveButton = await screen.findByRole("button", { name: /save/i });
    expect(saveButton).toBeDisabled();

    await user.click(await screen.findByText(/unanchored/i));
    await user.click(await screen.findByRole("button", { name: "Accept as-is" }));

    await waitFor(() => expect(api.resolveFlag).toHaveBeenCalledWith("p1", "pg1", "orphan1", { acceptAlt: undefined, customText: undefined }));
    expect(saveButton).not.toBeDisabled();
  });

  it("resolves a flag in the UI before its save to the backend has resolved", async () => {
    // The actual responsiveness bug: resolving used to wait on
    // resolveFlag's own round-trip before updating anything, so the
    // popover sat open and the old text stayed highlighted for a beat
    // after the human had already made their choice.
    vi.mocked(api.reviewQueue).mockResolvedValue([{ page_id: "pg1", open_flags: 1, model: "claude-sonnet-5-5" }]);
    vi.mocked(api.getPage).mockResolvedValue(PAGE);
    let resolveBackend!: () => void;
    vi.mocked(api.resolveFlag).mockReturnValue(new Promise((resolve) => (resolveBackend = () => resolve(undefined))));

    const user = userEvent.setup();
    renderReview();
    await openQueuePage(/pg1/);
    await user.click(await screen.findByText("wrld"));
    await user.click(await screen.findByRole("button", { name: "world" }));
    await user.click(screen.getByRole("button", { name: "Use this" }));

    // Applied locally already, with the backend call still in flight.
    expect(await screen.findByText("world")).toBeInTheDocument();
    expect(screen.queryByText("wrld")).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "world" })).not.toBeInTheDocument(); // popover closed

    resolveBackend();
    await waitFor(() => expect(api.resolveFlag).toHaveBeenCalled());
  });

  it("moves to the next queued page before the save to the backend has resolved", async () => {
    const page2: ReviewPage = { ...PAGE, page_id: "pg2", flags: [] };
    vi.mocked(api.reviewQueue).mockResolvedValue([
      { page_id: "pg1", open_flags: 0, model: "claude-sonnet-5-5" },
      { page_id: "pg2", open_flags: 0, model: "claude-sonnet-5-5" },
    ]);
    const page1: ReviewPage = { ...PAGE, flags: [] };
    vi.mocked(api.getPage).mockImplementation((_projectId, pageId) => Promise.resolve(pageId === "pg2" ? page2 : page1));
    let resolveBackend!: () => void;
    vi.mocked(api.updatePageText).mockReturnValue(new Promise((resolve) => (resolveBackend = () => resolve(undefined))));

    const user = userEvent.setup();
    renderReview();
    await openQueuePage(/pg1/);
    await waitFor(() => expect(api.getPage).toHaveBeenCalledWith("p1", "pg2")); // prefetched ahead of time

    await user.click(screen.getByRole("button", { name: /save/i }));

    // Already on the next page -- the PUT is still unresolved.
    await waitFor(() => expect(screen.getByText("second line")).toBeInTheDocument());
    expect(api.updatePageText).toHaveBeenCalledTimes(1);

    resolveBackend();
    await waitFor(() => expect(api.updatePageText).toHaveBeenCalled());
  });

  it("prefetches the next queued page's detail as soon as the current one loads", async () => {
    vi.mocked(api.reviewQueue).mockResolvedValue([
      { page_id: "pg1", open_flags: 0, model: "claude-sonnet-5-5" },
      { page_id: "pg2", open_flags: 0, model: "claude-sonnet-5-5" },
    ]);
    const page2: ReviewPage = { ...PAGE, page_id: "pg2" };
    vi.mocked(api.getPage).mockImplementation((_projectId, pageId) => Promise.resolve(pageId === "pg2" ? page2 : PAGE));

    renderReview();
    await openQueuePage(/pg1/);

    await waitFor(() => expect(api.getPage).toHaveBeenCalledWith("p1", "pg2"));
    // Not fetched twice just because something else re-rendered.
    expect(vi.mocked(api.getPage).mock.calls.filter(([, id]) => id === "pg2")).toHaveLength(1);
  });

  // --- Autosave ordering/failures and the review lease (audit 2026-12-15 #17).

  const conflict = (message: string) => Object.assign(new Error(message), { status: 409 });
  const QUEUE_ONE = [{ page_id: "pg1", open_flags: 0, model: "claude-sonnet-5-5" }];

  it("locks the page with a banner when a save bounces off someone else's reservation, without retrying", async () => {
    vi.mocked(api.reviewQueue).mockResolvedValue(QUEUE_ONE);
    vi.mocked(api.getPage).mockResolvedValue({ ...PAGE, flags: [] });
    vi.mocked(api.updatePageText).mockRejectedValue(
      conflict("This page is currently being reviewed by Mom -- your change wasn't saved.")
    );

    const user = userEvent.setup();
    renderReview();
    await user.click(await screen.findByText("second line"));
    const input = await screen.findByDisplayValue("second line");
    await user.clear(input);
    await user.type(input, "edited second line");
    await user.click(screen.getByText(/Hello/)); // blur: autosave

    const banner = await screen.findByTestId("lost-page-banner");
    expect(banner).toHaveTextContent("being reviewed by Mom");
    // Their unsaved edit stays visible (for "Copy my version"), but the
    // page is no longer clickable and can't be marked reviewed.
    expect(screen.getByText("edited second line")).toBeInTheDocument();
    expect(screen.getByTestId("page-content")).toHaveStyle({ pointerEvents: "none", opacity: "0.35", filter: "grayscale(1)" });
    expect(screen.getByRole("button", { name: /save & mark reviewed/i })).toBeDisabled();

    await new Promise((r) => setTimeout(r, 50));
    expect(api.updatePageText).toHaveBeenCalledTimes(1); // a 409 is not retried
  });

  it("locks the page when the periodic reservation refresh finds someone else holding it", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      vi.mocked(api.reviewQueue).mockResolvedValue(QUEUE_ONE);
      vi.mocked(api.getPage).mockResolvedValue({ ...PAGE, flags: [] });
      renderReview();
      await screen.findByText("second line");
      vi.mocked(api.acquirePageLease).mockRejectedValue(conflict("This page is already being reviewed by Mom."));

      fireEvent.mouseMove(window); // activity, so the refresh actually runs
      await vi.advanceTimersByTimeAsync(60_000);

      expect(await screen.findByTestId("lost-page-banner")).toHaveTextContent("already being reviewed by Mom");
    } finally {
      vi.useRealTimers();
    }
  });

  // A page the transcription found no writing on: a blank page, or one of
  // stamps -- or faint pencil it missed.
  const NO_WRITING: ReviewPage = { ...PAGE, lines: [], flags: [] };

  it("says so on a page with no writing found, and takes a line typed in there", async () => {
    vi.mocked(api.reviewQueue).mockResolvedValue(QUEUE_ONE);
    vi.mocked(api.getPage).mockResolvedValue(NO_WRITING);
    vi.mocked(api.updatePageText).mockResolvedValue(undefined);

    const user = userEvent.setup();
    renderReview();
    const note = await screen.findByTestId("empty-page-note");
    expect(note).toHaveTextContent("No writing found on this page");
    expect(note).toHaveTextContent("Check the picture on the left. If it's blank, click Save & mark reviewed.");
    expect(screen.getByRole("button", { name: "Save & mark reviewed" })).toBeEnabled();

    await user.click(within(note).getByRole("button", { name: "Type a line" }));
    expect(screen.queryByTestId("empty-page-note")).not.toBeInTheDocument();
    const box = document.activeElement as HTMLInputElement;
    expect(box).toHaveValue("");
    await user.type(box, "faint pencil words{Enter}");
    await waitFor(() =>
      expect(api.updatePageText).toHaveBeenLastCalledWith("p1", "pg1", [{ n: 1, text: "faint pencil words", new_paragraph: false }], false, "v1")
    );
    expect(screen.getByText("faint pencil words")).toBeInTheDocument();
  });

  it("shows no such note on a page with writing", async () => {
    vi.mocked(api.reviewQueue).mockResolvedValue(QUEUE_ONE);
    vi.mocked(api.getPage).mockResolvedValue(PAGE);
    renderReview();
    await screen.findByText("second line");
    expect(screen.queryByTestId("empty-page-note")).not.toBeInTheDocument();
  });

  it("can't type a line on a page with no writing that's read-only in this window", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      vi.mocked(api.reviewQueue).mockResolvedValue(QUEUE_ONE);
      vi.mocked(api.getPage).mockResolvedValue(NO_WRITING);
      renderReview();
      await screen.findByTestId("empty-page-note");
      vi.mocked(api.acquirePageLease).mockRejectedValue(conflict("This page is already being reviewed by Mom."));
      fireEvent.mouseMove(window); // activity, so the refresh actually runs
      await vi.advanceTimersByTimeAsync(60_000);
      await screen.findByTestId("lost-page-banner");
      expect(within(screen.getByTestId("empty-page-note")).getByRole("button", { name: "Type a line" })).toBeDisabled();
    } finally {
      vi.useRealTimers();
    }
  });

  it("inserts a line below the page's last line, offered on that line only", async () => {
    vi.mocked(api.reviewQueue).mockResolvedValue(QUEUE_ONE);
    vi.mocked(api.getPage).mockResolvedValue({ ...PAGE, flags: [] });
    vi.mocked(api.updatePageText).mockResolvedValue(undefined);

    const user = userEvent.setup();
    renderReview();
    await screen.findByText("second line");
    const below = screen.getAllByTitle(/Insert a line below this one/);
    expect(below).toHaveLength(1);
    expect(below[0].parentElement).toHaveTextContent("second line");
    await user.click(below[0]);
    const box = document.activeElement as HTMLInputElement;
    expect(box).toHaveValue("");
    await user.type(box, "faint words at the end{Enter}");

    await waitFor(() =>
      expect(api.updatePageText).toHaveBeenLastCalledWith(
        "p1",
        "pg1",
        [
          { n: 1, text: "Hello wrld", new_paragraph: true },
          { n: 2, text: "second line", new_paragraph: false },
          { n: 2.5, text: "faint words at the end", new_paragraph: false },
        ],
        false, "v1"
      )
    );
    // The new last line has it now, and the old one doesn't.
    const moved = screen.getAllByTitle(/Insert a line below this one/);
    expect(moved).toHaveLength(1);
    expect(moved[0].parentElement).toHaveTextContent("faint words at the end");
  });

  it("releases the page being left only after its last save has landed", async () => {
    vi.mocked(api.reviewQueue).mockResolvedValue([
      ...QUEUE_ONE,
      { page_id: "pg2", open_flags: 0, model: "claude-sonnet-5-5" },
    ]);
    vi.mocked(api.getPage).mockImplementation(async (_p, id) => ({ ...PAGE, page_id: id, flags: [] }));
    let finishSave: () => void = () => undefined;
    vi.mocked(api.updatePageText).mockReturnValue(new Promise((resolve) => (finishSave = () => resolve(undefined))));

    const user = userEvent.setup();
    renderReview();
    await user.click(await screen.findByText("second line"));
    const input = await screen.findByDisplayValue("second line");
    await user.type(input, "!");
    fireEvent.click(screen.getByText("pg2")); // switch pages mid-edit: autosaves pg1 first

    await waitFor(() => expect(api.acquirePageLease).toHaveBeenCalledWith("p1", "pg2", false));
    await waitFor(() => expect(api.getPage).toHaveBeenCalledWith("p1", "pg2"));
    expect(api.updatePageText).toHaveBeenCalledWith("p1", "pg1", expect.anything(), false, "v1");
    expect(api.releasePageLease).not.toHaveBeenCalledWith("p1", "pg1");

    finishSave();
    await waitFor(() => expect(api.releasePageLease).toHaveBeenCalledWith("p1", "pg1"));
  });

  it("after the idle timeout, releases the page and goes back to the projects page", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      vi.mocked(api.reviewQueue).mockResolvedValue(QUEUE_ONE);
      vi.mocked(api.getPage).mockResolvedValue({ ...PAGE, flags: [] });
      renderReview();
      await screen.findByText("second line");

      await vi.advanceTimersByTimeAsync(IDLE_RELEASE_MS + 20_000);

      expect(await screen.findByText("Projects home")).toBeInTheDocument();
      await waitFor(() => expect(api.releasePageLease).toHaveBeenCalledWith("p1", "pg1"));
    } finally {
      vi.useRealTimers();
    }
  });

  it("stays on the page instead if a save is still failing when the idle timeout hits", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      vi.mocked(api.reviewQueue).mockResolvedValue(QUEUE_ONE);
      vi.mocked(api.getPage).mockResolvedValue({ ...PAGE, flags: [] });
      vi.mocked(api.updatePageText).mockRejectedValue(new TypeError("Failed to fetch"));
      renderReview();
      fireEvent.click(await screen.findByText("second line"));
      fireEvent.change(await screen.findByDisplayValue("second line"), { target: { value: "unsaved words" } });

      await vi.advanceTimersByTimeAsync(IDLE_RELEASE_MS + 30_000);

      expect(screen.queryByText("Projects home")).not.toBeInTheDocument();
      expect(screen.getByTestId("save-status")).toHaveTextContent(/not saved, retrying/i);
      expect(api.updatePageText).toHaveBeenCalledWith(
        "p1",
        "pg1",
        expect.arrayContaining([expect.objectContaining({ text: "unsaved words" })]),
        false, "v1"
      );
      expect(api.releasePageLease).not.toHaveBeenCalledWith("p1", "pg1");
    } finally {
      vi.useRealTimers();
    }
  });

  it("stays on the lost-page banner if the idle exit's final save bounces off someone else's reservation", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      // Mom took the page meanwhile -- the queue's later refreshes say so.
      vi.mocked(api.reviewQueue)
        .mockResolvedValueOnce(QUEUE_ONE)
        .mockResolvedValue([{ ...QUEUE_ONE[0], leased_by: "mom", leased_by_name: "Mom" }]);
      vi.mocked(api.getPage).mockResolvedValue({ ...PAGE, flags: [] });
      vi.mocked(api.updatePageText).mockRejectedValue(
        conflict("This page is currently being reviewed by Mom -- your change wasn't saved.")
      );
      renderReview();
      fireEvent.click(await screen.findByText("second line"));
      fireEvent.change(await screen.findByDisplayValue("second line"), { target: { value: "half-typed words" } });

      await vi.advanceTimersByTimeAsync(IDLE_RELEASE_MS + 30_000);

      expect(screen.queryByText("Projects home")).not.toBeInTheDocument();
      expect(screen.queryByText("Page released")).not.toBeInTheDocument();
      expect(screen.getByTestId("lost-page-banner")).toHaveTextContent("being reviewed by Mom");
      expect(screen.getByText("half-typed words")).toBeInTheDocument(); // still there to copy
    } finally {
      vi.useRealTimers();
    }
  });

  // --- Per-window leases, cross-window messages and the text version
  // check. A real BroadcastChannel on the same name stands in for the
  // reviewer's other window (in the same browser).

  const conflictWithCode = (message: string, code: string) => Object.assign(new Error(message), { status: 409, code });
  type Msg = { type: string; pageId: string; from: string; to?: string; ok?: boolean };
  function otherWindow() {
    const channel = new BroadcastChannel("journal-review");
    const received: Msg[] = [];
    channel.onmessage = (e: MessageEvent) => received.push(e.data as Msg);
    return { channel, received, post: (msg: Omit<Msg, "from">) => channel.postMessage({ ...msg, from: "other-window" }) };
  }
  const QUEUE_TWO = [
    { page_id: "pg1", open_flags: 0, model: "claude-sonnet-5-5" },
    { page_id: "pg2", open_flags: 0, model: "claude-sonnet-5-5" },
  ];

  it("locks at once when the reviewer opens the same page in another window", async () => {
    const other = otherWindow();
    try {
      vi.mocked(api.reviewQueue).mockResolvedValue(QUEUE_ONE);
      vi.mocked(api.getPage).mockResolvedValue({ ...PAGE, flags: [] });
      renderReview();
      await screen.findByText("second line");
      expect(screen.getByTestId("page-content")).not.toHaveStyle({ opacity: "0.35" });

      other.post({ type: "taken", pageId: "pg1" });

      const banner = await screen.findByTestId("lost-page-banner");
      expect(banner).toHaveTextContent("This page is open in another window now");
      // Nothing here was unsaved, so there's nothing to copy.
      expect(banner).toHaveTextContent("Everything you changed here was saved first");
      expect(screen.queryByRole("button", { name: /copy my version/i })).not.toBeInTheDocument();
      expect(screen.getByTestId("page-content")).toHaveStyle({ pointerEvents: "none", opacity: "0.35", filter: "grayscale(1)" });
    } finally {
      other.channel.close();
    }
  });

  it("hands its page to another window that asks: saves the half-typed line, lets go, then locks", async () => {
    const other = otherWindow();
    try {
      vi.mocked(api.reviewQueue).mockResolvedValue(QUEUE_ONE);
      vi.mocked(api.getPage).mockResolvedValue({ ...PAGE, flags: [] });
      vi.mocked(api.updatePageText).mockResolvedValue({ ok: true, text_version: "v2" });
      renderReview();
      fireEvent.click(await screen.findByText("second line"));
      fireEvent.change(await screen.findByDisplayValue("second line"), { target: { value: "half-typed" } });

      other.post({ type: "handoff-request", pageId: "pg1" });

      await waitFor(() => expect(other.received.some((m) => m.type === "handoff-done")).toBe(true));
      const done = other.received.find((m) => m.type === "handoff-done")!;
      expect(done).toMatchObject({ pageId: "pg1", to: "other-window", ok: true });
      expect(other.received.findIndex((m) => m.type === "handoff-ack")).toBeLessThan(other.received.indexOf(done));
      expect(api.updatePageText).toHaveBeenCalledWith(
        "p1",
        "pg1",
        expect.arrayContaining([expect.objectContaining({ text: "half-typed" })]),
        false,
        "v1"
      );
      expect(api.releasePageLease).toHaveBeenCalledWith("p1", "pg1");
      expect(screen.getByTestId("lost-page-banner")).toHaveTextContent("Everything you changed here was saved first");
      expect(screen.queryByRole("button", { name: /copy my version/i })).not.toBeInTheDocument();
    } finally {
      other.channel.close();
    }
  });

  it("clicking a page open in the reviewer's other window asks that window for it, then takes it over", async () => {
    const other = otherWindow();
    other.channel.onmessage = (e: MessageEvent) => {
      const m = e.data as Msg;
      if (m.type === "handoff-request" && m.pageId === "pg2") {
        other.post({ type: "handoff-ack", pageId: "pg2", to: m.from });
        other.post({ type: "handoff-done", pageId: "pg2", to: m.from, ok: true });
      }
    };
    try {
      vi.mocked(api.reviewQueue).mockResolvedValue([
        QUEUE_TWO[0],
        { ...QUEUE_TWO[1], leased_by: "me", leased_by_name: "Me", leased_here: false },
      ]);
      vi.mocked(api.getPage).mockImplementation(async (_p, id) => ({ ...PAGE, page_id: id, flags: [] }));
      vi.mocked(api.acquirePageLease).mockImplementation(async (_p, id, takeOver) => {
        if (id === "pg2" && !takeOver) throw conflictWithCode("You have this page open in another window.", "lease_held_by_you");
        return { ok: true };
      });
      renderReview();
      await waitFor(() => expect(api.getPage).toHaveBeenCalledWith("p1", "pg1")); // auto-open skipped pg2
      expect(await screen.findByText("Open in your other window")).toBeInTheDocument();

      fireEvent.click(screen.getByText("pg2"));

      await waitFor(() => expect(api.acquirePageLease).toHaveBeenCalledWith("p1", "pg2", true));
      await waitFor(() => expect(api.getPage).toHaveBeenCalledWith("p1", "pg2"));
    } finally {
      other.channel.close();
    }
  });

  it("takes the page over directly when no window in this browser answers (another device, or a closed window)", async () => {
    vi.mocked(api.reviewQueue).mockResolvedValue([
      QUEUE_TWO[0],
      { ...QUEUE_TWO[1], leased_by: "me", leased_by_name: "Me", leased_here: false },
    ]);
    vi.mocked(api.getPage).mockImplementation(async (_p, id) => ({ ...PAGE, page_id: id, flags: [] }));
    vi.mocked(api.acquirePageLease).mockImplementation(async (_p, id, takeOver) => {
      if (id === "pg2" && !takeOver) throw conflictWithCode("You have this page open in another window.", "lease_held_by_you");
      return { ok: true };
    });
    renderReview();
    fireEvent.click(await screen.findByText("Open in your other window"));

    await waitFor(() => expect(api.acquirePageLease).toHaveBeenCalledWith("p1", "pg2", true), { timeout: 2000 });
    await waitFor(() => expect(api.getPage).toHaveBeenCalledWith("p1", "pg2"));
  });

  it("drops a page reviewed in another window from the queue straight away", async () => {
    const other = otherWindow();
    try {
      vi.mocked(api.reviewQueue).mockResolvedValue(QUEUE_TWO);
      vi.mocked(api.getPage).mockImplementation(async (_p, id) => ({ ...PAGE, page_id: id, flags: [] }));
      renderReview();
      const rail = await screen.findByTestId("queue-rail");
      await within(rail).findByText("pg2");

      other.post({ type: "reviewed", pageId: "pg2" });

      await waitFor(() => expect(within(rail).queryByText("pg2")).not.toBeInTheDocument());
    } finally {
      other.channel.close();
    }
  });

  it("skips (and drops) a queued page that was already marked reviewed elsewhere", async () => {
    vi.mocked(api.reviewQueue).mockResolvedValue(QUEUE_TWO);
    vi.mocked(api.getPage).mockImplementation(async (_p, id) => ({ ...PAGE, page_id: id, flags: [] }));
    vi.mocked(api.acquirePageLease).mockImplementation(async (_p, id) => {
      if (id === "pg1") throw conflictWithCode("This page was already marked reviewed.", "not_awaiting_review");
      return { ok: true };
    });
    // The server offered pg1 just before it was reviewed; with it refused,
    // pg2; and after pg2, nothing (pg1 is out of its queue now).
    vi.mocked(api.reviewNext).mockImplementation(async (_p, after, skip = []) =>
      after === "pg2" ? { page_id: null } : { page_id: skip.includes("pg1") ? "pg2" : "pg1", reason: "next" }
    );
    renderReview();

    await waitFor(() => expect(api.getPage).toHaveBeenCalledWith("p1", "pg2"));
    expect(api.getPage).not.toHaveBeenCalledWith("p1", "pg1");
    await waitFor(() => expect(within(screen.getByTestId("queue-rail")).queryByText("pg1")).not.toBeInTheDocument());
  });

  it("locks a page whose save was refused as stale, and Reload brings in the latest text", async () => {
    vi.mocked(api.reviewQueue).mockResolvedValue(QUEUE_ONE);
    vi.mocked(api.getPage).mockResolvedValueOnce({ ...PAGE, flags: [] }).mockResolvedValueOnce({
      ...PAGE,
      flags: [],
      text_version: "v7",
      lines: [{ n: 1, text: "someone else's fix", new_paragraph: true, y: null }],
    });
    vi.mocked(api.updatePageText).mockRejectedValue(
      conflictWithCode("This page was changed somewhere else since you opened it -- your change wasn't saved.", "stale")
    );
    const user = userEvent.setup();
    renderReview();
    await user.click(await screen.findByText("second line"));
    await user.type(await screen.findByDisplayValue("second line"), "!");
    await user.click(screen.getByText(/Hello/)); // blur: autosave

    const banner = await screen.findByTestId("lost-page-banner");
    expect(banner).toHaveTextContent("This page was changed somewhere else");
    await user.click(within(banner).getByRole("button", { name: /reload page/i }));

    expect(await screen.findByText("someone else's fix")).toBeInTheDocument();
    expect(screen.queryByTestId("lost-page-banner")).not.toBeInTheDocument();
  });

  it("re-checks the page when the window comes back to the front, and locks it if the text changed meanwhile", async () => {
    vi.mocked(api.reviewQueue).mockResolvedValue(QUEUE_ONE);
    vi.mocked(api.getPage).mockResolvedValue({ ...PAGE, flags: [] });
    vi.mocked(api.acquirePageLease).mockResolvedValue({ ok: true, text_version: "v1" });
    renderReview();
    await screen.findByText("second line");

    vi.mocked(api.acquirePageLease).mockResolvedValue({ ok: true, text_version: "v2" });
    fireEvent.focus(window);

    expect(await screen.findByTestId("lost-page-banner")).toHaveTextContent("This page was changed somewhere else");
  });

  it("doesn't open a prefetched copy of the next page that's older than its current text", async () => {
    vi.mocked(api.reviewQueue).mockResolvedValue(QUEUE_TWO);
    vi.mocked(api.getPage).mockImplementation(async (_p, id) =>
      id === "pg2" && vi.mocked(api.getPage).mock.calls.filter(([, i]) => i === "pg2").length === 1
        ? { ...PAGE, page_id: "pg2", flags: [], text_version: "old", lines: [{ n: 1, text: "prefetched text", new_paragraph: true, y: null }] }
        : { ...PAGE, page_id: id, flags: [], text_version: id === "pg2" ? "new" : "v1", lines: [{ n: 1, text: `${id} current text`, new_paragraph: true, y: null }] }
    );
    vi.mocked(api.acquirePageLease).mockImplementation(async (_p, id) => ({ ok: true, text_version: id === "pg2" ? "new" : "v1" }));
    renderReview();
    await screen.findByText("pg1 current text");
    await waitFor(() => expect(api.getPage).toHaveBeenCalledWith("p1", "pg2")); // the prefetch

    fireEvent.click(screen.getByRole("button", { name: /save & mark reviewed/i }));

    expect(await screen.findByText("pg2 current text")).toBeInTheDocument();
    expect(screen.queryByText("prefetched text")).not.toBeInTheDocument();
  });

  it("tells the reviewer's other windows when it marks a page reviewed", async () => {
    const other = otherWindow();
    try {
      vi.mocked(api.reviewQueue).mockResolvedValue(QUEUE_TWO);
      vi.mocked(api.getPage).mockImplementation(async (_p, id) => ({ ...PAGE, page_id: id, flags: [] }));
      renderReview();
      await screen.findByText("second line");

      fireEvent.click(screen.getByRole("button", { name: /save & mark reviewed/i }));

      await waitFor(() => expect(other.received).toContainEqual(expect.objectContaining({ type: "reviewed", pageId: "pg1" })));
    } finally {
      other.channel.close();
    }
  });

  // --- Taking a lost page back once it's free again.

  const UPDATED_PAGE: ReviewPage = {
    ...PAGE,
    flags: [],
    text_version: "v2",
    lines: [{ n: 1, text: "edited in the other window", new_paragraph: true, y: null }],
  };

  it("takes the page back, with the latest text, when the other window lets it go", async () => {
    const other = otherWindow();
    try {
      vi.mocked(api.reviewQueue).mockResolvedValue(QUEUE_ONE);
      vi.mocked(api.getPage).mockResolvedValueOnce({ ...PAGE, flags: [] }).mockResolvedValue(UPDATED_PAGE);
      renderReview();
      await screen.findByText("second line");
      other.post({ type: "taken", pageId: "pg1" });
      await screen.findByTestId("lost-page-banner");

      other.post({ type: "released", pageId: "pg1" });

      expect(await screen.findByText("edited in the other window")).toBeInTheDocument();
      expect(screen.queryByTestId("lost-page-banner")).not.toBeInTheDocument();
      expect(screen.getByTestId("page-content")).not.toHaveStyle({ opacity: "0.35" });
      expect(vi.mocked(api.acquirePageLease).mock.calls.filter(([, id]) => id === "pg1").length).toBe(2);
      await waitFor(() => expect(other.received).toContainEqual(expect.objectContaining({ type: "taken", pageId: "pg1" })));
    } finally {
      other.channel.close();
    }
  });

  it("doesn't replace unsaved text on its own when the page frees up: offers Reload and continue", async () => {
    const other = otherWindow();
    try {
      vi.mocked(api.reviewQueue).mockResolvedValue(QUEUE_ONE);
      vi.mocked(api.getPage).mockResolvedValueOnce({ ...PAGE, flags: [] }).mockResolvedValue(UPDATED_PAGE);
      vi.mocked(api.updatePageText).mockRejectedValue(
        conflictWithCode("You've opened this page in another window -- your change wasn't saved here.", "lease_held_by_you")
      );
      const user = userEvent.setup();
      renderReview();
      await user.click(await screen.findByText("second line"));
      await user.type(await screen.findByDisplayValue("second line"), " (unsaved)");
      await user.click(screen.getByText(/Hello/)); // blur: the save is refused
      await screen.findByTestId("lost-page-banner");

      other.post({ type: "released", pageId: "pg1" });

      const banner = screen.getByTestId("lost-page-banner");
      await waitFor(() => expect(banner).toHaveTextContent("It's free again now"));
      expect(screen.getByText("second line (unsaved)")).toBeInTheDocument(); // still there to copy
      expect(api.getPage).toHaveBeenCalledTimes(1);

      await user.click(within(banner).getByRole("button", { name: /reload and continue/i }));
      expect(await screen.findByText("edited in the other window")).toBeInTheDocument();
      expect(screen.queryByTestId("lost-page-banner")).not.toBeInTheDocument();
    } finally {
      other.channel.close();
    }
  });

  it("says so, and stays put, when the other window marked the page reviewed instead", async () => {
    const other = otherWindow();
    try {
      vi.mocked(api.reviewQueue).mockResolvedValue(QUEUE_ONE);
      vi.mocked(api.getPage).mockResolvedValue({ ...PAGE, flags: [] });
      renderReview();
      await screen.findByText("second line");
      other.post({ type: "taken", pageId: "pg1" });
      await screen.findByTestId("lost-page-banner");

      other.post({ type: "reviewed", pageId: "pg1" });
      other.post({ type: "released", pageId: "pg1" });

      await waitFor(() => expect(screen.getByTestId("lost-page-banner")).toHaveTextContent("This page was marked reviewed elsewhere"));
      await new Promise((r) => setTimeout(r, 500));
      expect(api.getPage).toHaveBeenCalledTimes(1);
    } finally {
      other.channel.close();
    }
  });

  it("takes the page back when its queue refresh shows it free (a window on another browser or device let go)", async () => {
    vi.mocked(api.reviewQueue).mockResolvedValue(QUEUE_ONE);
    vi.mocked(api.getPage).mockResolvedValueOnce({ ...PAGE, flags: [] }).mockResolvedValue(UPDATED_PAGE);
    renderReview();
    await screen.findByText("second line");
    // The other device took it: this window finds out on its lease refresh.
    vi.mocked(api.acquirePageLease).mockRejectedValueOnce(conflictWithCode("You have this page open in another window.", "lease_held_by_you"));
    fireEvent.focus(window);
    await screen.findByTestId("lost-page-banner");

    // Later, back to this window: the queue shows the page free again.
    vi.mocked(api.reviewQueue).mockResolvedValue([{ ...QUEUE_ONE[0], leased_by: null }]);
    await new Promise((r) => setTimeout(r, 2_100)); // past the return-check debounce
    fireEvent.focus(window);

    expect(await screen.findByText("edited in the other window")).toBeInTheDocument();
    expect(screen.queryByTestId("lost-page-banner")).not.toBeInTheDocument();
  });

  it("fetches the queue again every 30 s while the window is in view, never while it's hidden, and at once on coming back", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      vi.mocked(api.reviewQueue).mockResolvedValue(QUEUE_ONE);
      vi.mocked(api.getPage).mockResolvedValue({ ...PAGE, flags: [] });
      renderReview();
      await screen.findByText("second line");
      const fetches = () => vi.mocked(api.reviewQueue).mock.calls.length;
      const start = fetches();

      await vi.advanceTimersByTimeAsync(QUEUE_REFRESH_MS);
      expect(fetches()).toBe(start + 1);

      setVisibility("hidden");
      await vi.advanceTimersByTimeAsync(3 * QUEUE_REFRESH_MS);
      expect(fetches()).toBe(start + 1);

      setVisibility("visible");
      expect(fetches()).toBe(start + 2);
      await vi.advanceTimersByTimeAsync(QUEUE_REFRESH_MS);
      expect(fetches()).toBe(start + 3);
    } finally {
      showAgain();
      vi.useRealTimers();
    }
  });

  it("leaves room under the page for the save bar, so the page's end scrolls clear of it, however tall the bar gets", async () => {
    // jsdom lays nothing out: the bar is as tall as this says, and resizes
    // when told to.
    let barHeight = 48;
    const offsetHeight = vi.spyOn(HTMLElement.prototype, "offsetHeight", "get").mockImplementation(function (this: HTMLElement) {
      return this.dataset.testid === "save-bar" ? barHeight : 0;
    });
    const watching: { el: Element; resized: ResizeObserverCallback }[] = [];
    vi.stubGlobal(
      "ResizeObserver",
      class {
        constructor(private resized: ResizeObserverCallback) {}
        observe(el: Element) {
          watching.push({ el, resized: this.resized });
        }
        unobserve() {}
        disconnect() {}
      }
    );
    try {
      vi.mocked(api.reviewQueue).mockResolvedValue(QUEUE_ONE);
      vi.mocked(api.getPage).mockResolvedValue({ ...PAGE, flags: [] });
      renderReview();
      await screen.findByText("second line");
      const column = screen.getByTestId("page-column");
      expect(column.style.paddingBottom).toBe(`${48 + SAVE_BAR_INSET}px`);

      // A failed save's message wraps onto more lines.
      barHeight = 88;
      const bar = screen.getByTestId("save-bar");
      act(() => watching.filter((w) => w.el === bar).forEach((w) => w.resized([], {} as ResizeObserver)));
      expect(column.style.paddingBottom).toBe(`${88 + SAVE_BAR_INSET}px`);
      // On the page's own background, so lines passing under it are hidden, not mixed in.
      expect(bar.style.background).toBe("var(--mantine-color-body)");
    } finally {
      offsetHeight.mockRestore();
      vi.unstubAllGlobals();
    }
  });

  it("tells the reviewer's other windows when it lets a page go", async () => {
    const other = otherWindow();
    try {
      vi.mocked(api.reviewQueue).mockResolvedValue(QUEUE_TWO);
      vi.mocked(api.getPage).mockImplementation(async (_p, id) => ({ ...PAGE, page_id: id, flags: [] }));
      renderReview();
      await screen.findByText("second line");

      fireEvent.click(screen.getByText("pg2"));

      await waitFor(() => expect(other.received).toContainEqual(expect.objectContaining({ type: "released", pageId: "pg1" })));
    } finally {
      other.channel.close();
    }
  });

  it("releases the page it leaves even with no save pending", async () => {
    vi.mocked(api.reviewQueue).mockResolvedValue(QUEUE_TWO);
    vi.mocked(api.getPage).mockImplementation(async (_p, id) => ({ ...PAGE, page_id: id, flags: [] }));
    renderReview();
    await screen.findByText("second line");

    fireEvent.click(screen.getByText("pg2"));

    await waitFor(() => expect(api.releasePageLease).toHaveBeenCalledWith("p1", "pg1"));
    expect(api.releasePageLease).not.toHaveBeenCalledWith("p1", "pg2");
  });

  it("releases the last page in the queue once it's marked reviewed", async () => {
    vi.mocked(api.reviewQueue).mockResolvedValue(QUEUE_ONE);
    vi.mocked(api.getPage).mockResolvedValue({ ...PAGE, flags: [] });
    vi.mocked(api.updatePageText).mockResolvedValue({ ok: true, text_version: "v2" });
    renderReview();
    await screen.findByText("second line");

    fireEvent.click(screen.getByRole("button", { name: /save & mark reviewed/i }));

    await waitFor(() => expect(api.releasePageLease).toHaveBeenCalledWith("p1", "pg1"));
  });

  // --- The flag popover: edit box starts as the line's text, alternatives
  // fill it, "A" accepts as-is, language tags can be removed, and a kept
  // crossed-out word stops looking crossed out.

  const flag = (over: Partial<ReviewFlag>): ReviewFlag => ({
    id: "f1",
    line: 1,
    text: "wrld",
    alts: [],
    reason: "unclear",
    status: "open",
    kind: "uncertain",
    lang: null,
    bbox: null,
    bbox_approx: false,
    ...over,
  });
  const pageWith = (text: string, flags: ReviewFlag[]): ReviewPage => ({
    ...PAGE,
    lines: [{ n: 1, text, new_paragraph: true, y: null }],
    flags,
  });

  it("starts the edit box as what's actually in the line, even when the flag's own reading differs", async () => {
    vi.mocked(api.reviewQueue).mockResolvedValue(QUEUE_ONE);
    vi.mocked(api.getPage).mockResolvedValue(pageWith("Hello world", [flag({ text: "wrold", alts: ["world"] })]));
    vi.mocked(api.resolveFlag).mockResolvedValue(undefined);
    const user = userEvent.setup();
    renderReview();

    await user.click(await screen.findByText("world"));

    expect(await screen.findByDisplayValue("world")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Accept as-is" }));
    await waitFor(() => expect(api.resolveFlag).toHaveBeenCalledWith("p1", "pg1", "f1", { acceptAlt: undefined, customText: undefined }));
  });

  it("accepts as-is with the A key, but not while typing in the edit box", async () => {
    vi.mocked(api.reviewQueue).mockResolvedValue(QUEUE_ONE);
    vi.mocked(api.getPage).mockResolvedValue(pageWith("Hello wrld", [flag({ alts: ["world"] })]));
    vi.mocked(api.resolveFlag).mockResolvedValue(undefined);
    const user = userEvent.setup();
    renderReview();

    await user.click(await screen.findByText("wrld"));
    await user.click(await screen.findByRole("button", { name: "world" })); // fills and focuses the box
    await user.keyboard("a");
    expect(screen.getByDisplayValue("worlda")).toBeInTheDocument();
    expect(api.resolveFlag).not.toHaveBeenCalled();

    await user.click(screen.getByText(/Press/)); // out of the box
    await user.keyboard("a");
    await waitFor(() => expect(api.resolveFlag).toHaveBeenCalledWith("p1", "pg1", "f1", { acceptAlt: undefined, customText: undefined }));
    expect(screen.getByText("wrld")).toBeInTheDocument(); // as-is: unchanged
  });

  it("removes a wrong language tag", async () => {
    vi.mocked(api.reviewQueue).mockResolvedValue(QUEUE_ONE);
    vi.mocked(api.getPage).mockResolvedValue(
      pageWith("we spoke Portuguese", [
        flag({ text: "Portuguese", kind: "non_english", lang: "pt", status: "accepted", reason: "detected as non-English (pt)" }),
      ])
    );
    vi.mocked(api.resolveFlag).mockResolvedValue(undefined);
    const user = userEvent.setup();
    renderReview();

    await user.click(await screen.findByText("Portuguese"));
    await user.click(await screen.findByRole("button", { name: "Remove tag" }));

    await waitFor(() =>
      expect(api.resolveFlag).toHaveBeenCalledWith("p1", "pg1", "f1", {
        acceptAlt: undefined,
        customText: undefined,
        lang: undefined,
        clearLang: true,
      })
    );
    await user.click(within(screen.getByTestId("review-lines")).getByText("Portuguese"));
    expect(await screen.findByText("Detected as non-English (tag removed)")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Remove tag" })).not.toBeInTheDocument();
  });

  it("draws a crossed-out word crossed out only until it's decided", async () => {
    vi.mocked(api.reviewQueue).mockResolvedValue(QUEUE_ONE);
    vi.mocked(api.getPage).mockResolvedValue(
      pageWith("one that missionaries two maybe", [
        flag({ id: "kept", text: "that missionaries", kind: "struck", status: "edited" }),
        flag({ id: "open", text: "maybe", kind: "struck", status: "open" }),
      ])
    );
    renderReview();

    expect((await screen.findByText("maybe")).getAttribute("style")).toContain("line-through");
    expect(screen.getByText("that missionaries").getAttribute("style")).not.toContain("line-through");
  });

  it("shows a flag it can't find in the line only while it's still undecided", async () => {
    vi.mocked(api.reviewQueue).mockResolvedValue(QUEUE_ONE);
    vi.mocked(api.getPage).mockResolvedValue(
      pageWith("", [
        flag({ id: "done", text: "bad. [a note typed into the flag]", status: "edited" }),
        flag({ id: "open", text: "illegible", status: "open" }),
      ])
    );
    renderReview();

    expect(await screen.findByText(/illegible/)).toBeInTheDocument();
    expect(screen.queryByText(/a note typed into the flag/)).not.toBeInTheDocument();
  });

  it("offers only Accept as-is for a flag it can't find in the line, since a replacement would have nowhere to go", async () => {
    vi.mocked(api.reviewQueue).mockResolvedValue(QUEUE_ONE);
    vi.mocked(api.getPage).mockResolvedValue(pageWith("something else entirely", [flag({ text: "illegible", alts: ["eligible"] })]));
    vi.mocked(api.resolveFlag).mockResolvedValue(undefined);
    const user = userEvent.setup();
    renderReview();

    await user.click(await screen.findByText(/illegible/));

    expect(await screen.findByText(/isn't in the line as written any more/)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "eligible" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Use this" })).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Accept as-is" }));
    await waitFor(() => expect(api.resolveFlag).toHaveBeenCalledWith("p1", "pg1", "f1", { acceptAlt: undefined, customText: undefined }));
  });

  it("saves the line as soon as a flag's replacement changes it", async () => {
    vi.mocked(api.reviewQueue).mockResolvedValue(QUEUE_ONE);
    vi.mocked(api.getPage).mockResolvedValue(pageWith("Hello wrld", [flag({ alts: ["world"] })]));
    vi.mocked(api.resolveFlag).mockResolvedValue(undefined);
    const user = userEvent.setup();
    renderReview();

    await user.click(await screen.findByText("wrld"));
    await user.click(await screen.findByRole("button", { name: "world" }));
    await user.click(screen.getByRole("button", { name: "Use this" }));

    await waitFor(() =>
      expect(api.updatePageText).toHaveBeenCalledWith("p1", "pg1", [{ n: 1, text: "Hello world", new_paragraph: true }], false, "v1")
    );
  });

  it("doesn't open a prefetched copy whose flags were resolved elsewhere since, even with the same text", async () => {
    vi.mocked(api.reviewQueue).mockResolvedValue(QUEUE_TWO);
    const prefetchedPg2 = { ...PAGE, page_id: "pg2", text_version: "same", review_version: "before" };
    const currentPg2 = {
      ...prefetchedPg2,
      review_version: "after",
      flags: [{ ...PAGE.flags[0], status: "edited" as const }],
    };
    vi.mocked(api.getPage).mockImplementation(async (_p, id) => {
      if (id === "pg1") return { ...PAGE, flags: [] };
      return vi.mocked(api.getPage).mock.calls.filter(([, i]) => i === "pg2").length === 1 ? prefetchedPg2 : currentPg2;
    });
    vi.mocked(api.acquirePageLease).mockImplementation(async (_p, id) =>
      id === "pg2" ? { ok: true, text_version: "same", review_version: "after" } : { ok: true }
    );
    renderReview();
    await screen.findByText("second line");
    await waitFor(() => expect(api.getPage).toHaveBeenCalledWith("p1", "pg2")); // the prefetch

    fireEvent.click(screen.getByRole("button", { name: /save & mark reviewed/i }));

    // Fetched again rather than shown from the prefetch, so the flag
    // shows as already resolved.
    await waitFor(() => expect(vi.mocked(api.getPage).mock.calls.filter(([, i]) => i === "pg2")).toHaveLength(2));
  });

  it("grays out by itself within seconds when its page is taken elsewhere, even with nobody touching it", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      vi.mocked(api.reviewQueue).mockResolvedValue(QUEUE_ONE);
      vi.mocked(api.getPage).mockResolvedValue({ ...PAGE, flags: [] });
      renderReview();
      await screen.findByText("second line");
      // Taken on another device: no message reaches this window.
      vi.mocked(api.acquirePageLease).mockRejectedValue(
        conflictWithCode("You have this page open in another window.", "lease_held_by_you")
      );

      await vi.advanceTimersByTimeAsync(15_000); // no mouse/keyboard activity at all

      expect(await screen.findByTestId("lost-page-banner")).toHaveTextContent("This page is open in another window now");
    } finally {
      vi.useRealTimers();
    }
  });
});

describe("TranscriptionReview with a missing original", () => {
  beforeEach(() => {
    vi.mocked(api.me).mockResolvedValue({ id: "me", auth_subject: "me", display_name: "Me", is_admin: false, timezone: "UTC" });
    vi.mocked(api.acquirePageLease).mockResolvedValue({ ok: true });
    vi.mocked(api.releasePageLease).mockResolvedValue({ ok: true });
    vi.mocked(api.releasePageLeaseBeacon).mockReturnValue(undefined);
    vi.mocked(api.reviewQueue).mockResolvedValue([{ page_id: "pg1", open_flags: 1, model: "claude-sonnet-5-5" }]);
  });

  it("says plainly that the page's original is missing, with the worker's note", async () => {
    vi.mocked(api.getPage).mockResolvedValue({
      ...PAGE,
      scan_filename: "fifth0001.jpg",
      original_problem: "missing",
      original_problem_note: "The file isn't there. Couldn't re-download it from Drive (404).",
    });
    renderReview();
    await openQueuePage(/pg1/);

    expect(await screen.findByText("This page's original scan is missing")).toBeInTheDocument();
    expect(screen.getByText(/fifth0001.jpg isn't in the originals folder\. The file isn't there\. Couldn't re-download/)).toBeInTheDocument();
  });

  it("says so when the picture fails to load, instead of a silently broken image", async () => {
    vi.mocked(api.getPage).mockResolvedValue({ ...PAGE, scan_filename: "fifth0001.jpg" });
    renderReview();
    await openQueuePage(/pg1/);
    await screen.findByText("second line");
    expect(screen.queryByText("Couldn't load this page's picture")).not.toBeInTheDocument();

    fireEvent.error(screen.getByAltText("scan"));

    expect(await screen.findByText("Couldn't load this page's picture")).toBeInTheDocument();
  });
});

describe("TranscriptionReview: which page comes next", () => {
  // Three waiting pages; the server (api.reviewNext) decides which one each
  // move goes to (app/services/review_order.py, tested in the backend).
  const QUEUE = [
    { page_id: "pg1", open_flags: 0, model: "claude-sonnet-5-5", notebook_label: "Journal 2", seq: 6 },
    { page_id: "pg2", open_flags: 0, model: "claude-sonnet-5-5", notebook_label: "Journal 2", seq: 7 },
    { page_id: "pg3", open_flags: 0, model: "claude-sonnet-5-5", notebook_label: "Journal 5", seq: 120 },
  ];
  const placeOf = (id: string) => QUEUE.find((item) => item.page_id === id)!;
  const pageFor = (id: string): ReviewPage => ({
    ...PAGE,
    page_id: id,
    flags: [],
    lines: [{ n: 1, text: `words on ${id}`, new_paragraph: true, y: null }],
    notebook_label: placeOf(id).notebook_label,
    seq: placeOf(id).seq,
  });
  const answer = (id: string | null, reason: "next" | "caught_up" | "spread" = "next") =>
    id ? { page_id: id, notebook_label: placeOf(id).notebook_label, seq: placeOf(id).seq, reason } : { page_id: null };
  const refusal = (message: string, code: string) => Object.assign(new Error(message), { status: 409, code });
  let shown: MockInstance<typeof notifications.show>;

  beforeEach(() => {
    vi.mocked(api.me).mockResolvedValue({ id: "me", auth_subject: "me", display_name: "Me", is_admin: false, timezone: "UTC" });
    vi.mocked(api.acquirePageLease).mockReset();
    vi.mocked(api.acquirePageLease).mockResolvedValue({ ok: true });
    vi.mocked(api.releasePageLease).mockResolvedValue({ ok: true });
    vi.mocked(api.releasePageLeaseBeacon).mockReturnValue(undefined);
    vi.mocked(api.updatePageText).mockReset();
    vi.mocked(api.updatePageText).mockResolvedValue({ ok: true });
    vi.mocked(api.pageNeighbors).mockResolvedValue({ previous: null, next: null });
    vi.mocked(api.listPictures).mockResolvedValue([]);
    vi.mocked(api.reviewQueue).mockResolvedValue(QUEUE);
    vi.mocked(api.getPage).mockReset();
    vi.mocked(api.getPage).mockImplementation(async (_p, id) => pageFor(id));
    shown = vi.spyOn(notifications, "show");
  });
  afterEach(() => shown.mockRestore());

  const saveButton = () => screen.findByRole("button", { name: /save & mark reviewed/i });

  it("opens the page the server picks first, not the top of the queue, and says which it is", async () => {
    vi.mocked(api.reviewNext).mockImplementation(async (_p, after) => answer(after === null ? "pg2" : null));
    renderReview();

    expect(await screen.findByText("words on pg2")).toBeInTheDocument();
    expect(api.reviewNext).toHaveBeenCalledWith("p1", null, []);
    expect(api.acquirePageLease).not.toHaveBeenCalledWith("p1", "pg1", false);
    expect(screen.getByTestId("page-place")).toHaveTextContent("Journal 2 · page 8");
  });

  it("asks where to go next as soon as a page opens, fetches that page ahead, and goes there on Save", async () => {
    vi.mocked(api.reviewNext).mockImplementation(async (_p, after) => answer(after === null ? "pg1" : after === "pg1" ? "pg3" : null));
    // Unchanged since it was fetched ahead, so that copy is what's shown.
    vi.mocked(api.acquirePageLease).mockResolvedValue({ ok: true, text_version: "v1" });
    const user = userEvent.setup();
    renderReview();
    await screen.findByText("words on pg1");
    await waitFor(() => expect(api.getPage).toHaveBeenCalledWith("p1", "pg3"));
    expect(api.reviewNext).toHaveBeenCalledWith("p1", "pg1");

    await user.click(await saveButton());

    expect(await screen.findByText("words on pg3")).toBeInTheDocument();
    // Save used the answer from when pg1 opened, and the copy fetched then.
    expect(vi.mocked(api.reviewNext).mock.calls.filter(([, after]) => after === "pg1")).toHaveLength(1);
    expect(vi.mocked(api.getPage).mock.calls.filter(([, id]) => id === "pg3")).toHaveLength(1);
    expect(screen.getByTestId("page-place")).toHaveTextContent("Journal 5 · page 121");
  });

  it("asks again, past it, when someone took the page it was going to, without a warning", async () => {
    vi.mocked(api.reviewNext).mockImplementation(async (_p, after, skip = []) =>
      answer(after === null ? "pg1" : after === "pg1" ? (skip.includes("pg2") ? "pg3" : "pg2") : null)
    );
    vi.mocked(api.acquirePageLease).mockImplementation(async (_p, id) => {
      if (id === "pg2") throw refusal("This page is already being reviewed by Alex.", "lease_held");
      return { ok: true };
    });
    const user = userEvent.setup();
    renderReview();
    await screen.findByText("words on pg1");
    await user.click(await saveButton());

    expect(await screen.findByText("words on pg3")).toBeInTheDocument();
    expect(api.reviewNext).toHaveBeenCalledWith("p1", "pg1", ["pg2"]);
    expect(shown).not.toHaveBeenCalledWith(expect.objectContaining({ color: "orange" }));
  });

  it("stops asking after a few refusals in a row, and says so", async () => {
    let offered = 0;
    vi.mocked(api.reviewNext).mockImplementation(async (_p, after) => (after === null ? { page_id: `taken${offered++}` } : { page_id: null }));
    vi.mocked(api.acquirePageLease).mockRejectedValue(refusal("This page is already being reviewed by Alex.", "lease_held"));
    renderReview();

    await waitFor(() => expect(shown).toHaveBeenCalledWith(expect.objectContaining({ color: "orange" })));
    await new Promise((r) => setTimeout(r, 50));
    expect(api.acquirePageLease).toHaveBeenCalledTimes(5);
    expect(shown).toHaveBeenCalledTimes(1);
  });

  it("says what went wrong, and stops, when the page it picked fails to open for a reason other than a refusal", async () => {
    vi.mocked(api.reviewNext).mockImplementation(async (_p, after) => answer(after === null ? "pg1" : null));
    vi.mocked(api.acquirePageLease).mockRejectedValue(new Error("Server error"));
    renderReview();

    await waitFor(() => expect(shown).toHaveBeenCalledWith(expect.objectContaining({ message: "Server error", color: "orange" })));
    await new Promise((r) => setTimeout(r, 50));
    expect(api.acquirePageLease).toHaveBeenCalledTimes(1);
    expect(api.reviewNext).toHaveBeenCalledTimes(1);
  });

  it("says why a page picked in the queue won't open, and stays on the page it's on", async () => {
    vi.mocked(api.reviewNext).mockImplementation(async (_p, after) => answer(after === null ? "pg1" : "pg3"));
    vi.mocked(api.acquirePageLease).mockImplementation(async (_p, id) => {
      if (id === "pg2") throw refusal("This page is already being reviewed by Alex.", "lease_held");
      return { ok: true };
    });
    renderReview();
    await screen.findByText("words on pg1");

    await openQueuePage(/^pg2$/);

    await waitFor(() =>
      expect(shown).toHaveBeenCalledWith(expect.objectContaining({ message: "This page is already being reviewed by Alex.", color: "orange" }))
    );
    await new Promise((r) => setTimeout(r, 50));
    expect(screen.getByText("words on pg1")).toBeInTheDocument();
    expect(api.acquirePageLease).not.toHaveBeenCalledWith("p1", "pg3", false);
  });

  it("goes to a page picked in the queue while the next page is still being worked out, not to the answer", async () => {
    // Each answer after a page waits until the test gives it.
    const answerAfter: Record<string, (value: ReturnType<typeof answer>) => void> = {};
    vi.mocked(api.reviewNext).mockImplementation((_p, after) =>
      after === null ? Promise.resolve(answer("pg1")) : new Promise((resolve) => (answerAfter[after] = resolve))
    );
    const user = userEvent.setup();
    renderReview();
    await screen.findByText("words on pg1");
    await user.click(await saveButton()); // waits for the answer about pg1
    await openQueuePage(/^pg2$/);
    await screen.findByText("words on pg2");

    await act(async () => answerAfter.pg1(answer("pg3")));
    await new Promise((r) => setTimeout(r, 50));
    expect(api.acquirePageLease).not.toHaveBeenCalledWith("p1", "pg3", false);
    expect(screen.getByText("words on pg2")).toBeInTheDocument();
  });

  it("says where it went when it caught up with another reviewer", async () => {
    vi.mocked(api.reviewNext).mockImplementation(async (_p, after) =>
      after === null ? answer("pg1") : after === "pg1" ? answer("pg3", "caught_up") : answer(null)
    );
    const user = userEvent.setup();
    renderReview();
    await screen.findByText("words on pg1");
    expect(shown).not.toHaveBeenCalledWith(expect.objectContaining({ color: "blue" }));

    await user.click(await saveButton());
    await screen.findByText("words on pg3");
    expect(shown).toHaveBeenCalledWith(expect.objectContaining({ title: "On to Journal 5 · page 121", color: "blue" }));
  });

  it("says it's starting away from the others when it's placed among them", async () => {
    vi.mocked(api.reviewNext).mockImplementation(async (_p, after) => (after === null ? answer("pg3", "spread") : answer(null)));
    renderReview();
    await screen.findByText("words on pg3");
    expect(shown).toHaveBeenCalledWith(expect.objectContaining({ title: "Starting at Journal 5 · page 121", color: "blue" }));
  });

  it("asks afresh where to go from a page lost to someone else, rather than using the answer from when it opened", async () => {
    let asked = 0;
    vi.mocked(api.reviewNext).mockImplementation(async (_p, after) =>
      after === null ? answer("pg1") : after === "pg1" ? answer(asked++ === 0 ? "pg2" : "pg3", asked > 1 ? "caught_up" : "next") : answer(null)
    );
    vi.mocked(api.updatePageText).mockRejectedValue(refusal("This page is currently being reviewed by Mom -- your change wasn't saved.", "lease_held"));
    const user = userEvent.setup();
    renderReview();
    await user.click(await screen.findByText("words on pg1"));
    const input = await screen.findByDisplayValue("words on pg1");
    await user.type(input, " more");
    await user.click(screen.getByTestId("page-place")); // blur: the autosave bounces
    await screen.findByTestId("lost-page-banner");

    await user.click(screen.getByRole("button", { name: "Next page" }));

    expect(await screen.findByText("words on pg3")).toBeInTheDocument();
    expect(api.reviewNext).toHaveBeenCalledWith("p1", "pg1", []);
  });

  it("shows no page, and no banner, after Next page on a lost page with nothing else free", async () => {
    vi.mocked(api.reviewNext).mockImplementation(async (_p, after) => answer(after === null ? "pg1" : null));
    vi.mocked(api.updatePageText).mockRejectedValue(refusal("This page is currently being reviewed by Mom -- your change wasn't saved.", "lease_held"));
    const user = userEvent.setup();
    renderReview();
    await user.click(await screen.findByText("words on pg1"));
    await user.type(await screen.findByDisplayValue("words on pg1"), " more");
    await user.click(screen.getByTestId("page-place")); // blur: the autosave bounces
    await screen.findByTestId("lost-page-banner");

    await user.click(screen.getByRole("button", { name: "Next page" }));

    await waitFor(() => expect(screen.queryByTestId("lost-page-banner")).not.toBeInTheDocument());
    expect(screen.queryByTestId("page-column")).not.toBeInTheDocument();
  });

  it("with nothing free on opening, ends up on the page the server finds once the queue shows one free", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      vi.mocked(api.reviewQueue).mockResolvedValue([{ ...QUEUE[0], leased_by: "mom", leased_by_name: "Mom" }]);
      let free = false;
      vi.mocked(api.reviewNext).mockImplementation(async (_p, after) => answer(after === null && free ? "pg1" : null));
      renderReview();
      await screen.findByText(/Reserved by Mom/);
      expect(api.acquirePageLease).not.toHaveBeenCalled();

      free = true;
      vi.mocked(api.reviewQueue).mockResolvedValue([QUEUE[0]]);
      await act(() => vi.advanceTimersByTimeAsync(30_000));
      expect(await screen.findByText("words on pg1")).toBeInTheDocument();
    } finally {
      vi.useRealTimers();
    }
  });
});
