import { MantineProvider } from "@mantine/core";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import TranscriptionReview from "./TranscriptionReview";
import { api, ReviewPage } from "../api/client";
import { PHONE_QUERY, boxInStrip, stripBand, zoomScrollFor } from "../components/review/PhoneReview";
import { theme } from "../theme";
import { MemoryRouter, Route, Routes } from "react-router-dom";

vi.mock("../api/client");
vi.mock("../hooks/useActivityHeartbeat", () => ({ useActivityHeartbeat: () => undefined }));

// The page picture is 1000 x 1400; its lines sit 100 apart.
const NATURAL = { w: 1000, h: 1400 };
const PAGE: ReviewPage = {
  page_id: "pg1",
  status: "transcribed",
  text_version: "v1",
  model: "claude-sonnet-5-5",
  engine: "cli",
  lines: [
    { n: 1, text: "Hello wrld", new_paragraph: true, y: 100 },
    { n: 2, text: "second line", new_paragraph: false, y: 200 },
    { n: 3, text: "third line", new_paragraph: false, y: 300 },
    { n: 4, text: "a line with no place", new_paragraph: false, y: null },
  ],
  flags: [
    {
      id: "f1",
      line: 1,
      text: "wrld",
      alts: ["world"],
      reason: "unclear",
      status: "open",
      kind: "uncertain",
      lang: null,
      bbox: { x0: 300, y0: 90, x1: 450, y1: 180 },
      bbox_approx: false,
    },
  ],
};

const realMatchMedia = window.matchMedia;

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

/** The page picture arriving: the strips are cut once its size is known. */
function pictureLoads(size = NATURAL) {
  const probe = screen.getByTestId("page-image-probe") as HTMLImageElement;
  Object.defineProperty(probe, "naturalWidth", { value: size.w, configurable: true });
  Object.defineProperty(probe, "naturalHeight", { value: size.h, configurable: true });
  fireEvent.load(probe);
}

async function openPhonePage(page: ReviewPage = PAGE) {
  vi.mocked(api.reviewQueue).mockResolvedValue([{ page_id: page.page_id, open_flags: page.flags.length, model: "claude-sonnet-5-5" }]);
  vi.mocked(api.getPage).mockResolvedValue(page);
  renderReview();
  await screen.findByTestId("phone-review");
  pictureLoads();
}

