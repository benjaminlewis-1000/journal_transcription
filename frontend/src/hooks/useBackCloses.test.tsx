import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { StrictMode, useState } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { backClosesSettled, STEP_OFF_MS, useBackCloses } from "./useBackCloses";

// The browser's history as seen here: `place` is which page a step
// belongs to (the steps a panel adds copy the screen's own, as they keep
// the router's), `openPanels` the panels marked open on it.
const place = () => (history.state as { place?: string } | null)?.place;
const marks = (): string[] => (history.state as { openPanels?: string[] } | null)?.openPanels ?? [];
const settled = () => waitFor(() => expect(backClosesSettled()).toBe(true), { timeout: 2000 });
const nextPop = () => new Promise<void>((resolve) => window.addEventListener("popstate", () => resolve(), { once: true }));

/** The browser's back (Android's gesture, an iPhone's swipe). */
async function back() {
  const popped = nextPop();
  await act(async () => {
    history.back();
    await popped;
  });
  await settled();
}

function Panel({ name, opened, onClose }: { name: string; opened: boolean; onClose: () => void }) {
  useBackCloses(opened, onClose);
  return opened ? <div data-testid={`panel-${name}`} /> : null;
}

/** A screen with three panels, each opened and closed by its buttons;
 * "a gives way to b" closes one and opens the other in one go, as a
 * line's menu gives way to its editor. */
function Screen({ onClose = () => undefined }: { onClose?: (name: string) => void }) {
  const [open, setOpen] = useState<Record<string, boolean>>({});
  const set = (changes: Record<string, boolean>) => setOpen((now) => ({ ...now, ...changes }));
  return (
    <>
      {["a", "b", "c"].map((name) => (
        <span key={name}>
          <button onClick={() => set({ [name]: true })}>open {name}</button>
          <button onClick={() => set({ [name]: false })}>close {name}</button>
          <Panel
            name={name}
            opened={Boolean(open[name])}
            onClose={() => {
              onClose(name);
              set({ [name]: false });
            }}
          />
        </span>
      ))}
      <button onClick={() => set({ a: false, b: true })}>a gives way to b</button>
      <button onClick={() => set({ a: false, b: false })}>close a and b</button>
    </>
  );
}

const click = (name: string) => fireEvent.click(screen.getByRole("button", { name }));
const isOpen = (name: string) => screen.queryByTestId(`panel-${name}`) !== null;

