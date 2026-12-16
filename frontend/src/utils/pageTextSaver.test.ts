import { afterEach, describe, expect, it, vi } from "vitest";
import { PageTextSaver, SavePayload, SaveStatus } from "./pageTextSaver";

type Call = { pageId: string; payload: SavePayload; resolve: () => void; reject: (err: unknown) => void };

// A send() whose every call stays pending until the test settles it.
function controllableSend() {
  const calls: Call[] = [];
  const send = vi.fn(
    (_projectId: string, pageId: string, payload: SavePayload) =>
      new Promise<void>((resolve, reject) => calls.push({ pageId, payload, resolve, reject }))
  );
  return { calls, send };
}

function httpError(message: string, status: number) {
  return Object.assign(new Error(message), { status });
}

const lines = (text: string) => [{ n: 1, text, new_paragraph: true }];
const flushMicrotasks = () => new Promise((r) => setTimeout(r, 0));

function makeSaver(send: ReturnType<typeof controllableSend>["send"]) {
  const statuses: SaveStatus[] = [];
  const conflicts: [string, string][] = [];
  const saver = new PageTextSaver(send, {
    onStatus: (s) => statuses.push(s),
    onConflict: (pageId, message) => conflicts.push([pageId, message]),
  });
  return { saver, statuses, conflicts };
}

afterEach(() => {
  vi.useRealTimers();
});

