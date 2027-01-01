// The review screen's one path for saving a page's line text (autosave
// on every edit, and "Save & mark reviewed"). Audit 2026-12-15 #17: those
// used to be independent fire-and-forget PUTs of the whole line array --
// with no error handling at all on autosave (a failure vanished), and no
// ordering (the api runs several worker processes, so two quick edits
// could land in either order and an older array could overwrite a newer
// one, including after "Save & mark reviewed").
//
// So: one request in flight at a time, across all pages. Each page keeps
// only its newest unsent version (in-between versions are skipped, since
// every PUT carries the whole array). Failures are classified:
//   - 409: another reviewer or another of this reviewer's windows holds
//     the page's review lease, or the page's text changed since this
//     window read it (see versions below). Not retried -- onConflict
//     (with the backend's X-Conflict code) lets the screen lock the page
//     and say which.
//   - other 4xx: a request that will never succeed as sent. Dropped and
//     reported (status "failed"), so it can't block every later save.
//   - anything else (network error, 5xx): kept and retried with backoff,
//     status "retrying", until it succeeds or retryNow() is called.
//
// Each save also says which version of the page's text it was edited
// from (base version): the one the page was loaded with (setVersion),
// then whatever each successful save returns. Saves are sent one at a
// time, so every save is based on the previous one's result.
//
// Each save's answer goes to onSaved too (the review screen shows the
// dates it brings back), saying whether a newer version of that page is
// still waiting to go: if one is, the answer shows the lines as they
// were, not as they are on screen.

import type { PageTextSaved } from "../api/client";

export type SaveLine = { n: number; text: string; new_paragraph: boolean };
export type SavePayload = { lines: SaveLine[]; markReviewed: boolean };
export type SaveStatus = "idle" | "saving" | "saved" | "retrying" | "failed";
export type SendFn = (
  projectId: string,
  pageId: string,
  payload: SavePayload,
  baseVersion: string | undefined
) => Promise<PageTextSaved | undefined | void>;

export interface SaverCallbacks {
  onStatus: (status: SaveStatus, detail: { pageId?: string; message?: string; retryInMs?: number }) => void;
  onConflict: (pageId: string, message: string, code: string | undefined) => void;
  // After each save that lands. `latest`: nothing newer for this page is
  // waiting to be sent, so `saved` describes the page as it is now.
  onSaved?: (pageId: string, saved: PageTextSaved | undefined, latest: boolean) => void;
}

const MAX_RETRY_MS = 30_000;

function httpStatus(err: unknown): number | undefined {
  const status = (err as { status?: unknown } | null)?.status;
  return typeof status === "number" ? status : undefined;
}

// A 409 from a page lease/text endpoint: this window can't change the
// page (backend _conflict in routers/pages.py -- the only 409s in the
// pages router). conflictCode says which kind.
export function isLeaseConflict(err: unknown): boolean {
  return httpStatus(err) === 409;
}

export function conflictCode(err: unknown): string | undefined {
  const code = (err as { code?: unknown } | null)?.code;
  return typeof code === "string" ? code : undefined;
}

function errorMessage(err: unknown): string {
  return err instanceof Error ? err.message : String(err);
}

type Pending = { projectId: string; payload: SavePayload };

export class PageTextSaver {
  // Insertion order is send order (Map preserves it).
  private pending = new Map<string, Pending>();
  private inFlight: string | null = null;
  private retryTimer: ReturnType<typeof setTimeout> | null = null;
  private attempt = 0;
  private waiters: { pageId?: string; resolve: () => void }[] = [];
  // Pages whose last save was dropped as a permanent ("failed") error --
  // cleared again by a later successful save of the same page.
  private failed = new Set<string>();
  // Each page's latest known text version (see the header comment).
  private versions = new Map<string, string>();

  constructor(
    private readonly send: SendFn,
    private readonly cb: SaverCallbacks
  ) {}

  enqueue(projectId: string, pageId: string, payload: SavePayload) {
    const existing = this.pending.get(pageId);
    // "Mark reviewed" is sticky: a newer autosave merged over a pending
    // mark-reviewed save must not quietly turn it back into a plain save.
    const markReviewed = payload.markReviewed || !!existing?.payload.markReviewed;
    this.pending.set(pageId, { projectId, payload: { lines: payload.lines, markReviewed } });
    this.pump();
  }

