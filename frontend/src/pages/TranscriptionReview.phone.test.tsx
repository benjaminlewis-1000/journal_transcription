import { MantineProvider } from "@mantine/core";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import TranscriptionReview from "./TranscriptionReview";
import { QUEUE_REFRESH_MS } from "../hooks/review/useReviewQueue";
import { api, ReviewPage } from "../api/client";
import { FLASH_MS, PHONE_QUERY, SHEET_SLIDE, stripBand, zoomScrollFor } from "../components/review/PhoneReview";
import { lineAt, MAX_PAGE_ZOOM, pinchTo, ZOOM_STEP } from "../components/review/WholePage";
import { boxInStrip } from "../components/review/PageBand";
import { backClosesSettled } from "../hooks/useBackCloses";
import { answerReviewNextFromQueue } from "../test/reviewNextFromQueue";
import { theme } from "../theme";
import { MemoryRouter, Route, Routes } from "react-router-dom";

vi.mock("../api/client");
vi.mock("../hooks/useActivityHeartbeat", () => ({ useActivityHeartbeat: () => undefined }));
// Counts each time a band of the page picture is drawn, by its test id:
// every line with a place on the picture draws its strip ("strip-3"), and
// a flag's choices draw the line zoomed in ("strip-3-zoomed").
const bandDrawn = vi.hoisted(() => vi.fn());
vi.mock("../components/review/PageBand", async (importOriginal) => {
  const real = await importOriginal<typeof import("../components/review/PageBand")>();
  return {
    ...real,
    PageBand: ((props: Parameters<typeof real.PageBand>[0]) => {
      bandDrawn(props.testId);
      return real.PageBand(props);
    }) as typeof real.PageBand,
  };
});
// Which page comes next is the server's answer (api.reviewNext): here, the
// next free page of the mocked queue.
beforeEach(() => {
  vi.mocked(api.reviewNext).mockReset();
  answerReviewNextFromQueue();
});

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