describe("TranscriptionReview on a phone", () => {
  beforeEach(() => {
    window.matchMedia = ((query: string) => ({
      matches: query === PHONE_QUERY,
      media: query,
      onchange: null,
      addListener: () => {},
      removeListener: () => {},
      addEventListener: () => {},
      removeEventListener: () => {},
      dispatchEvent: () => false,
    })) as typeof window.matchMedia;
    vi.mocked(api.me).mockResolvedValue({ id: "me", auth_subject: "me", display_name: "Me", is_admin: false, timezone: "UTC" });
    vi.mocked(api.acquirePageLease).mockResolvedValue({ ok: true });
    vi.mocked(api.releasePageLease).mockResolvedValue({ ok: true });
    vi.mocked(api.releasePageLeaseBeacon).mockReturnValue(undefined);
    vi.mocked(api.updatePageText).mockReset();
    vi.mocked(api.updatePageText).mockResolvedValue({ ok: true });
    vi.mocked(api.pageNeighbors).mockReset();
    vi.mocked(api.pageNeighbors).mockResolvedValue({ previous: null, next: null });
    vi.mocked(api.listPictures).mockReset();
    vi.mocked(api.listPictures).mockResolvedValue([]);
  });
  afterEach(() => {
    window.matchMedia = realMatchMedia;
  });

  it("draws the phone layout from the first render, never the computer's", async () => {
    await openPhonePage();
    expect(screen.queryByTestId("queue-rail")).not.toBeInTheDocument();
    expect(screen.queryByAltText("scan")).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: /Queue \(1\)/ })).toBeInTheDocument();
  });

  it("shows each line's handwriting, cut from the page picture, above its typed line", async () => {
    await openPhonePage();
    for (const n of [1, 2, 3]) {
      const line = screen.getByTestId(`phone-line-${n}`);
      const strip = within(line).getByTestId(`strip-${n}`);
      const typed = within(line).getByTestId(`typed-${n}`);
      // The strip comes first, then the words.
      expect(strip.compareDocumentPosition(typed) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
      expect(strip.querySelector("img")).toHaveAttribute("src", "/api/projects/p1/pages/pg1/image");
    }
    // Line 2's band is 200 to 300 (lines 100 apart); its strip runs from 180 to 320.
    const band = stripBand(200, 100);
    expect(band).toEqual({ top: 180, height: 140 });
    const strip2 = screen.getByTestId("strip-2");
    expect(strip2).toHaveStyle({ aspectRatio: "1000 / 140", width: "100%" });
    expect((strip2.querySelector("img") as HTMLImageElement).style.top).toBe(`${(-180 / 140) * 100}%`);
  });

  it("shows a line with no place on the picture as its words alone", async () => {
    await openPhonePage();
    const line = screen.getByTestId("phone-line-4");
    expect(within(line).queryByTestId("strip-4")).not.toBeInTheDocument();
    expect(within(line).getByText("a line with no place")).toBeInTheDocument();
  });

  it("cuts no strips until the picture's size is known", async () => {
    vi.mocked(api.reviewQueue).mockResolvedValue([{ page_id: "pg1", open_flags: 1, model: "claude-sonnet-5-5" }]);
    vi.mocked(api.getPage).mockResolvedValue(PAGE);
    renderReview();
    await screen.findByTestId("phone-review");
    expect(screen.queryByTestId("strip-1")).not.toBeInTheDocument();
    expect(screen.getByText("second line")).toBeInTheDocument();
    pictureLoads();
    expect(screen.getByTestId("strip-1")).toBeInTheDocument();
  });

  it("boxes each flag on its own line's strip", async () => {
    await openPhonePage();
    const box = within(screen.getByTestId("strip-1")).getByTestId("strip-box-f1");
    const at = boxInStrip(PAGE.flags[0].bbox!, stripBand(100, 100), 1000);
    expect(at).toEqual({ left: 30, top: (10 / 140) * 100, width: 15, height: (90 / 140) * 100 });
    expect(box.style.left).toBe("30%");
    expect(box.style.width).toBe("15%");
    expect(box.style.border).toContain("var(--mantine-color-yellow-6)");
    expect(within(screen.getByTestId("strip-2")).queryByTestId("strip-box-f1")).not.toBeInTheDocument();
  });

  it("highlights flagged words, marks where a paragraph starts, and shows a line's date", async () => {
    await openPhonePage({
      ...PAGE,
      date_candidates: [{ line_n: 2, raw: "second line", iso: "2010-03-25", confidence: "high", ambiguous_isos: null, weekday_note: null }],
    });
    expect(screen.getByText("wrld").style.backgroundColor).toBe("var(--mantine-color-yellow-2)");
    expect(within(screen.getByTestId("typed-1")).getByText(/¶/)).toBeInTheDocument();
    expect(within(screen.getByTestId("typed-2")).queryByText(/¶/)).not.toBeInTheDocument();
    expect(within(screen.getByTestId("typed-2")).getByText(/2010-03-25/)).toBeInTheDocument();
  });

  it("shows the end of the page before and the start of the page after, for context", async () => {
    vi.mocked(api.pageNeighbors).mockResolvedValue({
      previous: { page_seq: 4, text: "the end of yesterday", cut: true, source: "reviewed" },
      next: { page_seq: 6, text: "tomorrow begins", cut: false, source: "transcribed" },
    });
    await openPhonePage();
    expect(await screen.findByTestId("neighbor-before")).toHaveTextContent("End of page 4…the end of yesterday");
    expect(screen.getByTestId("neighbor-after")).toHaveTextContent("Start of page 6 (not reviewed yet)tomorrow begins");
  });

  it("opens the queue from its button, and picking a page opens it and puts the queue away", async () => {
    vi.mocked(api.reviewQueue).mockResolvedValue([
      { page_id: "pg1", open_flags: 1, model: "claude-sonnet-5-5" },
      { page_id: "pg2", open_flags: 0, model: "claude-sonnet-5-5" },
    ]);
    vi.mocked(api.getPage).mockImplementation((_p, id) => Promise.resolve({ ...PAGE, page_id: id, lines: [{ n: 1, text: `page ${id}`, new_paragraph: false, y: null }], flags: [] }));
    const user = userEvent.setup();
    renderReview();
    await screen.findByText("page pg1");

    await user.click(screen.getByRole("button", { name: /Queue \(2\)/ }));
    const drawer = await screen.findByRole("dialog");
    await user.click(within(drawer).getByText("pg2"));
    expect(await screen.findByText("page pg2")).toBeInTheDocument();
    expect(api.acquirePageLease).toHaveBeenCalledWith("p1", "pg2", false);
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
  });

  it("zooms into a line's handwriting when it's tapped", async () => {
    await openPhonePage();
    const user = userEvent.setup();
    await user.click(screen.getByTestId("strip-2"));
    const zoomed = await screen.findByTestId("strip-2-zoomed");
    expect(zoomed).toHaveStyle({ width: "250%" });
    expect(within(screen.getByRole("dialog")).getByText("second line")).toBeInTheDocument();
  });

  it("keeps Save & mark reviewed off while anything is open, and says what", async () => {
    await openPhonePage({
      ...PAGE,
      date_candidates: [{ line_n: 2, raw: "second line", iso: "2010-03-25", confidence: "high", ambiguous_isos: null, weekday_note: null }],
    });
    expect(screen.getByRole("button", { name: /Save & mark reviewed/ })).toBeDisabled();
    expect(screen.getByTestId("phone-bottom-bar")).toHaveTextContent("Still open: 1 flagged word, 1 date");
  });

  it("saves the page and marks it reviewed once nothing is open", async () => {
    await openPhonePage({ ...PAGE, flags: [] });
    const user = userEvent.setup();
    const button = screen.getByRole("button", { name: /Save & mark reviewed/ });
    expect(button).toBeEnabled();
    expect(screen.getByTestId("phone-bottom-bar")).not.toHaveTextContent("Still open");
    await user.click(button);
    await waitFor(() =>
      expect(api.updatePageText).toHaveBeenCalledWith("p1", "pg1", expect.any(Array), true, "v1")
    );
  });

  it("goes read-only, with the reason on top, when another window takes the page", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      await openPhonePage({ ...PAGE, flags: [] });
      vi.mocked(api.acquirePageLease).mockRejectedValue(Object.assign(new Error("This page is already being reviewed by Mom."), { status: 409 }));
      fireEvent.mouseMove(window); // activity, so the lease refresh runs
      await vi.advanceTimersByTimeAsync(60_000);
      expect(await screen.findByTestId("lost-page-banner")).toHaveTextContent("already being reviewed by Mom");
      expect(screen.getByTestId("page-content")).toHaveStyle({ pointerEvents: "none" });
      expect(screen.getByRole("button", { name: /Save & mark reviewed/ })).toBeDisabled();
      expect(screen.getByTestId("phone-bottom-bar")).toHaveTextContent("read-only in this window");
    } finally {
      vi.useRealTimers();
    }
  });

  it("shows the queue by itself when there's no page to open", async () => {
    vi.mocked(api.reviewQueue).mockResolvedValue([]);
    renderReview();
    expect(await screen.findByTestId("phone-review-empty")).toHaveTextContent("Queue (0)");
  });

  it("says so when the page picture can't be loaded", async () => {
    vi.mocked(api.reviewQueue).mockResolvedValue([{ page_id: "pg1", open_flags: 1, model: "claude-sonnet-5-5" }]);
    vi.mocked(api.getPage).mockResolvedValue(PAGE);
    renderReview();
    await screen.findByTestId("phone-review");
    fireEvent.error(screen.getByTestId("page-image-probe"));
    expect(await screen.findByText("Couldn't load this page's picture")).toBeInTheDocument();
    // The words are still there to review.
    expect(screen.getByText("second line")).toBeInTheDocument();
  });
});