  /** Records the text version a page was just loaded with. */
  setVersion(pageId: string, version: string | null | undefined) {
    if (version) this.versions.set(pageId, version);
    else this.versions.delete(pageId);
  }

  versionOf(pageId: string): string | undefined {
    return this.versions.get(pageId);
  }

  /** True if anything (for one page, or any page) hasn't been saved yet. */
  hasUnsaved(pageId?: string): boolean {
    if (pageId === undefined) return this.pending.size > 0 || this.inFlight !== null;
    return this.pending.has(pageId) || this.inFlight === pageId;
  }

  /** True if a page's (or any page's) last save failed permanently. */
  hasFailed(pageId?: string): boolean {
    return pageId === undefined ? this.failed.size > 0 : this.failed.has(pageId);
  }

  /** Resolves once nothing for `pageId` (or for any page) is unsaved --
   * including when the last attempt was dropped (see hasFailed). */
  flush(pageId?: string): Promise<void> {
    if (!this.hasUnsaved(pageId)) return Promise.resolve();
    return new Promise((resolve) => this.waiters.push({ pageId, resolve }));
  }

  /** Skips the remaining backoff wait and tries again now. */
  retryNow() {
    if (this.retryTimer === null) return;
    clearTimeout(this.retryTimer);
    this.retryTimer = null;
    this.pump();
  }

  private settleWaiters() {
    const still: typeof this.waiters = [];
    for (const w of this.waiters) {
      if (this.hasUnsaved(w.pageId)) still.push(w);
      else w.resolve();
    }
    this.waiters = still;
  }

  private pump() {
    if (this.inFlight !== null || this.retryTimer !== null) return;
    const first = this.pending.entries().next();
    if (first.done) return;
    const [pageId, item] = first.value;
    this.pending.delete(pageId);
    this.inFlight = pageId;
    this.cb.onStatus("saving", { pageId });

    this.send(item.projectId, pageId, item.payload, this.versions.get(pageId)).then(
      (result) => {
        if (result && result.text_version) this.versions.set(pageId, result.text_version);
        this.inFlight = null;
        this.attempt = 0;
        this.failed.delete(pageId);
        try {
          this.cb.onSaved?.(pageId, result || undefined, !this.pending.has(pageId));
        } catch (err) {
          // A screen's mistake mustn't stop every later save.
          console.error(err);
        }
        this.settleWaiters();
        if (this.pending.size === 0) this.cb.onStatus("saved", { pageId });
        this.pump();
      },
      (err: unknown) => {
        this.inFlight = null;
        const status = httpStatus(err);
        if (status === 409) {
          // Anything newer for this page would bounce off the same lease.
          this.pending.delete(pageId);
          this.attempt = 0;
          this.settleWaiters();
          this.cb.onConflict(pageId, errorMessage(err), conflictCode(err));
          if (this.pending.size === 0) this.cb.onStatus("idle", {});
          this.pump();
          return;
        }
        if (status !== undefined && status >= 400 && status < 500 && status !== 408 && status !== 429) {
          this.attempt = 0;
          this.failed.add(pageId);
          this.settleWaiters();
          this.cb.onStatus("failed", { pageId, message: errorMessage(err) });
          this.pump();
          return;
        }
        // Transient: put it back at the front, unless a newer version of
        // this page was queued while it was in flight (that one wins, but
        // keeps a mark-reviewed from the failed attempt).
        const newer = this.pending.get(pageId);
        const merged: Pending = newer
          ? { projectId: newer.projectId, payload: { ...newer.payload, markReviewed: newer.payload.markReviewed || item.payload.markReviewed } }
          : item;
        this.pending.delete(pageId);
        this.pending = new Map([[pageId, merged], ...this.pending]);
        this.attempt += 1;
        const delay = Math.min(MAX_RETRY_MS, 1000 * 2 ** (this.attempt - 1));
        this.cb.onStatus("retrying", { pageId, message: errorMessage(err), retryInMs: delay });
        this.retryTimer = setTimeout(() => {
          this.retryTimer = null;
          this.pump();
        }, delay);
      }
    );
  }
}
