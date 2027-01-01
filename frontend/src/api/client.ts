const BASE = "/api";
// Same env var App.tsx uses for the logout link -- client-side fallback
// for a 401 that actually reaches the browser's JS at all (see below).
const AUTHELIA_URL = import.meta.env.VITE_AUTHELIA_URL ?? "https://auth.example.com";

// A failed request's Error, plus the HTTP status it failed with -- so a
// caller can tell "someone else holds this page" (409) from a network
// blip or a server error without parsing the message. Callers that only
// show `err.message` don't need to care; check `status` structurally
// (see utils/pageTextSaver.ts's isLeaseConflict) rather than with
// `instanceof`, which a test's vi.mock of this module would break.
export class ApiError extends Error {
  status: number;
  // For a 409 from the page lease/text endpoints, which kind of conflict
  // it is (the backend's X-Conflict header): "lease_held",
  // "lease_held_by_you", "not_awaiting_review" or "stale" -- see
  // routers/pages.py's _conflict.
  code?: string;
  constructor(message: string, status: number, code?: string) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.code = code;
  }
}

// A random id for this browser window (fresh on every load, so a reload
// or a duplicated tab is a new window), sent with every request. A page's
// review lease belongs to one window, not just one person: the same
// reviewer with a page open in two windows would otherwise have both
// saving whole-page line arrays over each other. getRandomValues rather
// than randomUUID, which only exists on https/localhost.
export const REVIEW_WINDOW_ID = Array.from(crypto.getRandomValues(new Uint8Array(16)), (b) =>
  b.toString(16).padStart(2, "0")
).join("");

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(`${BASE}${path}`, {
    ...init,
    headers: { "Content-Type": "application/json", "X-Review-Window": REVIEW_WINDOW_ID, ...init?.headers },
  });
  if (!res.ok) {
    if (res.status === 401) {
      // The API checks every request with Authelia itself, and nginx
      // asks only for the app's page (audit #14), so this is the
      // ordinary way back to the login once a session ends with the app
      // open: every API call after that is refused here. Also catches a
      // stale cached copy of the page that skipped nginx's own check.
      // Redirects the same way nginx's @error401 does.
      window.location.href = `${AUTHELIA_URL}/?rd=${encodeURIComponent(window.location.href)}`;
      throw new Error("Not authenticated");
    }
    const text = await res.text();
    let detail: string | undefined;
    try {
      const parsed = JSON.parse(text).detail;
      if (typeof parsed === "string") detail = parsed;
    } catch {
      // not a {"detail": "..."} body -- fall through to the raw-text form
    }
    const method = (init?.method ?? "GET").toUpperCase();
    if (res.status === 403 && method === "GET") {
      // Authenticated, just not allowed to *load* this -- most commonly
      // the Authelia session belongs to someone without access to this
      // project. A generic error toast leaves no obvious way out short of
      // knowing to go find the Authelia logout URL by hand, so land on a
      // dedicated page offering to log out and sign back in as someone
      // else instead.
      window.location.href = `/forbidden?detail=${encodeURIComponent(detail ?? "Forbidden")}&from=${encodeURIComponent(
        window.location.pathname + window.location.search
      )}`;
      throw new Error(detail ?? "Forbidden");
    }
    // A refused action (a 403 on anything but loading) is one button this
    // person's role doesn't allow: an ordinary error for the screen to
    // show, and they stay where they are. It used to send the whole app
    // to /forbidden, so an editor drawing a picture box on the reading
    // screen was thrown out of it (audit #33).
    throw new ApiError(
      detail ?? (res.status === 403 ? "You don't have permission to do that." : `${method} ${path} failed: ${res.status} ${text}`),
      res.status,
      res.headers.get("X-Conflict") ?? undefined
    );
  }
  if (res.headers.get("content-type")?.includes("application/json")) {
    return res.json() as Promise<T>;
  }
  return undefined as T;
}

export interface Project {
  id: string;
  name: string;
  source_type: "drive" | "local";
  source_path_or_folder_id: string;
  // Captured once from the Drive folder picker at selection time --
  // meaningless for source_type "local" (the path itself is already
  // human-readable). Null for a Drive project created/edited before
  // this field existed, until it's next re-picked.
  source_display_name?: string | null;
  grouping_rule: string;
  languages: string[];
  archived: boolean;
  // Review progress, from the project list only: pages marked reviewed
  // or set aside (deferred), out of all pages in the project.
  pages_done?: number | null;
  pages_total?: number | null;
  // The asking person's role here (owner when it's their own admin
  // project), so screens can leave out what it doesn't allow -- see
  // utils/projectRole.ts. The api still refuses those either way.
  my_role?: ProjectRole | null;
  // Whether this person may manage it: edit it, add or remove its members
  // (its own admin). Members is offered only then.
  can_manage?: boolean | null;
}