describe("useBackCloses", () => {
  beforeEach(async () => {
    await settled();
    // The page before this screen, then this screen, as the router leaves them.
    history.pushState({ place: "before" }, "");
    history.pushState({ place: "screen", idx: 3 }, "");
    history.scrollRestoration = "auto";
  });
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("adds nothing to history while nothing is open", async () => {
    const length = history.length;
    render(<Screen />);
    await settled();
    expect(history.length).toBe(length);
    expect(marks()).toEqual([]);
  });

  it("adds one step when a panel opens, keeping the screen's own (the router's) on it", async () => {
    render(<Screen />);
    const length = history.length;
    click("open a");
    await settled();
    expect(history.length).toBe(length + 1);
    expect(marks()).toHaveLength(1);
    expect(history.state).toMatchObject({ place: "screen", idx: 3 });
    // Going back puts the screen as it is then, not as it was scrolled
    // when the panel opened.
    expect(history.scrollRestoration).toBe("manual");
  });

  it("closes the panel on back, staying on the screen", async () => {
    const onClose = vi.fn();
    render(<Screen onClose={onClose} />);
    click("open a");
    await settled();
    await back();
    expect(isOpen("a")).toBe(false);
    expect(onClose).toHaveBeenCalledTimes(1);
    expect(onClose).toHaveBeenCalledWith("a");
    expect(place()).toBe("screen");
    expect(marks()).toEqual([]);
    // With nothing open, back leaves the screen as it always did.
    await act(async () => {
      const popped = nextPop();
      history.back();
      await popped;
    });
    expect(place()).toBe("before");
  });

  it("closes the last opened first, one back at a time", async () => {
    render(<Screen />);
    click("open a");
    await settled();
    click("open b");
    await settled();
    expect(marks()).toHaveLength(2);
    await back();
    expect([isOpen("a"), isOpen("b")]).toEqual([true, false]);
    await back();
    expect([isOpen("a"), isOpen("b")]).toEqual([false, false]);
    expect(place()).toBe("screen");
  });

  it("closes everything a longer jump back passes", async () => {
    render(<Screen />);
    click("open a");
    await settled();
    click("open b");
    await settled();
    const popped = nextPop();
    await act(async () => {
      history.go(-2);
      await popped;
    });
    await settled();
    expect([isOpen("a"), isOpen("b")]).toEqual([false, false]);
    expect(place()).toBe("screen");
  });

  it("takes the step off a panel closed some other way, a moment later, so back isn't spent on it", async () => {
    render(<Screen />);
    click("open a");
    await settled();
    click("close a");
    // Left a moment for a back of the user's own (see the next test).
    await act(() => new Promise((resolve) => setTimeout(resolve, STEP_OFF_MS / 2)));
    expect(marks()).toHaveLength(1);
    await settled();
    expect(marks()).toEqual([]);
    expect(place()).toBe("screen");
    await act(async () => {
      const popped = nextPop();
      history.back();
      await popped;
    });
    expect(place()).toBe("before");
  });

  it("goes back only once when a back comes just as a panel closes itself (a mouse's back button finishing a line)", async () => {
    render(<Screen />);
    click("open a");
    await settled();
    const popped = nextPop();
    await act(async () => {
      click("close a");
      history.back();
      await popped;
    });
    await act(() => new Promise((resolve) => setTimeout(resolve, STEP_OFF_MS * 2)));
    await settled();
    expect(place()).toBe("screen");
    expect(marks()).toEqual([]);
  });

  it("hands a closing panel's step to one opening at the same time, without moving through history", async () => {
    render(<Screen />);
    click("open a");
    await settled();
    const length = history.length;
    const aId = marks()[0];
    const pops = vi.fn();
    window.addEventListener("popstate", pops);
    click("a gives way to b");
    await settled();
    window.removeEventListener("popstate", pops);
    expect(pops).not.toHaveBeenCalled();
    expect(history.length).toBe(length);
    expect(marks()).toHaveLength(1);
    expect(marks()[0]).not.toBe(aId);
    await back();
    expect(isOpen("b")).toBe(false);
    expect(place()).toBe("screen");
  });

  it("leaves the panel on top open when one under it closes itself, and back still closes that one", async () => {
    render(<Screen />);
    click("open a");
    await settled();
    click("open b");
    await settled();
    click("close a");
    await settled();
    expect(isOpen("b")).toBe(true);
    expect(marks()).toHaveLength(1);
    await back();
    expect(isOpen("b")).toBe(false);
    expect(place()).toBe("screen");
  });

  it("waits for a move back to land before adding a step, so it never goes back off the screen", async () => {
    render(<Screen />);
    click("open a");
    await settled();
    click("open b");
    await settled();
    // Both close; when the two steps are taken off, c opens on the way.
    const realGo = history.go.bind(history);
    const go = vi.spyOn(history, "go").mockImplementation((delta?: number) => {
      realGo(delta);
      click("open c");
    });
    click("close a and b");
    await settled();
    // One move, not a second on top before the first lands: together
    // they'd go back past the screen (jsdom drops a move still waiting
    // when a step is added; a browser needn't).
    expect(go).toHaveBeenCalledTimes(1);
    expect(go).toHaveBeenCalledWith(-2);
    expect(place()).toBe("screen");
    expect(isOpen("c")).toBe(true);
    expect(marks()).toHaveLength(1);
    await back();
    expect(isOpen("c")).toBe(false);
    expect(place()).toBe("screen");
  });

  it("goes straight back from a closed panel's step reached by forward", async () => {
    render(<Screen />);
    click("open a");
    await settled();
    await back();
    const popped = nextPop();
    await act(async () => {
      history.forward();
      await popped;
    });
    await settled();
    expect(isOpen("a")).toBe(false);
    expect(marks()).toEqual([]);
    expect(place()).toBe("screen");
  });

  it("doesn't go back when the app leaves for another page with a panel open", async () => {
    const { unmount } = render(<Screen />);
    click("open a");
    await settled();
    // The router going to another page: a step of its own, unmarked.
    history.pushState({ place: "elsewhere" }, "");
    unmount();
    await act(() => new Promise((resolve) => setTimeout(resolve, STEP_OFF_MS * 2)));
    await settled();
    expect(place()).toBe("elsewhere");
  });

  it("takes over a step left marked from before a reload rather than adding another", async () => {
    // A panel's step on top of the screen's, its panel gone with the reload.
    history.pushState({ ...history.state, openPanels: ["from-before-1"] }, "");
    render(<Screen />);
    const length = history.length;
    click("open a");
    await settled();
    expect(history.length).toBe(length);
    expect(marks()).toHaveLength(1);
    expect(marks()[0]).not.toBe("from-before-1");
    await back();
    expect(isOpen("a")).toBe(false);
    expect(place()).toBe("screen");
  });

  it("closes a panel that takes a moment to close (waiting for its saves) once, and goes no further back", async () => {
    const close = vi.fn();
    function Slow() {
      const [opened, setOpened] = useState(true);
      useBackCloses(opened, () => {
        close();
        setTimeout(() => setOpened(false), 100);
      });
      return opened ? <div data-testid="panel-slow" /> : null;
    }
    render(<Slow />);
    await settled();
    await back();
    await waitFor(() => expect(screen.queryByTestId("panel-slow")).toBeNull());
    await act(() => new Promise((resolve) => setTimeout(resolve, STEP_OFF_MS * 2)));
    await settled();
    expect(close).toHaveBeenCalledTimes(1);
    expect(place()).toBe("screen");
  });

  it("adds one step for a panel open from the start, even in StrictMode (effects run twice)", async () => {
    const length = history.length;
    render(
      <StrictMode>
        <Panel name="x" opened onClose={() => undefined} />
      </StrictMode>
    );
    await settled();
    expect(history.length).toBe(length + 1);
    expect(marks()).toHaveLength(1);
  });
});