// Three flags on three lines, plus one that matches no line at all.
const FLAGGED: ReviewPage = {
  ...PAGE,
  flags: [
    PAGE.flags[0],
    { ...PAGE.flags[0], id: "f2", line: 2, text: "second", alts: ["seconds"], bbox: { x0: 100, y0: 190, x1: 250, y1: 280 } },
    { ...PAGE.flags[0], id: "f3", line: 3, text: "third", alts: [], kind: "struck", bbox: { x0: 100, y0: 290, x1: 230, y1: 380 } },
    { ...PAGE.flags[0], id: "f9", line: 99, text: "ghost", alts: [], bbox: null },
  ],
};

describe("Flags on a phone", () => {
  beforeEach(() => {
    window.matchMedia = ((query: string) => ({
      matches: query === PHONE_QUERY,
      media: query,
      onchange: null,
      addListener: () => {},
      removeListener: () => {},
      addEventListener: () => {},
      removeEventListener: () => {},
      dispatchEvent: () => false,
    })) as typeof window.matchMedia;
    vi.mocked(api.me).mockResolvedValue({ id: "me", auth_subject: "me", display_name: "Me", is_admin: false, timezone: "UTC" });
    vi.mocked(api.acquirePageLease).mockResolvedValue({ ok: true });
    vi.mocked(api.updatePageText).mockReset();
    vi.mocked(api.updatePageText).mockResolvedValue({ ok: true });
    vi.mocked(api.resolveFlag).mockReset();
    vi.mocked(api.resolveFlag).mockResolvedValue(undefined);
    vi.mocked(api.pageNeighbors).mockResolvedValue({ previous: null, next: null });
    vi.mocked(api.listPictures).mockResolvedValue([]);
  });
  afterEach(() => {
    window.matchMedia = realMatchMedia;
  });

  const sheet = () => screen.findByTestId("flag-sheet-body");
  const sheetTitle = () => screen.getByRole("dialog").querySelector("h2")?.textContent;

  it("opens a flagged word's choices at the bottom, with its handwriting, and no keyboard hint", async () => {
    await openPhonePage(FLAGGED);
    const user = userEvent.setup();
    await user.click(screen.getByText("wrld"));
    const body = await sheet();
    expect(sheetTitle()).toBe("Line 1");
    expect(within(body).getByTestId("strip-1-zoomed")).toBeInTheDocument();
    expect(within(body).getByRole("button", { name: "world" })).toBeInTheDocument();
    expect(within(body).queryByText(/to accept as-is/)).not.toBeInTheDocument();
  });

  it("highlights the flag being decided on its line's strip", async () => {
    await openPhonePage(FLAGGED);
    const user = userEvent.setup();
    const box = () => within(screen.getByTestId("strip-1")).getByTestId("strip-box-f1");
    expect(box().style.border).toContain("yellow-6");
    await user.click(screen.getByText("wrld"));
    await sheet();
    expect(box().style.border).toContain("blue-6");
  });

  it("resolves a flag as the computer does, fixes the line, and closes the choices without moving on", async () => {
    const scrolled: Element[] = [];
    const spy = vi.spyOn(Element.prototype, "scrollIntoView").mockImplementation(function (this: Element) {
      scrolled.push(this);
    });
    try {
      await openPhonePage(FLAGGED);
      const user = userEvent.setup();
      await user.click(screen.getByText("wrld"));
      await user.click(within(await sheet()).getByRole("button", { name: "world" }));
      scrolled.length = 0;
      await user.click(within(await sheet()).getByRole("button", { name: "Use this" }));
      expect(api.resolveFlag).toHaveBeenCalledWith("p1", "pg1", "f1", { acceptAlt: 0, customText: undefined, lang: undefined });
      expect(screen.getByTestId("typed-1")).toHaveTextContent("Hello world");
      await waitFor(() => expect(screen.queryByTestId("flag-sheet-body")).not.toBeInTheDocument());
      await waitFor(() => expect(api.updatePageText).toHaveBeenCalled());
      // The page stays put: nothing was scrolled to another line, and the
      // next flag waits for ▶.
      expect(scrolled).toEqual([]);
      expect(screen.getByRole("button", { name: "3 flags" })).toBeInTheDocument();
      expect(within(screen.getByTestId("strip-2")).getByTestId("strip-box-f2").style.border).toContain("yellow-6");
    } finally {
      spy.mockRestore();
    }
  });

  it("closes the choices after the last flag, and the page can be saved", async () => {
    await openPhonePage(PAGE);
    const user = userEvent.setup();
    expect(screen.getByRole("button", { name: /Save & mark reviewed/ })).toBeDisabled();
    await user.click(screen.getByText("wrld"));
    await user.click(within(await sheet()).getByRole("button", { name: "Accept as-is" }));
    await waitFor(() => expect(screen.queryByTestId("flag-sheet-body")).not.toBeInTheDocument());
    expect(screen.getByRole("button", { name: /Save & mark reviewed/ })).toBeEnabled();
    expect(screen.queryByRole("button", { name: "Next flag" })).not.toBeInTheDocument();
  });

  it("steps through the flags still open in reading order, going round, from the bottom bar or the choices", async () => {
    await openPhonePage(FLAGGED);
    const user = userEvent.setup();
    await user.click(screen.getByRole("button", { name: "4 flags" }));
    await sheet();
    expect(sheetTitle()).toBe("Not in any line");
    for (const title of ["Line 1", "Line 2", "Line 3", "Not in any line"]) {
      await user.click(within(await sheet()).getByRole("button", { name: "Next ▶" }));
      await waitFor(() => expect(sheetTitle()).toBe(title));
    }
    await user.click(within(await sheet()).getByRole("button", { name: "◀ Previous" }));
    await waitFor(() => expect(sheetTitle()).toBe("Line 3"));
  });

  it("steps from the bottom bar's arrows too", async () => {
    await openPhonePage(FLAGGED);
    const user = userEvent.setup();
    await user.click(screen.getByRole("button", { name: "Previous flag" }));
    await waitFor(() => expect(sheetTitle()).toBe("Line 3"));
  });

  it("removes a crossed-out word from its line", async () => {
    await openPhonePage(FLAGGED);
    const user = userEvent.setup();
    await user.click(screen.getByText("third"));
    await user.click(within(await sheet()).getByRole("button", { name: "Remove" }));
    expect(api.resolveFlag).toHaveBeenCalledWith("p1", "pg1", "f3", { acceptAlt: undefined, customText: "", lang: undefined });
    expect(screen.getByTestId("typed-3")).toHaveTextContent(/^line$/);
  });

  it("accepts a flag that matches no line, from the top of the page", async () => {
    await openPhonePage(FLAGGED);
    const user = userEvent.setup();
    await user.click(screen.getByText(/⚠ \(unanchored\) ghost/));
    const body = await sheet();
    expect(within(body).getByText(/isn't in the line as written any more/)).toBeInTheDocument();
    await user.click(within(body).getByRole("button", { name: "Accept as-is" }));
    expect(api.resolveFlag).toHaveBeenCalledWith("p1", "pg1", "f9", { acceptAlt: undefined, customText: undefined, lang: undefined });
  });

  it("tags a word's language from its choices", async () => {
    await openPhonePage(FLAGGED);
    const user = userEvent.setup();
    await user.click(screen.getByText("second"));
    const select = within(await sheet()).getByPlaceholderText("Search language...");
    await user.click(select);
    await user.type(select, "Portug");
    await user.click(await screen.findByText("Portuguese"));
    expect(api.resolveFlag).toHaveBeenCalledWith("p1", "pg1", "f2", { acceptAlt: undefined, customText: undefined, lang: "pt" });
  });

  it("offers a flag whose words aren't in its line any more, at the end of that line", async () => {
    await openPhonePage({ ...PAGE, flags: [{ ...PAGE.flags[0], id: "f5", line: 2, text: "xyzzy", alts: [] }] });
    const user = userEvent.setup();
    const marker = within(screen.getByTestId("typed-2")).getByText(/⚠ xyzzy/);
    await user.click(marker);
    const body = await sheet();
    expect(sheetTitle()).toBe("Line 2");
    await user.click(within(body).getByRole("button", { name: "Accept as-is" }));
    expect(api.resolveFlag).toHaveBeenCalledWith("p1", "pg1", "f5", { acceptAlt: undefined, customText: undefined, lang: undefined });
  });

  it("starts the choices' box from the words in the line, found by an alternative", async () => {
    await openPhonePage({ ...PAGE, lines: [{ ...PAGE.lines[0], text: "Hello world" }, ...PAGE.lines.slice(1)] });
    const user = userEvent.setup();
    await user.click(screen.getByText("world"));
    expect(within(await sheet()).getByDisplayValue("world")).toBeInTheDocument();
  });

  it("brings the line being decided into view", async () => {
    const scrolled: Element[] = [];
    const spy = vi.spyOn(Element.prototype, "scrollIntoView").mockImplementation(function (this: Element) {
      scrolled.push(this);
    });
    try {
      await openPhonePage(FLAGGED);
      const user = userEvent.setup();
      await user.click(screen.getByText("second"));
      await sheet();
      expect(scrolled).toContain(screen.getByTestId("phone-line-2"));
    } finally {
      spy.mockRestore();
    }
  });

  it("can't step through flags on a page that's read-only here", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      await openPhonePage(FLAGGED);
      vi.mocked(api.acquirePageLease).mockRejectedValue(Object.assign(new Error("This page is already being reviewed by Mom."), { status: 409 }));
      fireEvent.mouseMove(window);
      await vi.advanceTimersByTimeAsync(60_000);
      await screen.findByTestId("lost-page-banner");
      expect(screen.getByRole("button", { name: "Next flag" })).toBeDisabled();
      expect(screen.getByRole("button", { name: "Previous flag" })).toBeDisabled();
      expect(screen.getByRole("button", { name: "4 flags" })).toBeDisabled();
    } finally {
      vi.useRealTimers();
    }
  });

  it("puts a flag's choices away when the page is taken while they're open", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      await openPhonePage(FLAGGED);
      fireEvent.click(screen.getByText("wrld"));
      await sheet();
      vi.mocked(api.acquirePageLease).mockRejectedValue(Object.assign(new Error("This page is already being reviewed by Mom."), { status: 409 }));
      fireEvent.mouseMove(window);
      await vi.advanceTimersByTimeAsync(60_000);
      await screen.findByTestId("lost-page-banner");
      await waitFor(() => expect(screen.queryByTestId("flag-sheet-body")).not.toBeInTheDocument());
    } finally {
      vi.useRealTimers();
    }
  });

  it("opens a flag already decided again, to change it", async () => {
    await openPhonePage(PAGE);
    const user = userEvent.setup();
    await user.click(screen.getByText("wrld"));
    await user.click(within(await sheet()).getByRole("button", { name: "Accept as-is" }));
    await waitFor(() => expect(screen.queryByTestId("flag-sheet-body")).not.toBeInTheDocument());
    await user.click(screen.getByText("wrld"));
    expect(within(await sheet()).getByText("Already decided")).toBeInTheDocument();
  });
});