describe("PageTextSaver", () => {
  it("sends one save at a time, and only the newest version of a page", async () => {
    const { calls, send } = controllableSend();
    const { saver, statuses } = makeSaver(send);

    saver.enqueue("p1", "pg1", { lines: lines("a"), markReviewed: false });
    saver.enqueue("p1", "pg1", { lines: lines("ab"), markReviewed: false });
    saver.enqueue("p1", "pg1", { lines: lines("abc"), markReviewed: false });
    expect(send).toHaveBeenCalledTimes(1); // the rest wait for the first

    calls[0].resolve();
    await flushMicrotasks();
    expect(send).toHaveBeenCalledTimes(2);
    expect(calls[1].payload.lines[0].text).toBe("abc"); // "ab" was skipped

    calls[1].resolve();
    await flushMicrotasks();
    expect(send).toHaveBeenCalledTimes(2);
    expect(statuses[statuses.length - 1]).toBe("saved");
    expect(saver.hasUnsaved()).toBe(false);
  });

  it("keeps a pending mark-reviewed save marked reviewed when a newer autosave merges over it", async () => {
    const { calls, send } = controllableSend();
    const { saver } = makeSaver(send);

    saver.enqueue("p1", "pg0", { lines: lines("other page"), markReviewed: false }); // occupies the slot
    saver.enqueue("p1", "pg1", { lines: lines("final"), markReviewed: true });
    saver.enqueue("p1", "pg1", { lines: lines("final!"), markReviewed: false });

    calls[0].resolve();
    await flushMicrotasks();
    expect(calls[1].pageId).toBe("pg1");
    expect(calls[1].payload).toEqual({ lines: lines("final!"), markReviewed: true });
  });

  it("reports a 409 as a conflict, drops that page's saves without retrying, and carries on with other pages", async () => {
    const { calls, send } = controllableSend();
    const { saver, conflicts } = makeSaver(send);

    saver.enqueue("p1", "pg1", { lines: lines("a"), markReviewed: false });
    saver.enqueue("p1", "pg2", { lines: lines("x"), markReviewed: false });
    saver.enqueue("p1", "pg1", { lines: lines("ab"), markReviewed: false }); // queued behind pg1's in-flight save

    calls[0].reject(httpError("This page is currently being reviewed by Mom -- your change wasn't saved.", 409));
    await flushMicrotasks();

    expect(conflicts).toEqual([["pg1", "This page is currently being reviewed by Mom -- your change wasn't saved."]]);
    expect(send).toHaveBeenCalledTimes(2);
    expect(calls[1].pageId).toBe("pg2"); // pg1's newer version was dropped, not sent
    expect(saver.hasUnsaved("pg1")).toBe(false);
  });

  it("retries a network/server failure with backoff, keeping the newest text, until it saves", async () => {
    vi.useFakeTimers();
    const { calls, send } = controllableSend();
    const { saver, statuses } = makeSaver(send);

    saver.enqueue("p1", "pg1", { lines: lines("a"), markReviewed: false });
    calls[0].reject(new TypeError("Failed to fetch")); // no status: network error
    await vi.advanceTimersByTimeAsync(0);
    expect(statuses[statuses.length - 1]).toBe("retrying");
    expect(saver.hasUnsaved("pg1")).toBe(true);

    saver.enqueue("p1", "pg1", { lines: lines("ab"), markReviewed: false }); // typed more while waiting
    await vi.advanceTimersByTimeAsync(999);
    expect(send).toHaveBeenCalledTimes(1);
    await vi.advanceTimersByTimeAsync(1);
    expect(send).toHaveBeenCalledTimes(2);
    expect(calls[1].payload.lines[0].text).toBe("ab");

    calls[1].reject(httpError("Internal Server Error", 500));
    await vi.advanceTimersByTimeAsync(0);
    saver.retryNow(); // skips the 2s wait
    expect(send).toHaveBeenCalledTimes(3);
    calls[2].resolve();
    await vi.advanceTimersByTimeAsync(0);
    expect(statuses[statuses.length - 1]).toBe("saved");
    expect(saver.hasUnsaved()).toBe(false);
  });

  it("drops a permanent 4xx failure instead of letting it block later saves", async () => {
    const { calls, send } = controllableSend();
    const { saver, statuses } = makeSaver(send);

    saver.enqueue("p1", "pg1", { lines: lines("a"), markReviewed: false });
    saver.enqueue("p1", "pg2", { lines: lines("x"), markReviewed: false });
    calls[0].reject(httpError("page has no transcription run yet", 400));
    await flushMicrotasks();

    expect(statuses).toContain("failed");
    expect(saver.hasFailed("pg1")).toBe(true);
    expect(calls[1].pageId).toBe("pg2");

    // A later successful save of the same page clears the failure.
    calls[1].resolve();
    await flushMicrotasks();
    saver.enqueue("p1", "pg1", { lines: lines("a2"), markReviewed: false });
    calls[2].resolve();
    await flushMicrotasks();
    expect(saver.hasFailed()).toBe(false);
  });

  it("flush() resolves only once that page's saves have landed", async () => {
    const { calls, send } = controllableSend();
    const { saver } = makeSaver(send);
    let flushed = false;

    saver.enqueue("p1", "pg1", { lines: lines("a"), markReviewed: false });
    saver.enqueue("p1", "pg1", { lines: lines("ab"), markReviewed: false });
    saver.flush("pg1").then(() => (flushed = true));
    await expect(saver.flush("pg-other")).resolves.toBeUndefined(); // nothing pending for it

    calls[0].resolve();
    await flushMicrotasks();
    expect(flushed).toBe(false); // "ab" still in flight
    calls[1].resolve();
    await flushMicrotasks();
    expect(flushed).toBe(true);
  });

  it("bases each save on the version the page was loaded with, then on what the previous save returned", async () => {
    const send = vi.fn(async (_p: string, _id: string, payload: SavePayload, _base: string | undefined) => ({
      text_version: `after-${payload.lines[0].text}`,
    }));
    const saver = new PageTextSaver(send, { onStatus: () => undefined, onConflict: () => undefined });
    saver.setVersion("pg1", "loaded");

    saver.enqueue("p1", "pg1", { lines: lines("a"), markReviewed: false });
    await flushMicrotasks();
    saver.enqueue("p1", "pg1", { lines: lines("b"), markReviewed: false });
    await flushMicrotasks();

    expect(send.mock.calls.map((c) => c[3])).toEqual(["loaded", "after-a"]);
    expect(saver.versionOf("pg1")).toBe("after-b");
  });

  it("passes the kind of conflict along with a refused save", async () => {
    const { calls, send } = controllableSend();
    const codes: (string | undefined)[] = [];
    const saver = new PageTextSaver(send, { onStatus: () => undefined, onConflict: (_id, _msg, code) => codes.push(code) });

    saver.enqueue("p1", "pg1", { lines: lines("a"), markReviewed: false });
    calls[0].reject(Object.assign(httpError("changed somewhere else", 409), { code: "stale" }));
    await flushMicrotasks();

    expect(codes).toEqual(["stale"]);
  });
});
