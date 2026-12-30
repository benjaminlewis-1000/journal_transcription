import { vi } from "vitest";
import { api } from "../api/client";
import type { QueueItem } from "../components/review/QueueList";

/** Answers api.reviewNext (with `vi.mock("../api/client")`) as the server
 * would for a reviewer on their own: the next page in the queue the screen
 * was last given (api.reviewQueue's latest answer) that nobody has open,
 * after `after`, wrapping round to the start; with no `after`, the first.
 * The server's moves past other reviewers are left out here: the backend's
 * tests/test_review_order.py covers those. */
export function answerReviewNextFromQueue() {
  vi.mocked(api.reviewNext).mockImplementation(async (_projectId, after, skip = []) => {
    const answers = vi.mocked(api.reviewQueue).mock.results;
    const queue: QueueItem[] = answers.length ? ((await answers[answers.length - 1].value) ?? []) : [];
    const free = queue.filter((item) => !item.leased_by && item.page_id !== after && !skip.includes(item.page_id));
    const from = after ? queue.findIndex((item) => item.page_id === after) : -1;
    const next = queue.slice(from + 1).find((item) => free.includes(item)) ?? free[0];
    return next ? { page_id: next.page_id, notebook_label: next.notebook_label, seq: next.seq, reason: "next" } : { page_id: null };
  });
}