describe("Editing lines on a phone", () => {
  beforeEach(() => {
    window.matchMedia = ((query: string) => ({
      matches: query === PHONE_QUERY,
      media: query,
      onchange: null,
      addListener: () => {},
      removeListener: () => {},
      addEventListener: () => {},
      removeEventListener: () => {},
      dispatchEvent: () => false,
    })) as typeof window.matchMedia;
    vi.mocked(api.me).mockResolvedValue({ id: "me", auth_subject: "me", display_name: "Me", is_admin: false, timezone: "UTC" });
    vi.mocked(api.acquirePageLease).mockResolvedValue({ ok: true });
    vi.mocked(api.updatePageText).mockReset();
    vi.mocked(api.updatePageText).mockResolvedValue({ ok: true });
    vi.mocked(api.createNonEnglishFlag).mockReset();
    vi.mocked(api.pageNeighbors).mockResolvedValue({ previous: null, next: null });
    vi.mocked(api.listPictures).mockResolvedValue([]);
  });
  afterEach(() => {
    window.matchMedia = realMatchMedia;
  });

  const lastSavedLines = () => {
    const calls = vi.mocked(api.updatePageText).mock.calls;
    return calls[calls.length - 1]?.[2] as { n: number; text: string }[];
  };

  it("opens a line for editing when its words are tapped, under its handwriting, cursor where tapped", async () => {
    await openPhonePage();
    const user = userEvent.setup();
    await user.click(screen.getByText("second line"));
    const box = within(screen.getByTestId("phone-line-2")).getByRole("textbox", { name: "Line 2" }) as HTMLTextAreaElement;
    expect(box).toHaveValue("second line");
    expect(box).toHaveFocus();
    expect(box.selectionStart).toBe("second line".length); // jsdom can't say where: the end
    // The handwriting stays above the box.
    const line = screen.getByTestId("phone-line-2");
    expect(within(line).getByTestId("strip-2").compareDocumentPosition(box) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  });

  it("puts the cursor at the tapped letter, not counting the paragraph mark in front", async () => {
    await openPhonePage({ ...PAGE, flags: [] });
    const words = screen.getByTestId("words-1");
    const textNode = words.firstChild!.nodeType === Node.TEXT_NODE ? words.firstChild! : words.querySelector("span")!.firstChild!;
    const doc = document as Document & { caretRangeFromPoint?: (x: number, y: number) => Range | null };
    doc.caretRangeFromPoint = () => {
      const range = document.createRange();
      range.setStart(textNode, 3);
      return range;
    };
    try {
      fireEvent.click(words);
      const box = (await screen.findByRole("textbox", { name: "Line 1" })) as HTMLTextAreaElement;
      expect(box.selectionStart).toBe(3);
    } finally {
      Reflect.deleteProperty(doc, "caretRangeFromPoint");
    }
  });

  it("saves the edited line with Done, as the computer does", async () => {
    await openPhonePage();
    const user = userEvent.setup();
    await user.click(screen.getByText("second line"));
    const box = screen.getByRole("textbox", { name: "Line 2" });
    await user.clear(box);
    await user.type(box, "second line, edited");
    await user.click(screen.getByRole("button", { name: "Done" }));
    expect(screen.queryByRole("textbox", { name: "Line 2" })).not.toBeInTheDocument();
    expect(screen.getByTestId("typed-2")).toHaveTextContent("second line, edited");
    await waitFor(() => expect(lastSavedLines().find((l) => l.n === 2)?.text).toBe("second line, edited"));
    expect(vi.mocked(api.updatePageText)).toHaveBeenCalledTimes(1); // once: Done didn't also save on leaving the box
  });

  it("saves with the keyboard's Enter, and on leaving the box", async () => {
    await openPhonePage();
    const user = userEvent.setup();
    await user.click(screen.getByText("second line"));
    await user.type(screen.getByRole("textbox", { name: "Line 2" }), " more{Enter}");
    expect(screen.getByTestId("typed-2")).toHaveTextContent("second line more");

    await user.click(screen.getByText("third line"));
    await user.type(screen.getByRole("textbox", { name: "Line 3" }), " too");
    fireEvent.blur(screen.getByRole("textbox", { name: "Line 3" }));
    expect(screen.getByTestId("typed-3")).toHaveTextContent("third line too");
    await waitFor(() => expect(lastSavedLines().find((l) => l.n === 3)?.text).toBe("third line too"));
  });

  it("tags the selected words as another language, saving the line as it is", async () => {
    vi.mocked(api.createNonEnglishFlag).mockResolvedValue({
      id: "f-pt", line: 2, text: "line", alts: [], reason: "", status: "accepted", kind: "non_english", lang: "pt", bbox: null, bbox_approx: false,
    });
    await openPhonePage();
    const user = userEvent.setup();
    await user.click(screen.getByText("second line"));
    const box = screen.getByRole("textbox", { name: "Line 2" }) as HTMLTextAreaElement;
    box.setSelectionRange(7, 11); // "line"
    await user.click(screen.getByRole("button", { name: /Another language/ }));
    expect(box).toHaveFocus(); // still typing: not saved and closed by the button
    expect(screen.getByText("Tag “line” as:")).toBeInTheDocument();
    const select = screen.getByPlaceholderText("Search language...");
    await user.click(select);
    await user.type(select, "Portug");
    await user.click(await screen.findByText("Portuguese"));
    await waitFor(() => expect(api.createNonEnglishFlag).toHaveBeenCalledWith("p1", "pg1", 2, "line", "pt"));
    await waitFor(() => expect(screen.queryByRole("textbox", { name: "Line 2" })).not.toBeInTheDocument());
  });

  it("asks for words to be selected first, and lets a tag be called off", async () => {
    await openPhonePage();
    const user = userEvent.setup();
    await user.click(screen.getByText("second line"));
    const box = screen.getByRole("textbox", { name: "Line 2" }) as HTMLTextAreaElement;
    box.setSelectionRange(3, 3);
    await user.click(screen.getByRole("button", { name: /Another language/ }));
    expect(screen.getByText(/Select the words first/)).toBeInTheDocument();
    expect(screen.queryByText(/as:/)).not.toBeInTheDocument();

    box.setSelectionRange(0, 6);
    await user.click(screen.getByRole("button", { name: /Another language/ }));
    expect(screen.queryByText(/Select the words first/)).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Cancel" }));
    expect(screen.queryByText(/as:/)).not.toBeInTheDocument();
    expect(screen.getByRole("textbox", { name: "Line 2" })).toBeInTheDocument();
    expect(api.createNonEnglishFlag).not.toHaveBeenCalled();
  });

  it("opens a flagged word's choices instead of editing its line", async () => {
    await openPhonePage();
    const user = userEvent.setup();
    await user.click(screen.getByText("wrld"));
    expect(await screen.findByTestId("flag-sheet-body")).toBeInTheDocument();
    expect(screen.queryByRole("textbox", { name: "Line 1" })).not.toBeInTheDocument();
  });

  it("doesn't edit from the zoomed handwriting", async () => {
    await openPhonePage();
    const user = userEvent.setup();
    await user.click(screen.getByTestId("strip-2"));
    const dialog = await screen.findByRole("dialog");
    await user.click(within(dialog).getByText("second line"));
    expect(screen.queryByRole("textbox", { name: "Line 2" })).not.toBeInTheDocument();
  });
});

const DATED: ReviewPage = {
  ...PAGE,
  date_candidates: [{ line_n: 2, raw: "second line", iso: "2010-03-25", confidence: "high", ambiguous_isos: null, weekday_note: null }],
};

describe("A line's menu on a phone", () => {
  beforeEach(() => {
    window.matchMedia = ((query: string) => ({
      matches: query === PHONE_QUERY,
      media: query,
      onchange: null,
      addListener: () => {},
      removeListener: () => {},
      addEventListener: () => {},
      removeEventListener: () => {},
      dispatchEvent: () => false,
    })) as typeof window.matchMedia;
    vi.mocked(api.me).mockResolvedValue({ id: "me", auth_subject: "me", display_name: "Me", is_admin: false, timezone: "UTC" });
    vi.mocked(api.acquirePageLease).mockResolvedValue({ ok: true });
    vi.mocked(api.updatePageText).mockReset();
    vi.mocked(api.updatePageText).mockResolvedValue({ ok: true });
    vi.mocked(api.resolveFlag).mockReset();
    vi.mocked(api.resolveFlag).mockResolvedValue(undefined);
    vi.mocked(api.createDateMarker).mockReset();
    vi.mocked(api.createDateMarker).mockImplementation((_p, _pg, lineN, iso, raw) =>
      Promise.resolve({ id: "m1", line_n: lineN, date: iso, raw_text: raw ?? null })
    );
    vi.mocked(api.deleteDateMarker).mockReset();
    vi.mocked(api.deleteDateMarker).mockResolvedValue(undefined);
    vi.mocked(api.pageNeighbors).mockResolvedValue({ previous: null, next: null });
    vi.mocked(api.listPictures).mockResolvedValue([]);
  });
  afterEach(() => {
    window.matchMedia = realMatchMedia;
  });

  const lastSavedLines = () => {
    const calls = vi.mocked(api.updatePageText).mock.calls;
    return calls[calls.length - 1]?.[2] as { n: number; text: string; new_paragraph: boolean }[];
  };
  const openMenu = async (user: ReturnType<typeof userEvent.setup>, n: number) => {
    await user.click(screen.getByRole("button", { name: `More for line ${n}` }));
    return screen.findByTestId("line-menu");
  };

  it("inserts an empty line above, opened for typing with the cursor at its start", async () => {
    await openPhonePage({ ...PAGE, flags: [] });
    const user = userEvent.setup();
    await user.click(screen.getByText("second line")); // an earlier tap, at the end of its line
    await user.click(screen.getByRole("button", { name: "Done" }));
    await user.click(within(await openMenu(user, 2)).getByRole("button", { name: "Insert a line above" }));
    const box = (await screen.findByRole("textbox", { name: "Line 1.5" })) as HTMLTextAreaElement;
    expect(box).toHaveValue("");
    expect(box.selectionStart).toBe(0);
    expect(screen.queryByTestId("line-menu")).not.toBeInTheDocument();
    await user.type(box, "25 March 2010");
    await user.click(screen.getByRole("button", { name: "Done" }));
    await waitFor(() => expect(lastSavedLines().map((l) => l.text)).toEqual(["Hello wrld", "25 March 2010", "second line", "third line", "a line with no place"]));
  });

  it("starts or merges a paragraph", async () => {
    await openPhonePage();
    const user = userEvent.setup();
    const menu = await openMenu(user, 2);
    const toggle = within(menu).getByRole("switch", { name: "Starts a new paragraph" });
    expect(toggle).not.toBeChecked();
    await user.click(toggle);
    expect(within(screen.getByTestId("typed-2")).getByText(/¶/)).toBeInTheDocument();
    await waitFor(() => expect(lastSavedLines().find((l) => l.n === 2)?.new_paragraph).toBe(true));
    await user.click(toggle);
    expect(within(screen.getByTestId("typed-2")).queryByText(/¶/)).not.toBeInTheDocument();
  });

  it("removes a line only if it was inserted by hand", async () => {
    await openPhonePage({ ...PAGE, flags: [], lines: [...PAGE.lines, { n: 3.5, text: "added by hand", new_paragraph: false, y: null, inserted: true }] });
    const user = userEvent.setup();
    expect(within(await openMenu(user, 2)).queryByRole("button", { name: "Remove this line" })).not.toBeInTheDocument();
    await user.keyboard("{Escape}");
    await waitFor(() => expect(screen.queryByTestId("line-menu")).not.toBeInTheDocument());
    await user.click(within(await openMenu(user, 3.5)).getByRole("button", { name: "Remove this line" }));
    expect(screen.queryByText("added by hand")).not.toBeInTheDocument();
    await waitFor(() => expect(lastSavedLines().map((l) => l.n)).toEqual([1, 2, 3, 4]));
  });

  it("confirms a detected date from the line's menu, and takes it off again", async () => {
    await openPhonePage(DATED);
    const user = userEvent.setup();
    const menu = await openMenu(user, 2);
    expect(within(menu).getByText('Detected from "second line"')).toBeInTheDocument();
    await user.click(within(menu).getByRole("button", { name: "Confirm" }));
    expect(api.createDateMarker).toHaveBeenCalledWith("p1", "pg1", 2, "2010-03-25", "second line");
    await waitFor(() => expect(screen.getByTestId("date-chip-2")).toHaveTextContent("2010-03-25"));
    expect(screen.getByTestId("phone-bottom-bar")).not.toHaveTextContent("date");

    await user.click(screen.getByTestId("date-chip-2")); // the chip opens the same menu
    await user.click(within(await screen.findByTestId("line-menu")).getByRole("button", { name: "Remove marker" }));
    expect(api.deleteDateMarker).toHaveBeenCalledWith("p1", "pg1", "m1");
  });

  it("says a detected date isn't one", async () => {
    await openPhonePage({ ...DATED, flags: [] });
    const user = userEvent.setup();
    expect(screen.getByRole("button", { name: /Save & mark reviewed/ })).toBeDisabled();
    await user.click(within(await openMenu(user, 2)).getByRole("button", { name: "Not a date" }));
    expect(screen.queryByTestId("date-chip-2")).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: /Save & mark reviewed/ })).toBeEnabled();
  });

  it("goes straight to a date still open from the bottom bar", async () => {
    await openPhonePage(DATED);
    const user = userEvent.setup();
    await user.click(within(screen.getByTestId("phone-bottom-bar")).getByRole("button", { name: "Go to the date" }));
    const menu = await screen.findByTestId("line-menu");
    expect(screen.getByRole("dialog").querySelector("h2")?.textContent).toBe("Line 2");
    expect(within(menu).getByRole("button", { name: "Confirm" })).toBeInTheDocument();
  });

  it("puts a line's menu away when the page is taken while it's open", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      await openPhonePage(DATED);
      fireEvent.click(screen.getByRole("button", { name: "More for line 2" }));
      await screen.findByTestId("line-menu");
      vi.mocked(api.acquirePageLease).mockRejectedValue(Object.assign(new Error("This page is already being reviewed by Mom."), { status: 409 }));
      fireEvent.mouseMove(window);
      await vi.advanceTimersByTimeAsync(60_000);
      await screen.findByTestId("lost-page-banner");
      await waitFor(() => expect(screen.queryByTestId("line-menu")).not.toBeInTheDocument());
    } finally {
      vi.useRealTimers();
    }
  });

  it("has no menus on the zoomed handwriting", async () => {
    await openPhonePage(DATED);
    const user = userEvent.setup();
    await user.click(screen.getByTestId("strip-2"));
    const dialog = await screen.findByRole("dialog");
    expect(within(dialog).queryByRole("button", { name: /More for line/ })).not.toBeInTheDocument();
    await user.click(within(dialog).getByTestId("date-chip-2"));
    // Given the time a menu would take to open.
    await expect(screen.findByTestId("line-menu", {}, { timeout: 300 })).rejects.toThrow();
  });

  it("finishes a whole page on the phone: its flag, its date, then Save & mark reviewed", async () => {
    await openPhonePage(DATED);
    const user = userEvent.setup();
    await user.click(screen.getByRole("button", { name: "1 flag" }));
    await user.click(within(await screen.findByTestId("flag-sheet-body")).getByRole("button", { name: "world" }));
    await user.click(within(await screen.findByTestId("flag-sheet-body")).getByRole("button", { name: "Use this" }));
    await waitFor(() => expect(screen.queryByTestId("flag-sheet-body")).not.toBeInTheDocument());
    await user.click(screen.getByRole("button", { name: "Go to the date" }));
    await user.click(within(await screen.findByTestId("line-menu")).getByRole("button", { name: "Confirm" }));
    const save = screen.getByRole("button", { name: /Save & mark reviewed/ });
    await waitFor(() => expect(save).toBeEnabled());
    await user.click(save);
    await waitFor(() => expect(api.updatePageText).toHaveBeenCalledWith("p1", "pg1", expect.any(Array), true, expect.anything()));
    expect(lastSavedLines().find((l) => l.n === 1)?.text).toBe("Hello world");
  });
});

