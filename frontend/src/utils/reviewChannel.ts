// Messages between one reviewer's review-screen windows in the same
// browser (BroadcastChannel: same origin, delivered to every *other*
// window, not the sender). The server already refuses any change from a
// window that doesn't hold a page's lease, on every request -- this is
// what lets a window find out *immediately* that it's lost a page, rather
// than on its next save, and lets a page move between windows without
// losing what the old one hadn't saved yet:
//
//   taken           -- "I hold this page now": any other window showing
//                      it locks at once.
//   reviewed        -- "I marked this page reviewed": other windows drop
//                      it from their queue.
//   released        -- "I let go of this page" (moved on, closed, idled
//                      out): a window that lost the page to this one
//                      takes it back and reloads it (see
//                      TranscriptionReview's tryResume).
//   handoff-request -- "I want this page": the window holding it answers
//   handoff-ack        with an ack, saves everything it has (including a
//   handoff-done       half-typed line), lets go, locks, and reports done.
//
// Windows in another browser or on another device never see these; for
// them the server's per-request check, plus each window re-checking its
// lease when it comes back to the front, does the same job a bit later.

export type ReviewMessage =
  | { type: "taken"; pageId: string; from: string }
  | { type: "reviewed"; pageId: string; from: string }
  | { type: "released"; pageId: string; from: string }
  | { type: "handoff-request"; pageId: string; from: string }
  | { type: "handoff-ack"; pageId: string; from: string; to: string }
  | { type: "handoff-done"; pageId: string; from: string; to: string; ok: boolean; message?: string };

type Outgoing = ReviewMessage extends infer M ? (M extends unknown ? Omit<M, "from"> : never) : never;

export type HandoffResult =
  | { kind: "released" } // the other window saved and let go
  | { kind: "no-answer" } // no window in this browser has it open (another device, or a window already gone)
  | { kind: "timed-out" } // a window answered but didn't finish in time
  | { kind: "refused"; message: string }; // the other window couldn't save its changes

export const CHANNEL_NAME = "journal-review";
// How long to wait for any window to answer a handoff request -- messages
// between windows arrive in milliseconds, so silence means nobody has it.
export const HANDOFF_ACK_WAIT_MS = 500;
// How long an answering window gets to save and let go (its own save
// wait is 10s; see TranscriptionReview's IDLE_FLUSH_WAIT_MS).
export const HANDOFF_DONE_WAIT_MS = 15_000;

export class ReviewChannel {
  private readonly ch: BroadcastChannel | null;
  private readonly listeners = new Set<(msg: ReviewMessage) => void>();

  constructor(private readonly windowId: string) {
    this.ch = typeof BroadcastChannel === "undefined" ? null : new BroadcastChannel(CHANNEL_NAME);
    if (this.ch) {
      this.ch.onmessage = (e: MessageEvent) => {
        const msg = e.data as ReviewMessage;
        if (!msg || typeof msg !== "object" || msg.from === this.windowId) return;
        this.listeners.forEach((listener) => listener(msg));
      };
    }
  }

  post(msg: Outgoing) {
    this.ch?.postMessage({ ...msg, from: this.windowId });
  }

  subscribe(listener: (msg: ReviewMessage) => void): () => void {
    this.listeners.add(listener);
    return () => {
      this.listeners.delete(listener);
    };
  }

  close() {
    this.listeners.clear();
    this.ch?.close();
  }

  /** Sends one message without a long-lived channel -- for a window
   * that's leaving (its screen's own channel may already be closed by
   * the time a release lands). */
  static announce(windowId: string, msg: Outgoing) {
    if (typeof BroadcastChannel === "undefined") return;
    const ch = new BroadcastChannel(CHANNEL_NAME);
    ch.postMessage({ ...msg, from: windowId });
    ch.close();
  }

  /** Asks whichever window of this browser holds `pageId` to save and let go. */
  requestHandoff(pageId: string): Promise<HandoffResult> {
    if (!this.ch) return Promise.resolve({ kind: "no-answer" });
    return new Promise((resolve) => {
      let timer: ReturnType<typeof setTimeout>;
      let acked = false;
      let unsubscribe: () => void = () => undefined;
      const finish = (result: HandoffResult) => {
        clearTimeout(timer);
        unsubscribe();
        resolve(result);
      };
      timer = setTimeout(() => finish({ kind: "no-answer" }), HANDOFF_ACK_WAIT_MS);
      unsubscribe = this.subscribe((msg) => {
        if (msg.pageId !== pageId || !("to" in msg) || msg.to !== this.windowId) return;
        if (msg.type === "handoff-ack" && !acked) {
          acked = true;
          clearTimeout(timer);
          timer = setTimeout(() => finish({ kind: "timed-out" }), HANDOFF_DONE_WAIT_MS);
        } else if (msg.type === "handoff-done") {
          finish(msg.ok ? { kind: "released" } : { kind: "refused", message: msg.message ?? "" });
        }
      });
      this.post({ type: "handoff-request", pageId });
    });
  }
}