// Someone known to the app: they've logged in, or been added by username
// before their first login.
export interface AppUser {
  id: string;
  auth_subject: string;
  display_name: string;
  is_admin: boolean;
}

// One person in a project, for the admin screen's Members tab.
export interface ProjectMemberInfo {
  user_id: string;
  auth_subject: string;
  display_name: string;
  role: ProjectRole;
  // The admin who owns the project: they can do everything in it with or
  // without a role, so there's no role or Remove to offer for them.
  project_admin: boolean;
}

export type ProjectRole = "owner" | "editor" | "viewer";

export interface IngestStatus {
  id: string;
  status: "running" | "done" | "failed";
  phase: "listing" | "adding" | "scoring" | "done";
  total_files: number | null;
  processed_files: number;
  added_count: number;
  changed_files: string[];
  error: string | null;
  started_at: string;
  finished_at: string | null;
}

export interface Notebook {
  id: string;
  label: string;
  layout: "single" | "spread" | "mixed";
  has_reviewed_pages: boolean;
}

export interface SplitQueueItem {
  scan_id: string;
  notebook_id: string;
  notebook_label: string;
  filename: string;
  kind: "spread" | "single";
  split_x: number | null;
  split_x_bottom: number | null;
  score: number | null;
  width: number | null;
  rotation: number;
  // Only ever set for kind === "single" -- a spread's Pages don't exist
  // until it's approved, so there's nothing to defer yet (see
  // approveSplit's deferLeft/deferRight instead).
  page_id: string | null;
  deferred: boolean;
  // Set by the worker's originals check: the scan's original file is
  // "missing", or "changed" since ingest. See OriginalProblem.
  original_problem?: OriginalProblem;
}

export type OriginalProblem = "missing" | "changed" | null;

/** Settings' "Check it works" result. `usage_limit`: claude -p signed in
 * but hit a plan limit -- not a credential problem; cli auto-submit
 * resumes by itself once it resets. */
export interface ClaudeCliCheck {
  ok: boolean;
  detail: string | null;
  usage_limit?: boolean;
}

// Read-only context around a page on the review screen (backend
// app/services/page_neighbors.py): the last words of the page before and
// the first words of the page after, so a reviewer can tell whether the
// first line carries on the previous page's sentence.
export interface PageNeighbor {
  page_seq: number;
  text: string | null;
  cut: boolean; // more of that page beyond these words
  source: "reviewed" | "transcribed" | "ocr" | "none";
}

export interface PageNeighbors {
  previous: PageNeighbor | null; // null: first page of the notebook
  next: PageNeighbor | null; // null: last page of the notebook
}

export interface ReviewLine {
  n: number; // float -- an inserted line (see insertLine below) sits at a fractional n between two real lines
  text: string;
  new_paragraph: boolean;
  y: number | null; // best-effort vertical anchor on the page image (OCR-matched), or interpolated
  inserted?: boolean; // true for a line added by a human, never part of the model's own transcription
}

export interface DateMarker {
  id: string;
  line_n: number;
  date: string; // ISO yyyy-mm-dd
  raw_text: string | null;
}

export interface DateCandidate {
  line_n: number;
  raw: string;
  iso: string | null; // null when confidence is "ambiguous" -- see ambiguous_isos
  confidence: "high" | "ambiguous";
  ambiguous_isos: string[] | null;
  weekday_note: string | null; // set when the line also names a weekday that doesn't match the calendar for `iso`
}

// A save's answer (PUT .../text, see utils/pageTextSaver.ts): the new text
// version, which the next save is based on, and the dates the saved lines
// show (as ReviewPage.date_candidates), so a date just typed or fixed gets
// its suggestion without opening the page again.
export interface PageTextSaved {
  ok?: true;
  text_version?: string | null;
  date_candidates?: DateCandidate[];
}

export interface ReviewFlag {
  id: string;
  line: number;
  text: string;
  alts: string[];
  reason: string;
  status: string; // open|accepted|edited
  kind: string; // uncertain|awkward|struck|non_english
  lang: string | null; // ISO 639-1, set on a non_english flag or any flag a human tagged with a language
  bbox: { x0: number; y0: number; x1: number; y1: number } | null;
  bbox_approx: boolean; // true when bbox is a word-count position estimate, not a confirmed OCR text match
}