describe("zoomScrollFor", () => {
  const f = (x0: number, x1: number, status = "open") =>
    ({ ...PAGE.flags[0], id: `${x0}`, status, bbox: { x0, y0: 0, x1, y1: 10 } });
  it("puts a zoomed line's first open flag in the middle of the screen", () => {
    // A flag centered at 80% of a 1000-wide page, zoomed 2.5x on a 400-wide screen: 800 - 200.
    expect(zoomScrollFor([f(750, 850)], 1000, 400, 2.5)).toBe(600);
  });
  it("skips flags already dealt with, and starts at the left with none open", () => {
    expect(zoomScrollFor([f(750, 850, "accepted"), f(300, 500)], 1000, 400, 2.5)).toBe(200);
    expect(zoomScrollFor([f(750, 850, "accepted")], 1000, 400, 2.5)).toBe(0);
    expect(zoomScrollFor([], 1000, 400, 2.5)).toBe(0);
  });
  it("centers a flag already decided when asked to (reopening it to change it)", () => {
    expect(zoomScrollFor([f(750, 850, "accepted")], 1000, 400, 2.5, false)).toBe(600);
  });
  it("never scrolls past the left end", () => {
    expect(zoomScrollFor([f(0, 20)], 1000, 400, 2.5)).toBe(0);
  });
});