/** The phone locked, or the browser switched away from, and back. */
function setVisibility(state: "visible" | "hidden") {
  Object.defineProperty(document, "visibilityState", { configurable: true, get: () => state });
  fireEvent(document, new Event("visibilitychange"));
}
const showAgain = () => Reflect.deleteProperty(document, "visibilityState");
const queueFetches = () => vi.mocked(api.reviewQueue).mock.calls.length;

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

  it("says which journal and page it is at the top of the page", async () => {
    await openPhonePage({ ...PAGE, notebook_label: "Journal 2", seq: 6 });
    expect(screen.getByTestId("page-place")).toHaveTextContent("Journal 2 · page 7");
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
    expect(await screen.findByTestId("neighbor-before")).toHaveTextContent("End of page 5…the end of yesterday");
    expect(screen.getByTestId("neighbor-after")).toHaveTextContent("Start of page 7 (not reviewed yet)tomorrow begins");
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

  it("starts a new page at its top, not where the last one was scrolled to", async () => {
    vi.mocked(api.reviewQueue).mockResolvedValue([
      { page_id: "pg1", open_flags: 1, model: "claude-sonnet-5-5" },
      { page_id: "pg2", open_flags: 0, model: "claude-sonnet-5-5" },
    ]);
    vi.mocked(api.getPage).mockImplementation((_p, id) => Promise.resolve({ ...PAGE, page_id: id, lines: [{ n: 1, text: `page ${id}`, new_paragraph: false, y: null }], flags: [] }));
    const scrollTo = vi.spyOn(window, "scrollTo");
    try {
      const user = userEvent.setup();
      renderReview();
      await screen.findByText("page pg1");
      scrollTo.mockClear();
      // Taps on the page itself leave it where it is.
      await user.click(screen.getByRole("button", { name: "More for line 1" }));
      await screen.findByTestId("line-menu");
      await user.keyboard("{Escape}");
      expect(scrollTo).not.toHaveBeenCalled();
      await user.click(screen.getByRole("button", { name: /Queue \(2\)/ }));
      await user.click(within(await screen.findByRole("dialog", { name: "Queue (2)" })).getByText("pg2"));
      await screen.findByText("page pg2");
      expect(scrollTo).toHaveBeenCalledWith(0, 0);
    } finally {
      scrollTo.mockRestore();
    }
  });

  it("zooms into a line's handwriting when it's tapped", async () => {
    await openPhonePage();
    const user = userEvent.setup();
    await user.click(screen.getByTestId("strip-2"));
    const zoomed = await screen.findByTestId("strip-2-zoomed");
    expect(zoomed).toHaveStyle({ width: "250%" });
    expect(within(screen.getByRole("dialog")).getByText("second line")).toBeInTheDocument();
  });

  it("keeps Mark reviewed off while anything is open, and says what", async () => {
    await openPhonePage({
      ...PAGE,
      date_candidates: [{ line_n: 2, raw: "second line", iso: "2010-03-25", confidence: "high", ambiguous_isos: null, weekday_note: null }],
    });
    expect(screen.getByRole("button", { name: "Mark reviewed" })).toBeDisabled();
    expect(screen.getByTestId("phone-bottom-bar")).toHaveTextContent("Still open: 1 flagged word, 1 date");
  });

  it("saves the page and marks it reviewed once nothing is open", async () => {
    await openPhonePage({ ...PAGE, flags: [] });
    const user = userEvent.setup();
    const button = screen.getByRole("button", { name: "Mark reviewed" });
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
      expect(screen.getByRole("button", { name: "Mark reviewed" })).toBeDisabled();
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

  // --- Data: the queue is the whole list (220 KB for 1,500 pages), so a
  // phone fetches it only while it's on screen.

  it("doesn't fetch the queue in the background while a page is open, only on coming back to the window", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      await openPhonePage({ ...PAGE, flags: [] });
      const start = queueFetches();
      await vi.advanceTimersByTimeAsync(3 * QUEUE_REFRESH_MS);
      expect(queueFetches()).toBe(start);

      setVisibility("hidden");
      setVisibility("visible");
      expect(queueFetches()).toBe(start + 1);
    } finally {
      showAgain();
      vi.useRealTimers();
    }
  });

  it("fetches the queue when its drawer opens, again every 30 s while it's open, and not once it's put away", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      await openPhonePage({ ...PAGE, flags: [] });
      const start = queueFetches();
      fireEvent.click(screen.getByRole("button", { name: /Queue \(1\)/ }));
      const drawer = await screen.findByRole("dialog", { name: "Queue (1)" });
      expect(queueFetches()).toBe(start + 1);
      await vi.advanceTimersByTimeAsync(QUEUE_REFRESH_MS);
      expect(queueFetches()).toBe(start + 2);
      // Never while the phone is locked, even with it open.
      setVisibility("hidden");
      await vi.advanceTimersByTimeAsync(2 * QUEUE_REFRESH_MS);
      expect(queueFetches()).toBe(start + 2);
      showAgain();

      fireEvent.keyDown(drawer, { key: "Escape" });
      await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
      await vi.advanceTimersByTimeAsync(3 * QUEUE_REFRESH_MS);
      expect(queueFetches()).toBe(start + 2);
      // Opening it again fetches it again.
      fireEvent.click(screen.getByRole("button", { name: /Queue \(1\)/ }));
      await screen.findByRole("dialog", { name: "Queue (1)" });
      expect(queueFetches()).toBe(start + 3);
    } finally {
      showAgain();
      vi.useRealTimers();
    }
  });

  it("shows pages taken or reviewed meanwhile when the drawer opens", async () => {
    await openPhonePage({ ...PAGE, flags: [] });
    vi.mocked(api.reviewQueue).mockResolvedValue([
      { page_id: "pg1", open_flags: 0, model: "claude-sonnet-5-5" },
      { page_id: "pg7", open_flags: 2, model: "claude-sonnet-5-5", leased_by: "mom", leased_by_name: "Mom" },
    ]);
    fireEvent.click(screen.getByRole("button", { name: /Queue \(1\)/ }));
    const drawer = await screen.findByRole("dialog");
    expect(await within(drawer).findByText("Reserved by Mom")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /Queue \(2\)/ })).toBeInTheDocument();
  });

  it("keeps fetching the queue while there's no page to show, and opens one as soon as there is", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      vi.mocked(api.reviewQueue).mockResolvedValue([]);
      vi.mocked(api.getPage).mockResolvedValue({ ...PAGE, flags: [] });
      renderReview();
      await screen.findByTestId("phone-review-empty");
      vi.mocked(api.reviewQueue).mockResolvedValue([{ page_id: "pg1", open_flags: 0, model: "claude-sonnet-5-5" }]);
      await vi.advanceTimersByTimeAsync(QUEUE_REFRESH_MS);
      expect(await screen.findByTestId("phone-review")).toBeInTheDocument();
      // On a page now: no more fetching in the background.
      const onPage = queueFetches();
      await vi.advanceTimersByTimeAsync(3 * QUEUE_REFRESH_MS);
      expect(queueFetches()).toBe(onPage);
    } finally {
      vi.useRealTimers();
    }
  });

  it("keeps fetching the queue while the page is locked, and takes the page back once the queue shows it free", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      await openPhonePage({ ...PAGE, flags: [] });
      // Someone else takes it; the next lease check finds out.
      vi.mocked(api.reviewQueue).mockResolvedValue([{ page_id: "pg1", open_flags: 0, model: "claude-sonnet-5-5", leased_by: "mom", leased_by_name: "Mom" }]);
      vi.mocked(api.acquirePageLease).mockRejectedValue(Object.assign(new Error("This page is already being reviewed by Mom."), { status: 409 }));
      fireEvent.mouseMove(window);
      await vi.advanceTimersByTimeAsync(20_000);
      await screen.findByTestId("lost-page-banner");

      const locked = queueFetches();
      await vi.advanceTimersByTimeAsync(QUEUE_REFRESH_MS);
      expect(queueFetches()).toBe(locked + 1);
      expect(screen.getByTestId("lost-page-banner")).toBeInTheDocument();

      // They let it go.
      vi.mocked(api.reviewQueue).mockResolvedValue([{ page_id: "pg1", open_flags: 0, model: "claude-sonnet-5-5" }]);
      vi.mocked(api.acquirePageLease).mockResolvedValue({ ok: true });
      vi.mocked(api.getPage).mockResolvedValue({ ...PAGE, flags: [], lines: [{ n: 1, text: "edited by Mom", new_paragraph: true, y: null }] });
      await vi.advanceTimersByTimeAsync(QUEUE_REFRESH_MS);
      expect(await screen.findByText("edited by Mom")).toBeInTheDocument();
      expect(screen.queryByTestId("lost-page-banner")).not.toBeInTheDocument();
      // Back on it: no more fetching in the background.
      const back = queueFetches();
      await vi.advanceTimersByTimeAsync(3 * QUEUE_REFRESH_MS);
      expect(queueFetches()).toBe(back);
    } finally {
      vi.useRealTimers();
    }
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
    expect(screen.getByRole("button", { name: "Mark reviewed" })).toBeDisabled();
    await user.click(screen.getByText("wrld"));
    await user.click(within(await sheet()).getByRole("button", { name: "Accept as-is" }));
    await waitFor(() => expect(screen.queryByTestId("flag-sheet-body")).not.toBeInTheDocument());
    expect(screen.getByRole("button", { name: "Mark reviewed" })).toBeEnabled();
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

  it("slides the choices, and a line's menu, in quicker than Mantine would", async () => {
    await openPhonePage(PAGE);
    const user = userEvent.setup();
    const quicker = { transitionDuration: `${SHEET_SLIDE.duration}ms` };
    expect(SHEET_SLIDE.duration).toBeLessThan(250);
    await user.click(screen.getByText("wrld"));
    await sheet();
    expect(screen.getByRole("dialog")).toHaveStyle(quicker);
    await user.keyboard("{Escape}");
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    await user.click(screen.getByRole("button", { name: "More for line 2" }));
    await screen.findByTestId("line-menu");
    expect(screen.getByRole("dialog")).toHaveStyle(quicker);
  });

  // A tap used to draw every line of the page again (2027-01-02: all 28 of
  // a page's, about 650 pieces, with the CPU slowed to a phone's), most of
  // the wait for a flag's choices. Each line is memoized now, as on the
  // computer, so a tap draws only the lines it changes.
  const TWELVE_LINES: ReviewPage = {
    ...PAGE,
    lines: Array.from({ length: 12 }, (_, i) => ({
      n: i + 1,
      text: i === 2 ? "Hello wrld" : `plain line ${i + 1}`,
      new_paragraph: i === 0,
      y: 100 * (i + 1),
    })),
    flags: [
      { ...PAGE.flags[0], line: 3, bbox: { x0: 300, y0: 290, x1: 450, y1: 380 } },
      { ...PAGE.flags[0], id: "f2", line: 9, text: "plain", alts: ["plainer"], bbox: { x0: 0, y0: 890, x1: 200, y1: 980 } },
    ],
  };
  const drawn = () => new Set(bandDrawn.mock.calls.map(([testId]) => testId));

  it("draws again only the lines a tap changes, not all twelve", async () => {
    await openPhonePage(TWELVE_LINES);
    await waitFor(() => expect(api.pageNeighbors).toHaveBeenCalled());
    await waitFor(() => expect(api.listPictures).toHaveBeenCalled());
    const user = userEvent.setup();

    bandDrawn.mockClear();
    await user.click(screen.getByText("wrld"));
    await sheet();
    expect(drawn()).toEqual(new Set(["strip-3", "strip-3-zoomed"]));

    bandDrawn.mockClear();
    await user.click(within(await sheet()).getByRole("button", { name: "Next ▶" }));
    await waitFor(() => expect(sheetTitle()).toBe("Line 9"));
    expect(drawn()).toEqual(new Set(["strip-3", "strip-9", "strip-9-zoomed"]));

    bandDrawn.mockClear();
    await user.click(within(await sheet()).getByRole("button", { name: "Accept as-is" }));
    await waitFor(() => expect(screen.queryByTestId("flag-sheet-body")).not.toBeInTheDocument());
    expect(drawn()).toEqual(new Set(["strip-9"]));

    bandDrawn.mockClear();
    await user.click(screen.getByRole("button", { name: "Next flag" }));
    await waitFor(() => expect(sheetTitle()).toBe("Line 3"));
    expect(drawn()).toEqual(new Set(["strip-3", "strip-3-zoomed"]));
    await user.keyboard("{Escape}");
    await waitFor(() => expect(screen.queryByTestId("flag-sheet-body")).not.toBeInTheDocument());

    bandDrawn.mockClear();
    await user.click(screen.getByText("plain line 6"));
    const box = await screen.findByRole("textbox", { name: "Line 6" });
    expect(drawn()).toEqual(new Set(["strip-6"]));

    // Typing goes to the box alone: nothing is drawn again.
    bandDrawn.mockClear();
    await user.type(box, " more");
    expect(bandDrawn).not.toHaveBeenCalled();
    await user.click(screen.getByRole("button", { name: "Done" }));
    expect(screen.getByTestId("typed-6")).toHaveTextContent("plain line 6 more");
    expect(drawn()).toEqual(new Set(["strip-6"]));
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

  it("leaves an inserted line empty when nothing is typed in it, not with the last edited line's words", async () => {
    await openPhonePage({ ...PAGE, flags: [] });
    const user = userEvent.setup();
    await user.click(screen.getByText("second line"));
    await user.type(screen.getByRole("textbox", { name: "Line 2" }), " too");
    await user.click(screen.getByRole("button", { name: "Done" }));
    await user.click(within(await openMenu(user, 2)).getByRole("button", { name: "Insert a line above" }));
    fireEvent.blur(await screen.findByRole("textbox", { name: "Line 1.5" }));
    await waitFor(() => expect(lastSavedLines().map((l) => l.text)).toEqual(["Hello wrld", "", "second line too", "third line", "a line with no place"]));
  });

  it("inserts an empty line below, opened for typing, between two lines or after the last", async () => {
    await openPhonePage({ ...PAGE, flags: [] });
    const user = userEvent.setup();
    await user.click(within(await openMenu(user, 2)).getByRole("button", { name: "Insert a line below" }));
    const box = (await screen.findByRole("textbox", { name: "Line 2.5" })) as HTMLTextAreaElement;
    expect(box).toHaveValue("");
    expect(box).toHaveFocus();
    expect(screen.queryByTestId("line-menu")).not.toBeInTheDocument();
    await user.type(box, "in between");
    await user.click(screen.getByRole("button", { name: "Done" }));
    await user.click(within(await openMenu(user, 4)).getByRole("button", { name: "Insert a line below" }));
    await user.type(await screen.findByRole("textbox", { name: "Line 4.5" }), "faint words at the end");
    await user.click(screen.getByRole("button", { name: "Done" }));
    await waitFor(() =>
      expect(lastSavedLines().map((l) => [l.n, l.text])).toEqual([
        [1, "Hello wrld"],
        [2, "second line"],
        [2.5, "in between"],
        [3, "third line"],
        [4, "a line with no place"],
        [4.5, "faint words at the end"],
      ])
    );
  });

  // A page the transcription found no writing on: a blank page, or one of
  // stamps -- or faint pencil it missed.
  const NO_WRITING: ReviewPage = { ...PAGE, lines: [], flags: [] };

  it("says so on a page with no writing found, between the pages around it, and takes a line typed in there", async () => {
    vi.mocked(api.pageNeighbors).mockResolvedValue({
      previous: { page_seq: 1, text: "the end of yesterday", cut: true, source: "reviewed" },
      next: { page_seq: 3, text: "tomorrow begins", cut: false, source: "transcribed" },
    });
    await openPhonePage(NO_WRITING);
    const note = await screen.findByTestId("empty-page-note");
    expect(note).toHaveTextContent("No writing found on this page");
    expect(note).toHaveTextContent("Tap Page to check the picture. If it's blank, tap Mark reviewed.");
    const before = await screen.findByTestId("neighbor-before");
    expect(before.compareDocumentPosition(note) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(note.compareDocumentPosition(screen.getByTestId("neighbor-after")) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(screen.getByRole("button", { name: "Mark reviewed" })).toBeEnabled();

    const user = userEvent.setup();
    await user.click(within(note).getByRole("button", { name: "Type a line" }));
    const box = await screen.findByRole("textbox", { name: "Line 1" });
    expect(box).toHaveValue("");
    expect(box).toHaveFocus();
    expect(screen.queryByTestId("empty-page-note")).not.toBeInTheDocument();
    await user.type(box, "faint pencil words");
    await user.click(screen.getByRole("button", { name: "Done" }));
    await waitFor(() => expect(lastSavedLines()).toEqual([{ n: 1, text: "faint pencil words", new_paragraph: false }]));
  });

  it("brings the note back when the line typed there is taken off again, and a new one starts empty", async () => {
    await openPhonePage(NO_WRITING);
    const user = userEvent.setup();
    await user.click(within(await screen.findByTestId("empty-page-note")).getByRole("button", { name: "Type a line" }));
    await user.type(await screen.findByRole("textbox", { name: "Line 1" }), "a mistake");
    await user.click(screen.getByRole("button", { name: "Done" }));
    await user.click(within(await openMenu(user, 1)).getByRole("button", { name: "Remove this line" }));
    const note = await screen.findByTestId("empty-page-note");
    await waitFor(() => expect(lastSavedLines()).toEqual([]));

    await user.click(within(note).getByRole("button", { name: "Type a line" }));
    fireEvent.blur(await screen.findByRole("textbox", { name: "Line 1" }));
    expect(screen.getByTestId("words-1").textContent).toBe("");
    await waitFor(() => expect(lastSavedLines()).toEqual([{ n: 1, text: "", new_paragraph: false }]));
  });

  it("can't type a line on a page with no writing that's read-only in this window", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      await openPhonePage(NO_WRITING);
      vi.mocked(api.acquirePageLease).mockRejectedValue(Object.assign(new Error("This page is already being reviewed by Mom."), { status: 409 }));
      fireEvent.mouseMove(window); // activity, so the lease refresh runs
      await vi.advanceTimersByTimeAsync(60_000);
      await screen.findByTestId("lost-page-banner");
      expect(within(screen.getByTestId("empty-page-note")).getByRole("button", { name: "Type a line" })).toBeDisabled();
    } finally {
      vi.useRealTimers();
    }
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
    expect(screen.getByRole("button", { name: "Mark reviewed" })).toBeDisabled();
    await user.click(within(await openMenu(user, 2)).getByRole("button", { name: "Not a date" }));
    expect(screen.queryByTestId("date-chip-2")).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Mark reviewed" })).toBeEnabled();
  });

  it("suggests a date typed into a line as soon as its save comes back", async () => {
    vi.mocked(api.updatePageText).mockResolvedValue({
      ok: true,
      text_version: "v2",
      date_candidates: [{ line_n: 2, raw: "14 Setembro", iso: "2010-09-14", confidence: "high", ambiguous_isos: null, weekday_note: null }],
    });
    await openPhonePage({ ...PAGE, flags: [] });
    const user = userEvent.setup();
    expect(screen.queryByTestId("date-chip-2")).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Mark reviewed" })).toBeEnabled();

    await user.click(screen.getByText("second line"));
    const box = screen.getByRole("textbox", { name: "Line 2" });
    await user.clear(box);
    await user.type(box, "14 Setembro 2010");
    await user.click(screen.getByRole("button", { name: "Done" }));

    await waitFor(() => expect(screen.getByTestId("date-chip-2")).toHaveTextContent("2010-09-14"));
    expect(screen.getByRole("button", { name: "Mark reviewed" })).toBeDisabled();
    expect(within(await openMenu(user, 2)).getByText('Detected from "14 Setembro"')).toBeInTheDocument();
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

  it("finishes a whole page on the phone: its flag, its date, then Mark reviewed", async () => {
    await openPhonePage(DATED);
    const user = userEvent.setup();
    await user.click(screen.getByRole("button", { name: "1 flag" }));
    await user.click(within(await screen.findByTestId("flag-sheet-body")).getByRole("button", { name: "world" }));
    await user.click(within(await screen.findByTestId("flag-sheet-body")).getByRole("button", { name: "Use this" }));
    await waitFor(() => expect(screen.queryByTestId("flag-sheet-body")).not.toBeInTheDocument());
    await user.click(screen.getByRole("button", { name: "Go to the date" }));
    await user.click(within(await screen.findByTestId("line-menu")).getByRole("button", { name: "Confirm" }));
    const save = screen.getByRole("button", { name: "Mark reviewed" });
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

describe("The whole page on a phone", () => {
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
    vi.mocked(api.pageNeighbors).mockResolvedValue({ previous: null, next: null });
    vi.mocked(api.listPictures).mockResolvedValue([]);
  });
  afterEach(() => {
    window.matchMedia = realMatchMedia;
  });

  const openWholePage = async () => {
    await openPhonePage();
    const user = userEvent.setup();
    await user.click(screen.getByRole("button", { name: "Page" }));
    return { user, page: await screen.findByTestId("whole-page") };
  };
  const width = () => screen.getByTestId("whole-page").style.width;
  // Fingers on the screen at these points; jsdom has no Touch, so the
  // event carries plain points. Returns whether the whole page's own
  // handler stopped the browser's handling (seen just above it: the
  // modal's scroll lock, listening on the document, comes after).
  const touch = (type: string, points: [number, number][]) => {
    const scroller = screen.getByTestId("whole-page-scroller");
    const event = new Event(type, { bubbles: true, cancelable: true });
    const at = points.map(([clientX, clientY]) => ({ clientX, clientY }));
    Object.defineProperty(event, "touches", { value: at });
    Object.defineProperty(event, "changedTouches", { value: at.length ? at : [{ clientX: 0, clientY: 0 }] });
    let stopped = false;
    const look = (e: Event) => (stopped = e.defaultPrevented);
    scroller.parentElement!.addEventListener(type, look);
    fireEvent(scroller, event);
    scroller.parentElement!.removeEventListener(type, look);
    return stopped;
  };

  it("opens the page from the top bar, its flags boxed, with the model's name in its title", async () => {
    const { page } = await openWholePage();
    expect(page.querySelector("img")).toHaveAttribute("src", "/api/projects/p1/pages/pg1/image");
    // The whole picture: one band from the top, as tall as the page.
    expect(page).toHaveStyle({ aspectRatio: "1000 / 1400", width: "100%" });
    const box = within(page).getByTestId("whole-page-box-f1");
    expect(box.style.left).toBe("30%");
    expect(box.style.top).toBe(`${(90 / 1400) * 100}%`);
    expect(box.style.border).toContain("yellow-6");
    expect(within(screen.getByRole("dialog")).getByText("claude-sonnet-5-5")).toBeInTheDocument();
    // Not in the top bar any more: Page and Pictures needed the room.
    expect(within(screen.getByTestId("phone-top-bar")).queryByText("claude-sonnet-5-5")).not.toBeInTheDocument();
  });

  it("can't be opened before the picture's size is known", async () => {
    vi.mocked(api.reviewQueue).mockResolvedValue([{ page_id: "pg1", open_flags: 1, model: "claude-sonnet-5-5" }]);
    vi.mocked(api.getPage).mockResolvedValue(PAGE);
    renderReview();
    await screen.findByTestId("phone-review");
    expect(screen.getByRole("button", { name: "Page" })).toBeDisabled();
    pictureLoads();
    expect(screen.getByRole("button", { name: "Page" })).toBeEnabled();
  });

  it("zooms in and out with + and −, between the page's width and five times it", async () => {
    const { user } = await openWholePage();
    expect(width()).toBe("100%");
    expect(screen.getByRole("button", { name: "Zoom out" })).toBeDisabled();
    await user.click(screen.getByRole("button", { name: "Zoom in" }));
    expect(width()).toBe(`${ZOOM_STEP * 100}%`);
    await user.click(screen.getByRole("button", { name: "Zoom out" }));
    expect(width()).toBe("100%");
    for (let i = 0; i < 5; i++) await user.click(screen.getByRole("button", { name: "Zoom in" }));
    expect(width()).toBe(`${MAX_PAGE_ZOOM * 100}%`);
    expect(screen.getByRole("button", { name: "Zoom in" })).toBeDisabled();
  });

  it("opens at the page's width again after being left zoomed in", async () => {
    const { user } = await openWholePage();
    await user.click(screen.getByRole("button", { name: "Zoom in" }));
    expect(width()).toBe(`${ZOOM_STEP * 100}%`);
    await user.keyboard("{Escape}");
    await waitFor(() => expect(screen.queryByTestId("whole-page")).not.toBeInTheDocument());
    await user.click(screen.getByRole("button", { name: "Page" }));
    await screen.findByTestId("whole-page");
    expect(width()).toBe("100%");
  });

  it("zooms with two fingers spreading or pinching, and leaves one finger to scroll", async () => {
    await openWholePage();
    touch("touchstart", [[100, 300]]);
    expect(touch("touchmove", [[60, 340]])).toBe(false); // the browser scrolls
    touch("touchend", []);
    expect(width()).toBe("100%");

    touch("touchstart", [[150, 300], [190, 300]]); // 40 apart
    // 120 apart; the browser's own zoom of the whole screen is stopped.
    expect(touch("touchmove", [[110, 300], [230, 300]])).toBe(true);
    expect(width()).toBe("300%");
    touch("touchmove", [[160, 300], [180, 300]]); // 20 apart: half the start
    expect(width()).toBe("100%"); // never smaller than the page's width
    touch("touchend", [[160, 300]]);
    // A finger left down after a pinch only scrolls.
    touch("touchmove", [[100, 300]]);
    expect(width()).toBe("100%");
  });

  it("goes to the line tapped on the page, closing it and tinting that line for a moment", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const scrolled: Element[] = [];
    const spy = vi.spyOn(Element.prototype, "scrollIntoView").mockImplementation(function (this: Element) {
      scrolled.push(this);
    });
    try {
      const { page } = await openWholePage();
      // Shown at half the picture's size, 40 px down the screen: a screen
      // pixel is two picture pixels.
      page.getBoundingClientRect = () => ({ left: 0, top: 40, width: 500, height: 700, right: 500, bottom: 740, x: 0, y: 40, toJSON: () => ({}) });
      // Lines' bands are 100-200, 200-300, 300-400 on the picture: 135 px
      // down the page on screen is 270 on the picture, in line 2's.
      fireEvent.click(page, { clientX: 250, clientY: 40 + 135 });
      await waitFor(() => expect(screen.queryByTestId("whole-page")).not.toBeInTheDocument());
      const line2 = screen.getByTestId("phone-line-2");
      expect(scrolled).toContain(line2);
      expect(line2).toHaveAttribute("data-flash");
      expect(screen.getByTestId("phone-line-1")).not.toHaveAttribute("data-flash");
      await vi.advanceTimersByTimeAsync(FLASH_MS);
      expect(line2).not.toHaveAttribute("data-flash");
    } finally {
      spy.mockRestore();
      vi.useRealTimers();
    }
  });

  it("stays open when tapped on a page none of whose lines has a place", async () => {
    vi.mocked(api.reviewQueue).mockResolvedValue([{ page_id: "pg1", open_flags: 1, model: "claude-sonnet-5-5" }]);
    vi.mocked(api.getPage).mockResolvedValue({ ...PAGE, lines: PAGE.lines.map((l) => ({ ...l, y: null })) });
    renderReview();
    await screen.findByTestId("phone-review");
    pictureLoads();
    const user = userEvent.setup();
    await user.click(screen.getByRole("button", { name: "Page" }));
    const page = await screen.findByTestId("whole-page");
    page.getBoundingClientRect = () => ({ left: 0, top: 0, width: 1000, height: 1400, right: 1000, bottom: 1400, x: 0, y: 0, toJSON: () => ({}) });
    fireEvent.click(page, { clientX: 500, clientY: 270 });
    expect(screen.getByTestId("whole-page")).toBeInTheDocument();
  });
});

describe("pinchTo", () => {
  const start = { zoom: 2, left: 100, top: 300, midX: 200, midY: 400, dist: 100 };
  it("zooms by how far the fingers spread, keeping the spot between them under them", () => {
    // The spot under the fingers is 300 across, 700 down the zoomed page;
    // at 3x (from 2x) it's 450, 1050, so the view scrolls to put it back
    // under the fingers at (200, 400).
    expect(pinchTo(start, { midX: 200, midY: 400, dist: 150 })).toEqual({ zoom: 3, left: 250, top: 650 });
  });
  it("follows the fingers as they move together", () => {
    expect(pinchTo(start, { midX: 150, midY: 380, dist: 100 })).toEqual({ zoom: 2, left: 150, top: 320 });
  });
  it("keeps between the page's width and MAX_PAGE_ZOOM, and never scrolls before the start", () => {
    expect(pinchTo(start, { midX: 200, midY: 400, dist: 10 })).toEqual({ zoom: 1, left: 0, top: 0 });
    expect(pinchTo(start, { midX: 200, midY: 400, dist: 1000 }).zoom).toBe(MAX_PAGE_ZOOM);
  });
});

describe("lineAt", () => {
  const lines = PAGE.lines; // places 100, 200, 300 (bands a line spacing of 100 tall), and one with none
  it("finds the line whose band a spot is in", () => {
    expect(lineAt(150, lines, 100)).toBe(1);
    expect(lineAt(201, lines, 100)).toBe(2);
    expect(lineAt(399, lines, 100)).toBe(3);
  });
  it("takes the nearest line above or below the written lines", () => {
    expect(lineAt(0, lines, 100)).toBe(1);
    expect(lineAt(1400, lines, 100)).toBe(3);
  });
  it("finds none when no line has a place", () => {
    expect(lineAt(150, lines.map((l) => ({ ...l, y: null })), 100)).toBeNull();
  });
});

describe("Back on a phone", () => {
  beforeEach(async () => {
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
    vi.mocked(api.resolveFlag).mockReset();
    vi.mocked(api.resolveFlag).mockResolvedValue(undefined);
    vi.mocked(api.createNonEnglishFlag).mockReset();
    vi.mocked(api.pageNeighbors).mockResolvedValue({ previous: null, next: null });
    vi.mocked(api.listPictures).mockResolvedValue([]);
    await settled();
    // The review screen's own step; the steps panels add copy it.
    history.pushState({ place: "review" }, "");
  });
  afterEach(() => {
    window.matchMedia = realMatchMedia;
  });

  const settled = () => waitFor(() => expect(backClosesSettled()).toBe(true), { timeout: 2000 });
  const marks = (): string[] => (history.state as { openPanels?: string[] } | null)?.openPanels ?? [];
  const onReviewScreen = () => (history.state as { place?: string } | null)?.place === "review";
  /** Android's back gesture (an iPhone's swipe from the edge). */
  const back = async () => {
    await settled();
    expect(marks().length).toBeGreaterThan(0); // something is open to close
    const popped = new Promise<void>((resolve) => window.addEventListener("popstate", () => resolve(), { once: true }));
    await act(async () => {
      history.back();
      await popped;
    });
    await settled();
    expect(onReviewScreen()).toBe(true);
    expect(screen.getByTestId("phone-review")).toBeInTheDocument();
  };

  it("adds nothing to history while nothing is open", async () => {
    const length = history.length;
    await openPhonePage();
    await settled();
    expect(history.length).toBe(length);
    expect(marks()).toEqual([]);
  });

  it("closes the queue", async () => {
    await openPhonePage();
    await userEvent.setup().click(screen.getByRole("button", { name: /Queue \(1\)/ }));
    await screen.findByRole("dialog");
    await back();
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
  });

  it("closes a flag's choices, leaving the flag undecided", async () => {
    await openPhonePage(FLAGGED);
    await userEvent.setup().click(screen.getByText("wrld"));
    await screen.findByTestId("flag-sheet-body");
    await back();
    await waitFor(() => expect(screen.queryByTestId("flag-sheet-body")).not.toBeInTheDocument());
    expect(api.resolveFlag).not.toHaveBeenCalled();
    expect(screen.getByRole("button", { name: "4 flags" })).toBeInTheDocument();
  });

  it("closes a line's menu", async () => {
    await openPhonePage();
    await userEvent.setup().click(screen.getByRole("button", { name: "More for line 2" }));
    await screen.findByTestId("line-menu");
    await back();
    await waitFor(() => expect(screen.queryByTestId("line-menu")).not.toBeInTheDocument());
  });

  it("closes a zoomed line", async () => {
    await openPhonePage();
    await userEvent.setup().click(screen.getByTestId("strip-2"));
    await screen.findByTestId("strip-2-zoomed");
    await back();
    await waitFor(() => expect(screen.queryByTestId("strip-2-zoomed")).not.toBeInTheDocument());
  });

  it("closes the whole page without going to a line", async () => {
    await openPhonePage();
    await userEvent.setup().click(screen.getByRole("button", { name: "Page" }));
    await screen.findByTestId("whole-page");
    await back();
    await waitFor(() => expect(screen.queryByTestId("whole-page")).not.toBeInTheDocument());
    expect(document.querySelector("[data-flash]")).toBeNull();
  });

  it("closes the pictures editor", async () => {
    await openPhonePage();
    await userEvent.setup().click(screen.getByRole("button", { name: /^Pictures/ }));
    await screen.findByText("Pictures on this page");
    await back();
    await waitFor(() => expect(screen.queryByText("Pictures on this page")).not.toBeInTheDocument());
  });

  it("finishes the line being typed, saving it as Done does", async () => {
    await openPhonePage();
    const user = userEvent.setup();
    await user.click(screen.getByText("second line"));
    await user.type(screen.getByRole("textbox", { name: "Line 2" }), " more");
    await back();
    expect(screen.queryByRole("textbox", { name: "Line 2" })).not.toBeInTheDocument();
    expect(screen.getByTestId("typed-2")).toHaveTextContent("second line more");
    await waitFor(() => expect(vi.mocked(api.updatePageText).mock.lastCall?.[2]).toContainEqual(expect.objectContaining({ n: 2, text: "second line more" })));
  });

  it("calls off picking a language first, still typing; a second back finishes the line", async () => {
    await openPhonePage();
    const user = userEvent.setup();
    await user.click(screen.getByText("second line"));
    const box = screen.getByRole("textbox", { name: "Line 2" }) as HTMLTextAreaElement;
    box.setSelectionRange(7, 11); // "line"
    await user.click(screen.getByRole("button", { name: /Another language/ }));
    expect(screen.getByText("Tag “line” as:")).toBeInTheDocument();
    await settled();
    expect(marks()).toHaveLength(2);
    await back();
    expect(screen.queryByText(/as:/)).not.toBeInTheDocument();
    expect(screen.getByRole("textbox", { name: "Line 2" })).toBeInTheDocument();
    await back();
    expect(screen.queryByRole("textbox", { name: "Line 2" })).not.toBeInTheDocument();
    expect(api.createNonEnglishFlag).not.toHaveBeenCalled();
    expect(marks()).toEqual([]);
  });

  it("goes from a line's menu to the new line's editor on one step, which back then finishes", async () => {
    await openPhonePage({ ...PAGE, flags: [] });
    const user = userEvent.setup();
    await user.click(screen.getByRole("button", { name: "More for line 2" }));
    await screen.findByTestId("line-menu");
    await settled();
    const length = history.length;
    await user.click(screen.getByRole("button", { name: "Insert a line above" }));
    expect(await screen.findByRole("textbox", { name: "Line 1.5" })).toHaveValue("");
    await settled();
    expect(history.length).toBe(length);
    expect(marks()).toHaveLength(1);
    await back();
    expect(screen.queryByRole("textbox")).not.toBeInTheDocument();
    expect(marks()).toEqual([]);
  });

  it("takes the step off a panel closed by its own button, so back isn't spent on it", async () => {
    await openPhonePage();
    const user = userEvent.setup();
    await user.click(screen.getByTestId("strip-2"));
    await screen.findByTestId("strip-2-zoomed");
    await settled();
    expect(marks()).toHaveLength(1);
    await user.keyboard("{Escape}");
    await waitFor(() => expect(screen.queryByTestId("strip-2-zoomed")).not.toBeInTheDocument());
    await settled();
    expect(marks()).toEqual([]);
    expect(onReviewScreen()).toBe(true);
  });

  it("takes the step off a flag's choices when a choice closes them", async () => {
    await openPhonePage(FLAGGED);
    const user = userEvent.setup();
    await user.click(screen.getByText("wrld"));
    await user.click(within(await screen.findByTestId("flag-sheet-body")).getByRole("button", { name: "world" }));
    await user.click(within(screen.getByTestId("flag-sheet-body")).getByRole("button", { name: "Use this" }));
    await waitFor(() => expect(screen.queryByTestId("flag-sheet-body")).not.toBeInTheDocument());
    expect(api.resolveFlag).toHaveBeenCalledTimes(1);
    await settled();
    expect(marks()).toEqual([]);
    expect(onReviewScreen()).toBe(true);
  });

  it("takes the step off a flag's choices put away because another window took the page", async () => {
    // The page's lease is checked on a timer from when it opens.
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      await openPhonePage(FLAGGED);
      fireEvent.click(screen.getByText("wrld"));
      await screen.findByTestId("flag-sheet-body");
      await settled();
      expect(marks()).toHaveLength(1);
      vi.mocked(api.acquirePageLease).mockRejectedValue(Object.assign(new Error("This page is already being reviewed by Mom."), { status: 409 }));
      fireEvent.mouseMove(window);
      await vi.advanceTimersByTimeAsync(60_000);
      await screen.findByTestId("lost-page-banner");
      await waitFor(() => expect(screen.queryByTestId("flag-sheet-body")).not.toBeInTheDocument());
    } finally {
      vi.useRealTimers();
    }
    await settled();
    expect(marks()).toEqual([]);
    expect(onReviewScreen()).toBe(true);
  });

  it("adds nothing to history on a computer, where a flag's choices open beside it", async () => {
    window.matchMedia = realMatchMedia;
    const length = history.length;
    vi.mocked(api.reviewQueue).mockResolvedValue([{ page_id: "pg1", open_flags: 1, model: "claude-sonnet-5-5" }]);
    vi.mocked(api.getPage).mockResolvedValue(PAGE);
    renderReview();
    await userEvent.setup().click(await screen.findByText("wrld"));
    await screen.findByRole("button", { name: "world" });
    await settled();
    expect(history.length).toBe(length);
    expect(marks()).toEqual([]);
  });
});