export interface PageBreak {
  offset: number; // character index into Entry.text
  page_seq: number | null;
}

export interface EntrySegment {
  page_id: string;
  page_seq: number;
  start_line: number | null;
  end_line: number | null;
  text: string;
  // The page's text version when read -- sent back with an edit so it's
  // refused if the page changed since (see updateLineRange).
  text_version?: string | null;
}

// A box drawn on a page's picture (backend PagePicture), in the
// picture's own pixels -- that part of the page is shown alongside the
// text in the reader and every export.
export interface PictureBox {
  id: string;
  x0: number;
  y0: number;
  x1: number;
  y1: number;
}

export interface EntryPicture {
  offset: number; // char index into Entry.text
  picture_id: string;
  page_id: string;
  page_seq: number | null;
}

export function pictureImageUrl(projectId: string, pageId: string, pictureId: string): string {
  return `${BASE}/projects/${projectId}/pages/${pageId}/pictures/${pictureId}/image`;
}

export interface Entry {
  id: string;
  date: string | null; // ISO yyyy-mm-dd
  date_source: string; // header|inferred|manual
  text: string;
  // Assessment-only (see backend Entry.page_breaks) -- where one page's
  // contribution ends and the next begins, for an optional visual
  // marker in the reader. Never affects any exported output.
  page_breaks: PageBreak[] | null;
  // Where each boxed picture goes in `text` (backend Entry.pictures):
  // part of the output, shown alongside the text, never instead of it.
  pictures: EntryPicture[];
  // One per page this entry draws from, each with that page's own
  // resolved text -- edit one in isolation via updateLineRange instead
  // of editing the entry's combined, derived `text` directly.
  segments: EntrySegment[];
}

export interface FailedPageItem {
  page_id: string;
  // Which step gave up on the page: its transcription, or Vision OCR
  // (audit #10). A page can be listed once for each.
  kind: "transcription" | "vision";
  notebook_id: string;
  notebook_label: string;
  seq: number;
  attempts: number;
  last_error: string | null;
}

export interface DeferredPageItem {
  page_id: string;
  notebook_id: string;
  notebook_label: string;
  seq: number;
  include_image: boolean;
}

export interface ReviewPage {
  page_id: string;
  status: string;
  scan_filename?: string;
  original_problem?: OriginalProblem;
  original_problem_note?: string | null;
  // Changes on every write to the page's text. Each save says which
  // version it was based on and is refused (409 "stale") if the text has
  // changed since -- see utils/pageTextSaver.ts.
  text_version?: string | null;
  // A fingerprint of everything shown for the page (text, flags, date
  // markers) -- tells whether a prefetched copy is still current.
  review_version?: string | null;
  lines: ReviewLine[];
  flags: ReviewFlag[];
  model: string | null;
  engine: string | null;
  date_markers?: DateMarker[];
  date_candidates?: DateCandidate[];
  // Which journal this is and its seq there (counting from 0: shown
  // counted from 1, see utils/pageNumber.ts), as this project shows it.
  notebook_label?: string;
  seq?: number;
}

// The page the review screen should open next, from the server
// (routers/pages.py's review_next, app/services/review_order.py).
export interface NextReviewPage {
  // Null when every waiting page is open somewhere else.
  page_id: string | null;
  notebook_label?: string;
  seq?: number;
  // "next": the next free page after your place. "caught_up": you reached
  // another reviewer's place, so you've moved to the middle of the longest
  // stretch nobody is working on. "spread": your first page here, placed
  // away from the others reviewing.
  reason?: "next" | "caught_up" | "spread";
}

