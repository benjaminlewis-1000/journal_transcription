import { MantineProvider } from "@mantine/core";
import { act, fireEvent, render, screen } from "@testing-library/react";
import { useState } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { theme } from "../../theme";
import { OVERSCAN, QueueItem, QueueList } from "./QueueList";

// Counts each time the list itself is drawn (it asks for its rows once a time).
const listDrawn = vi.hoisted(() => vi.fn());
vi.mock("@tanstack/react-virtual", async (importOriginal) => {
  const real = await importOriginal<typeof import("@tanstack/react-virtual")>();
  return {
    ...real,
    useVirtualizer: ((options: Parameters<typeof real.useVirtualizer>[0]) => {
      listDrawn();
      return real.useVirtualizer(options);
    }) as typeof real.useVirtualizer,
  };
});

// A row's height on screen in these tests (jsdom lays nothing out).
const ROW = 60;
const queueOf = (n: number): QueueItem[] =>
  Array.from({ length: n }, (_, i) => ({ page_id: `page${String(i).padStart(4, "0")}-rest-of-id`, open_flags: i % 7, model: "claude-sonnet-5-5" }));
const rowIds = () => screen.queryAllByText(/^page\d{4}/).map((el) => el.textContent);

describe("QueueList", () => {
  let offsetHeight: PropertyDescriptor | undefined;
  beforeEach(() => {
    offsetHeight = Object.getOwnPropertyDescriptor(HTMLElement.prototype, "offsetHeight");
    Object.defineProperty(HTMLElement.prototype, "offsetHeight", {
      configurable: true,
      get(this: HTMLElement) {
        return this.dataset.index !== undefined ? ROW : 0;
      },
    });
  });
  afterEach(() => {
    if (offsetHeight) Object.defineProperty(HTMLElement.prototype, "offsetHeight", offsetHeight);
  });

  const show = (items: QueueItem[], props: Partial<Parameters<typeof QueueList>[0]> = {}) =>
    render(
      <MantineProvider theme={theme}>
        <QueueList items={items} currentPageId={null} myUserId="me" onOpen={() => undefined} {...props} />
      </MantineProvider>
    );

  it("draws only the rows in view of a long queue, and a few either side", () => {
    show(queueOf(1500));
    const ids = rowIds();
    const inView = Math.ceil(window.innerHeight / ROW);
    expect(ids.length).toBeGreaterThanOrEqual(inView);
    expect(ids.length).toBeLessThanOrEqual(inView + 2 * OVERSCAN + 1);
    expect(ids[0]).toBe("page0000");
    expect(ids).not.toContain("page1499");
  });

  it("leaves room for every row, so the scrollbar is the right size", () => {
    show(queueOf(1500));
    const inner = screen.getByTestId("queue-list").firstElementChild as HTMLElement;
    expect(inner.style.height).toBe(`${1500 * ROW}px`);
  });

  it("draws the rows further down once scrolled to them", () => {
    show(queueOf(1500));
    const list = screen.getByTestId("queue-list");
    act(() => {
      list.scrollTop = 1000 * ROW;
      fireEvent.scroll(list);
    });
    const ids = rowIds();
    expect(ids).toContain("page1000");
    expect(ids).not.toContain("page0000");
    expect(ids.length).toBeLessThan(40);
    // Each where it belongs in the list.
    const row = screen.getByText("page1000").closest("[data-index]") as HTMLElement;
    expect(row.dataset.index).toBe("1000");
    expect(row.style.transform).toBe(`translateY(${1000 * ROW}px)`);
  });

  it("marks the page open, greys out one someone else has, says which is in another window, and opens one picked", () => {
    const onOpen = vi.fn();
    show(
      [
        { page_id: "open-here-0000", open_flags: 2, model: "claude-haiku-5-5", leased_by: "me", leased_here: true },
        { page_id: "theirs-00000", open_flags: 1, model: "claude-sonnet-5-5", leased_by: "mom", leased_by_name: "Mom" },
        { page_id: "elsewhere-000", open_flags: 0, model: "claude-opus-5-5", leased_by: "me", leased_here: false },
        { page_id: "free-0000000", open_flags: 4, model: null },
      ],
      { currentPageId: "open-here-0000", onOpen }
    );
    const row = (text: string) => screen.getByText(text).closest("a, button") as HTMLElement;
    expect(row("open-her")).toHaveAttribute("data-active");
    expect(row("open-her").style.borderLeft).toContain("red-6"); // Haiku, the one to check hardest
    expect(row("theirs-0")).toHaveAttribute("data-disabled");
    expect(screen.getByText("Reserved by Mom")).toBeInTheDocument();
    expect(screen.getByText("Open in your other window")).toBeInTheDocument();
    expect(row("free-000").style.borderLeft).toContain("gray-6");
    expect(screen.getByText("4")).toBeInTheDocument(); // its open flags
    fireEvent.click(row("free-000"));
    fireEvent.click(row("theirs-0"));
    expect(onOpen).toHaveBeenCalledTimes(1);
    expect(onOpen).toHaveBeenCalledWith("free-0000000");
  });

  it("says which journal and page each row is, with its id (copyable) and model, or who has it, under it", () => {
    const onOpen = vi.fn();
    show(
      [
        { page_id: "aaaa1111-rest", open_flags: 2, model: "claude-sonnet-5-5", notebook_label: "Journal 2", seq: 6 },
        { page_id: "bbbb2222-rest", open_flags: 0, model: "claude-sonnet-5-5", notebook_label: "Journal 10", seq: 0, leased_by: "mom", leased_by_name: "Mom" },
      ],
      { onOpen }
    );
    expect(screen.getByText("Journal 2 · page 6")).toBeInTheDocument();
    expect(screen.getByText("aaaa1111").parentElement).toHaveTextContent(/^aaaa1111 · sonnet-5-5$/);
    expect(screen.getByText("Journal 10 · page 0")).toBeInTheDocument();
    expect(screen.getByText("Reserved by Mom")).toBeInTheDocument();
    // Selecting the id to copy it doesn't open the page; clicking the row does.
    fireEvent.mouseDown(screen.getByText("aaaa1111"));
    fireEvent.click(screen.getByText("Journal 2 · page 6"));
    expect(onOpen).toHaveBeenCalledWith("aaaa1111-rest");
  });

  it("isn't drawn again when the screen around it is, with the same queue", () => {
    const items = queueOf(50);
    const onOpen = () => undefined;
    let redraw = () => undefined as void;
    function Screen() {
      const [n, setN] = useState(0);
      const [current, setCurrent] = useState<string | null>(null);
      redraw = () => setN(n + 1);
      return (
        <>
          <span data-testid="redraws">{n}</span>
          <button onClick={() => setCurrent(items[3].page_id)}>pick</button>
          <QueueList items={items} currentPageId={current} myUserId="me" onOpen={onOpen} />
        </>
      );
    }
    render(
      <MantineProvider theme={theme}>
        <Screen />
      </MantineProvider>
    );
    const before = listDrawn.mock.calls.length;
    act(() => redraw());
    act(() => redraw());
    expect(screen.getByTestId("redraws")).toHaveTextContent("2"); // the screen was drawn again
    expect(listDrawn.mock.calls.length).toBe(before);
    // A different page open does draw it again.
    fireEvent.click(screen.getByRole("button", { name: "pick" }));
    expect(listDrawn.mock.calls.length).toBeGreaterThan(before);
  });
});