export const api = {
  listProjects: () => request<Project[]>("/projects"),
  getProject: (projectId: string) => request<Project>(`/projects/${projectId}`),
  createProject: (body: Omit<Project, "id" | "archived">) =>
    request<Project>("/projects", { method: "POST", body: JSON.stringify(body) }),
  updateProject: (projectId: string, updates: Partial<Omit<Project, "id" | "archived">>) =>
    request<Project>(`/projects/${projectId}`, { method: "PATCH", body: JSON.stringify(updates) }),
  // confirmName must exactly match the project's current name -- enforced
  // server-side too (not just this type-to-confirm UI), since this is a
  // real, irreversible delete of the project and everything under it.
  deleteProject: (projectId: string, confirmName: string) =>
    request(`/projects/${projectId}?confirm_name=${encodeURIComponent(confirmName)}`, { method: "DELETE" }),
  // Starts ingest in the background and returns right away -- poll
  // ingestStatus() for its live phase/counts rather than waiting on this.
  // `ifNotRecent`: the projects page asking on opening (audit #45) -- the
  // server skips it ("skipped") if a check succeeded in the last 10 minutes.
  triggerIngest: (projectId: string, opts?: { ifNotRecent?: boolean }) =>
    request<{ ingest_run_id: string; already_running?: boolean; skipped?: boolean }>(
      `/projects/${projectId}/ingest${opts?.ifNotRecent ? "?if_not_recent=true" : ""}`,
      { method: "POST" }
    ),
  ingestStatus: (projectId: string) => request<IngestStatus | null>(`/projects/${projectId}/ingest-status`),

  listNotebooks: (projectId: string) => request<Notebook[]>(`/projects/${projectId}/notebooks`),
  splitQueue: (projectId: string) => request<SplitQueueItem[]>(`/projects/${projectId}/scans/split-queue`),

  approveSplit: (projectId: string, scanId: string, deferLeft = false, deferRight = false) =>
    request(`/projects/${projectId}/scans/${scanId}/approve-split`, {
      method: "POST",
      body: JSON.stringify({ defer_left: deferLeft, defer_right: deferRight }),
    }),
  approveSingle: (projectId: string, scanId: string) =>
    request(`/projects/${projectId}/scans/${scanId}/approve-single`, { method: "POST" }),
  // Marks (or unmarks) a page as not journal content worth transcribing
  // -- a cover, a doodle, etc. Also sets include_image, since the whole
  // point of deferring is to still show the image somewhere.
  deferPage: (projectId: string, pageId: string, deferred: boolean) =>
    request<{ ok: boolean; deferred: boolean; include_image: boolean }>(`/projects/${projectId}/pages/${pageId}/defer`, {
      method: "POST",
      body: JSON.stringify({ deferred }),
    }),
  // Independent of deferPage -- lets a normally-transcribed page opt
  // into showing its image too ("inset image").
  setIncludeImage: (projectId: string, pageId: string, includeImage: boolean) =>
    request<{ ok: boolean; include_image: boolean }>(`/projects/${projectId}/pages/${pageId}/include-image`, {
      method: "POST",
      body: JSON.stringify({ include_image: includeImage }),
    }),
  deferredPages: (projectId: string) => request<DeferredPageItem[]>(`/projects/${projectId}/pages/deferred`),
  failedPages: (projectId: string) => request<FailedPageItem[]>(`/projects/${projectId}/pages/failed`),
  retryTranscription: (projectId: string, pageId: string) =>
    request<{ ok: boolean }>(`/projects/${projectId}/pages/${pageId}/retry-transcription`, { method: "POST" }),
  retryVisionOcr: (projectId: string, pageId: string) =>
    request<{ ok: boolean }>(`/projects/${projectId}/pages/${pageId}/retry-vision-ocr`, { method: "POST" }),
  approveRow: (projectId: string, scanIds: string[]) =>
    request(`/projects/${projectId}/scans/approve-row`, { method: "POST", body: JSON.stringify(scanIds) }),
  unapproveSplit: (projectId: string, scanId: string) =>
    request(`/projects/${projectId}/scans/${scanId}/unapprove-split`, { method: "POST" }),
  fixSplit: (projectId: string, scanId: string, splitX: number, splitXBottom?: number | null) =>
    request(`/projects/${projectId}/scans/fix-split`, {
      method: "POST",
      body: JSON.stringify({ scan_id: scanId, split_x: splitX, split_x_bottom: splitXBottom ?? null }),
    }),
  fixRotation: (projectId: string, scanId: string, rotation: number) =>
    request(`/projects/${projectId}/scans/fix-rotation`, {
      method: "POST",
      body: JSON.stringify({ scan_id: scanId, rotation }),
    }),
  fixLayout: (projectId: string, scanId: string, isSpread: boolean) =>
    request<{ ok: boolean; is_spread: boolean }>(`/projects/${projectId}/scans/fix-layout`, {
      method: "POST",
      body: JSON.stringify({ scan_id: scanId, is_spread: isSpread }),
    }),

  readyCount: (projectId: string, notebookId?: string) =>
    request<{ ready: number; deferred: number; reviewed_ready: number; min_pages: number; transcription_enabled: boolean }>(
      `/projects/${projectId}/batches/ready-count${notebookId ? `?notebook_id=${notebookId}` : ""}`
    ),
  // Two distinct response shapes, depending on the project's configured
  // engine (journal_default_engine) -- a batch submit (async: "batches"
  // ids, nothing transcribed yet) or a claude -p submit (synchronous:
  // "done"/"skipped" pages, already transcribed by the time this
  // resolves). `held` is common to both -- neither shape's gate was met.
  submitBatch: (projectId: string, options: { notebookId?: string; force?: boolean } = {}) => {
    const params = new URLSearchParams();
    if (options.notebookId) params.set("notebook_id", options.notebookId);
    if (options.force) params.set("force", "true");
    const qs = params.toString();
    return request<
      | { batches: string[]; pages: number; held?: boolean; min_pages?: number; auto_aged?: boolean }
      | { done: number; skipped: number; pages: number; held?: boolean; min_pages?: number; usage_limit_hit?: boolean }
      // claude -p: answered at once, the pages sent after (audit #39).
      | { sending: number; engine: "cli"; held?: undefined }
    >(`/projects/${projectId}/batches/submit${qs ? `?${qs}` : ""}`, { method: "POST" });
  },

  reviewQueue: (projectId: string, notebookId?: string) =>
    request<
      {
        page_id: string;
        open_flags: number;
        model: string | null;
        // Optional (rather than always-present-but-nullable) so every
        // existing call site/test fixture that predates page leases
        // doesn't need updating just to add `null, null` -- openPage and
        // the queue sidebar both already treat a missing leased_by the
        // same as an explicit null.
        leased_by?: string | null;
        leased_by_name?: string | null;
        // Leased by this very window (see REVIEW_WINDOW_ID) -- a page
        // leased_by the same user but not leased_here is open in one of
        // their other windows.
        leased_here?: boolean;
        // Which journal and page (see ReviewPage).
        notebook_label?: string;
        seq?: number;
      }[]
    >(`/projects/${projectId}/pages/review-queue${notebookId ? `?notebook_id=${notebookId}` : ""}`),
  // Which page to open next: the next one nobody has open after `after`
  // (the page being left), or with none, after this reviewer's last
  // reviewed page -- moved elsewhere if that's caught up with another
  // reviewer. `skip`: pages just refused. Only says which; opening it
  // still takes its lease.
  reviewNext: (projectId: string, after: string | null, skip: string[] = []) => {
    const params = new URLSearchParams();
    if (after) params.set("after", after);
    skip.forEach((id) => params.append("skip", id));
    const qs = params.toString();
    return request<NextReviewPage>(`/projects/${projectId}/pages/review-next${qs ? `?${qs}` : ""}`);
  },
  getPage: (projectId: string, pageId: string) => request<ReviewPage>(`/projects/${projectId}/pages/${pageId}`),
  listPictures: (projectId: string, pageId: string) => request<PictureBox[]>(`/projects/${projectId}/pages/${pageId}/pictures`),
  // `box.id` is made by the browser, so sending the same create twice makes one box.
  createPicture: (projectId: string, pageId: string, box: PictureBox) =>
    request<PictureBox>(`/projects/${projectId}/pages/${pageId}/pictures`, { method: "POST", body: JSON.stringify(box) }),
  updatePicture: (projectId: string, pageId: string, box: PictureBox) =>
    request<PictureBox>(`/projects/${projectId}/pages/${pageId}/pictures/${box.id}`, {
      method: "PUT",
      body: JSON.stringify({ x0: box.x0, y0: box.y0, x1: box.x1, y1: box.y1 }),
    }),
  deletePicture: (projectId: string, pageId: string, pictureId: string) =>
    request<{ ok: boolean }>(`/projects/${projectId}/pages/${pageId}/pictures/${pictureId}`, { method: "DELETE" }),
  pageNeighbors: (projectId: string, pageId: string) =>
    request<PageNeighbors>(`/projects/${projectId}/pages/${pageId}/neighbors`),
  // Acquires the review-screen lease on a page for this window, or
  // refreshes it if this window already holds it -- throws a 409 if
  // another reviewer has it ("lease_held"), another of this reviewer's
  // windows has it ("lease_held_by_you"; `takeOver` moves it here), or the
  // page isn't waiting for review any more ("not_awaiting_review"). See
  // app/routers/pages.py's acquire_lease for why the conflict can never
  // actually race: the DB update itself is the lock. Returns the page's
  // current text version.
  acquirePageLease: (projectId: string, pageId: string, takeOver = false) =>
    request<{ ok: true; text_version?: string | null; review_version?: string | null }>(
      `/projects/${projectId}/pages/${pageId}/lease${takeOver ? "?take_over=true" : ""}`,
      { method: "POST" }
    ),
  releasePageLease: (projectId: string, pageId: string) =>
    request<{ ok: true }>(`/projects/${projectId}/pages/${pageId}/lease/release`, { method: "POST" }),
  // For the tab-close/navigate-away release only -- same sendBeacon
  // reasoning as heartbeatBeacon above. sendBeacon can't set headers, so
  // the window id goes in the query string instead.
  releasePageLeaseBeacon: (projectId: string, pageId: string) => {
    const url = `${BASE}/projects/${projectId}/pages/${pageId}/lease/release?window=${REVIEW_WINDOW_ID}`;
    if (navigator.sendBeacon) {
      navigator.sendBeacon(url);
    } else {
      fetch(url, { method: "POST", keepalive: true }).catch(() => undefined);
    }
  },
  // `baseVersion`: the page text version these lines were edited from
  // (ReviewPage.text_version, then each save's returned text_version).
  updatePageText: (
    projectId: string,
    pageId: string,
    lines: { n: number; text: string; new_paragraph: boolean }[],
    markReviewed: boolean = true,
    baseVersion?: string | null
  ) =>
    request<PageTextSaved | undefined>(`/projects/${projectId}/pages/${pageId}/text`, {
      method: "PUT",
      body: JSON.stringify({ lines, mark_reviewed: markReviewed, base_version: baseVersion ?? null }),
    }),
  // Edit-in-place from the reading screen -- replaces just one entry
  // segment's worth of a page's lines (start_line/end_line must be
  // exactly that segment's own bounds, see Entry.segments) rather than
  // the whole page, and re-stitches server-side so the entry reflects
  // it immediately.
  updateLineRange: (
    projectId: string,
    pageId: string,
    startLine: number | null,
    endLine: number | null,
    text: string,
    baseVersion?: string | null
  ) =>
    request<{ ok: boolean; text_version?: string | null }>(`/projects/${projectId}/pages/${pageId}/line-range`, {
      method: "PUT",
      body: JSON.stringify({ start_line: startLine, end_line: endLine, text, base_version: baseVersion ?? null }),
    }),
  // Creating a marker on a line_n that already has one replaces it --
  // same endpoint serves both "confirm this candidate" and "edit this
  // marker".
  createDateMarker: (projectId: string, pageId: string, lineN: number, date: string, rawText?: string) =>
    request<DateMarker>(`/projects/${projectId}/pages/${pageId}/date-markers`, {
      method: "POST",
      body: JSON.stringify({ line_n: lineN, date, raw_text: rawText ?? null }),
    }),
  deleteDateMarker: (projectId: string, pageId: string, markerId: string) =>
    request(`/projects/${projectId}/pages/${pageId}/date-markers/${markerId}`, { method: "DELETE" }),
  resolveFlag: (
    projectId: string,
    pageId: string,
    spanId: string,
    // `clearLang` removes the span's language tag (`lang` can only set one).
    resolution: { acceptAlt?: number; customText?: string; lang?: string; clearLang?: boolean } = {}
  ) =>
    request(`/projects/${projectId}/pages/${pageId}/flags/${spanId}/resolve`, {
      method: "POST",
      body: JSON.stringify({
        accept_alt: resolution.acceptAlt ?? null,
        custom_text: resolution.customText ?? null,
        lang: resolution.lang ?? null,
        clear_lang: resolution.clearLang ?? false,
      }),
    }),
  // Tags a word/phrase as intentionally non-English independent of any
  // existing flag -- works on a word the model never flagged for
  // anything at all (its own non_english detection missing a real case,
  // confirmed on a real page: a Portuguese word that also happens to be
  // a valid English word, read as English out of context).
  createNonEnglishFlag: (projectId: string, pageId: string, line: number, text: string, lang: string) =>
    request<ReviewFlag>(`/projects/${projectId}/pages/${pageId}/flags/non-english`, {
      method: "POST",
      body: JSON.stringify({ line, text, lang }),
    }),

  listEntries: (projectId: string, notebookId: string) =>
    request<Entry[]>(`/projects/${projectId}/notebooks/${notebookId}/entries`),
  stitch: (projectId: string, notebookId: string, dryRun = false) =>
    request<{ entries: number; dry_run: boolean }>(`/projects/${projectId}/notebooks/${notebookId}/stitch?dry_run=${dryRun}`, {
      method: "POST",
    }),

  // null = time spent on admin tasks (Admin panel / Settings), not inside a project.
  heartbeat: (projectId: string | null) =>
    request("/activity/heartbeat", { method: "POST", body: JSON.stringify({ project_id: projectId }) }),

  // For the tab-hide/page-unload heartbeat only: a normal fetch can be
  // killed mid-flight when the tab closes, so this uses
  // navigator.sendBeacon (the standard fire-and-forget mechanism browsers
  // guarantee gets attempted even as the page is torn down), falling back
  // to a keepalive fetch where sendBeacon isn't available. Fire-and-forget
  // by design -- there's no response to read, nothing to retry.
  heartbeatBeacon: (projectId: string | null) => {
    const body = JSON.stringify({ project_id: projectId });
    const url = `${BASE}/activity/heartbeat`;
    if (navigator.sendBeacon) {
      navigator.sendBeacon(url, new Blob([body], { type: "application/json" }));
    } else {
      fetch(url, { method: "POST", headers: { "Content-Type": "application/json" }, body, keepalive: true }).catch(
        () => undefined
      );
    }
  },

  me: () => request<{ id: string; auth_subject: string; display_name: string; is_admin: boolean; timezone: string }>("/me"),
  updateMyPreferences: (updates: { timezone?: string }) =>
    request<{ id: string; auth_subject: string; display_name: string; is_admin: boolean; timezone: string }>("/me", {
      method: "PATCH",
      body: JSON.stringify(updates),
    }),

  setupStatus: () =>
    request<
      {
        id: string;
        severity: "error" | "warning";
        title: string;
        detail: string;
        steps: string[];
        action: { label: string; to: string } | { label: string; post: string; confirm: string } | null;
      }[]
    >("/admin/setup-status"),
  // A setup issue's own fix, e.g. sending an unconfirmed upload's pages again.
  runSetupAction: (path: string) => request<unknown>(path, { method: "POST" }),

  listUsers: () => request<AppUser[]>("/admin/users"),
  // A project's members, for its own admin only (anyone else is refused).
  listMembers: (projectId: string) => request<ProjectMemberInfo[]>(`/admin/projects/${projectId}/members`),
  preassignUser: (authSubject: string, displayName?: string) =>
    request(`/admin/users/preassign?auth_subject=${encodeURIComponent(authSubject)}${displayName ? `&display_name=${encodeURIComponent(displayName)}` : ""}`, {
      method: "POST",
    }),
  addMember: (projectId: string, authSubject: string, role: string) =>
    request(`/admin/projects/${projectId}/members`, {
      method: "POST",
      body: JSON.stringify({ auth_subject: authSubject, role }),
    }),
  removeMember: (projectId: string, userId: string) =>
    request(`/admin/projects/${projectId}/members/${userId}`, { method: "DELETE" }),
  // Raw per-session rows with real start/end timestamps (not pre-bucketed
  // into days) -- project_id is null for time spent on admin tasks
  // (Admin/Settings), not inside a project. See UsageReport.tsx for the
  // day/week/month/total rollups computed from these client-side.
  usageReport: (projectId?: string) =>
    request<{ user_id: string; project_id: string | null; started_at: string; last_seen_at: string; seconds_active: number }[]>(
      `/admin/usage${projectId ? `?project_id=${projectId}` : ""}`
    ),
  // Same shape as usageReport, but scoped to the caller's own sessions
  // -- no admin role required.
  myUsage: () =>
    request<{ user_id: string; project_id: string | null; started_at: string; last_seen_at: string; seconds_active: number }[]>(
      "/me/usage"
    ),
  // actor_auth_subject and target are already human-readable (Authelia
  // username / project name), resolved server-side -- not raw ids.
  auditLog: () =>
    request<{ id: string; actor_auth_subject: string; action: string; target: string; created_at: string }[]>(
      "/admin/audit-log"
    ),

  getSettings: () =>
    request<{
      authelia_user_header: string;
      authelia_groups_header: string;
      authelia_email_header: string;
      journal_admin_group: string;
      google_auth_mode: "service_account" | "oauth";
      google_service_account_file: string;
      google_service_account_present: boolean;
      google_oauth_client_secret_file: string;
      google_oauth_client_secret_present: boolean;
      google_oauth_token_cache: string;
      google_oauth_token_present: boolean;
      anthropic_api_key_set: boolean;
      anthropic_api_key_last4: string | null;
      claude_credentials_present: boolean;
      journal_default_engine: "batch" | "cli";
      journal_default_model: string;
      google_vision_enabled: boolean;
      transcription_enabled: boolean;
      batch_min_pages: number;
      cli_max_calls_per_5h: number | null;
      cli_max_calls_per_day: number | null;
      cli_max_calls_per_week: number | null;
      cli_week_reset_day: string;
      cli_week_reset_time: string;
      cli_timezone: string;
      cli_heartbeat_interval_hours: number | null;
      cli_last_heartbeat_at: string | null;
      cli_credential_error: string | null;
    }>("/admin/settings"),

  updateSettings: (updates: Record<string, unknown>) =>
    request<{
      authelia_user_header: string;
      authelia_groups_header: string;
      authelia_email_header: string;
      journal_admin_group: string;
      google_auth_mode: "service_account" | "oauth";
      google_service_account_file: string;
      google_service_account_present: boolean;
      google_oauth_client_secret_file: string;
      google_oauth_client_secret_present: boolean;
      google_oauth_token_cache: string;
      google_oauth_token_present: boolean;
      anthropic_api_key_set: boolean;
      anthropic_api_key_last4: string | null;
      claude_credentials_present: boolean;
      journal_default_engine: "batch" | "cli";
      journal_default_model: string;
      google_vision_enabled: boolean;
      transcription_enabled: boolean;
      batch_min_pages: number;
      cli_max_calls_per_5h: number | null;
      cli_max_calls_per_day: number | null;
      cli_max_calls_per_week: number | null;
      cli_week_reset_day: string;
      cli_week_reset_time: string;
      cli_timezone: string;
      cli_heartbeat_interval_hours: number | null;
      cli_last_heartbeat_at: string | null;
      cli_credential_error: string | null;
      canceled_batches?: string[];
    }>("/admin/settings", { method: "PUT", body: JSON.stringify(updates) }),

  checkGoogleApiStatus: () =>
    request<{
      drive: { enabled: boolean; detail: string | null };
      vision: { enabled: boolean; detail: string | null };
    }>("/admin/settings/google-api-status"),

  checkAnthropicApiStatus: () =>
    request<{ valid: boolean; detail: string | null }>("/admin/settings/anthropic-api-status"),

  cliUsage: () =>
    request<{ windows: { window: "5h" | "day" | "week"; used: number; max: number | null; resets_at: string }[] }>(
      "/admin/settings/cli-usage"
    ),

  // Uploads the `~/.claude/.credentials.json` a normal, interactive
  // `claude login` on the admin's own machine produces -- see
  // claude_cli/app.py's docstring for why this replaced a Connect-button
  // flow that tried to drive that login headlessly.
  uploadClaudeCredential: async (file: File) => {
    const body = new FormData();
    body.append("file", file);
    const res = await fetch(`${BASE}/admin/settings/claude-credential`, { method: "POST", body });
    if (!res.ok) throw new Error(`upload failed: ${res.status} ${await res.text()}`);
    return res.json();
  },

  // Runs one real `claude -p` call through claude_cli to confirm the
  // uploaded credential actually works -- `claude auth status` alone
  // isn't trustworthy (see claude_cli/app.py's /verify docstring).
  checkClaudeCli: () => request<ClaudeCliCheck>("/admin/settings/claude-cli/check", { method: "POST" }),

  // Returns `{ configured: false }` on a 503 (no credentials set up yet)
  // instead of throwing, so the folder picker can show its own inline
  // "not configured" state rather than a generic error.
  listDriveFolders: async (
    parentId?: string
  ): Promise<{ configured: true; folders: { id: string; name: string }[] } | { configured: false }> => {
    const res = await fetch(`${BASE}/admin/drive/folders${parentId ? `?parent_id=${parentId}` : ""}`);
    if (res.status === 503) return { configured: false };
    if (!res.ok) throw new Error(`GET /admin/drive/folders failed: ${res.status} ${await res.text()}`);
    return { configured: true, folders: await res.json() };
  },

  // `acknowledgedSharedCredential` must be true -- the backend 400s
  // otherwise (see app/routers/settings.py). This credential is used for
  // every project this admin creates and everyone invited into them, not
  // scoped per-project or per-person, so the caller must have confirmed
  // that with the admin first (see CredentialShareAcknowledgment.tsx).
  uploadGoogleCredential: async (
    kind: "service_account" | "oauth_client_secret",
    file: File,
    acknowledgedSharedCredential: boolean
  ) => {
    const body = new FormData();
    body.append("file", file);
    const res = await fetch(
      `${BASE}/admin/settings/google-credential?kind=${kind}&acknowledged_shared_credential=${acknowledgedSharedCredential}`,
      { method: "POST", body }
    );
    if (!res.ok) throw new Error(`upload failed: ${res.status} ${await res.text()}`);
    return res.json();
  },
};
