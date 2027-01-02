# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

A self-hosted app that turns scanned handwritten journal pages into a dated,
searchable journal, with human review only where the machine is unsure.
First use case: ~500 Brazil mission journal pages (2010, English +
Portuguese). Designed to scale to a second, much larger collection
(tens of thousands of pages) without schema changes — see "Phase
boundary" below.

Full design rationale and the open questions still being decided (final
file-naming scheme, bulk engine choice, split auto-approve threshold, etc.)
live in the build outline doc this scaffold was generated from, not in this
file — ask the user for it if you need that context.

## Open audit findings

`docs/AUDIT_2026-12-15.md` (#1-#30) and `docs/AUDIT_2026-12-29.md`
(#31 on) are the working checklists from two full reviews (data-integrity,
access, reliability and performance findings, each marked with how it was
verified). Check them before touching the areas they cover. Their
reproductions live in `backend/tests/test_audit_2026_12_15.py` and
`test_audit_2026_12_29.py` as strict-xfail tests. A fix makes its test
start passing, which fails the suite until that test's `@audit(...)`
marker is removed and the box in the doc is ticked.

## Planned features

`docs/PLANNED_FEATURES.md` lists features we still want (first: a people
index), with what already exists for each and what to decide before
building it. Add to it rather than leaving scaffolding in the code.

## Anything that sends pages out goes through `submit_lease`

One submission (Batch API or claude -p) at a time per project, enforced in
the database (audit #26: two overlapping ones each sent the same pages, so
each was paid for twice). The mark is an expiry pushed forward before each
step, owned by a ticket: a crash frees it, a stalled holder stops when it
wakes. A new way to submit must take it too, re-read what's ready once it
has it, and give every outside call a timeout shorter than its lease.
Never let a client library retry a paid request by itself (BatchEngine
sets `max_retries=0`). A Batch API upload is written down, with its pages
held, before it's sent (`batch_uploads.record_upload`); one that gets no
clear answer stays "sending" until the worker has asked Anthropic which
batches were created then and matched page IDs -- never resent on a
guess (and not on "not found" with a different API key than it went
out on). One that can't be settled is re-checked hourly, and its pages
go back to `ready` by themselves after 29 days, when Anthropic has
deleted any results. Only a 4xx answer means "nothing was created"
(`BatchEngine.submit` raises `UploadUnconfirmed` for everything else). And make any new "already running?" or "already
there?" check take the write lock before it reads (`app.db.lock_for_writing`)
or two requests at the same instant both get "no".

The worker writes `worker_heartbeat.json` after each pass; the admin
banner flags it after 15 minutes without one. A new background job should
fail into the banner the same way, not only into a log.

## Batch API spend is explicit-opt-in-only

A Batch API call (real per-token Anthropic spend) must never be triggered
automatically as a fallback or convenience on another engine's behalf —
only when an admin has explicitly chosen it: `journal_default_engine ==
"batch"` for the worker's auto-submit tick, or an explicit human-triggered
submit (the web "Submit batch" button, `cli submit --engine batch`).
Concretely: if the `claude -p` (cli) engine's credential is inactive, the
worker pauses that project's auto-submit and waits for the credential to
be fixed — it does not fall back to Batch even if an Anthropic key is
configured. This was tried once (automatic Batch fallback when
`cli_credential_error` was set) and explicitly reverted at the user's
request — don't reintroduce it.

## Don't theorize fixes for reported bugs — measure, or ask, first

Confirmed live (2026-12-14): asked to fix review-screen sluggishness, Claude
read the code, guessed the cause, and shipped a fix. It didn't help. Claude
read the code again, guessed a second cause, and shipped a second fix — still
reading code and theorizing, never actually measuring anything or asking the
user what they were seeing. When the user explicitly said "let's talk it over
before you jump into design," Claude kept editing code in that same turn
anyway — agreeing in words while ignoring it in practice. Only on the third
round, after being told to stop, did an actual look at the full click-path
(not just the one function already suspected) turn up a real second bug the
first two fixes had missed entirely.

Rules this sets, applying to any bug report where the cause isn't obvious
from a single read of the directly-relevant code (performance complaints
especially, since "it's slow" has no stack trace to point at):

- **A fix attempt that doesn't resolve the reported problem is a stop sign,
  not a retry prompt.** One failed theory-based fix means the theory was
  wrong. Don't immediately reach for a second theory — get a real
  measurement (ask for profiler output, ask for a precise repro, ask what
  specifically was observed) or ask the user directly before touching code
  again.
- **When the user says "let's talk about it" / "let's figure it out" /
  anything indicating they want to discuss before more changes, stop editing
  immediately — including mid-turn, including changes already "in flight."**
  Finish the sentence, don't finish the edit. Saying "let's pause and
  discuss" while continuing to call Edit is worse than not offering to pause
  at all.
- **Before claiming a performance fix worked, verify it, or say plainly that
  it's unverified.** Reading code and reasoning "this should be faster" is
  not the same as confirming it is — don't present a guess as a fix.
- **Read the whole path the user is actually describing, not just the
  function already suspected.** The real bug here was one component away
  from where two rounds of fixes had been focused — found immediately once
  the actual click target was read end-to-end instead of re-examining the
  same memoization logic a third time.

## Queue/display order is allowed to diverge from physical order — don't derive identity from it

Confirmed live (2026-12-15): `Page.seq` was assigned at split-review
*approval* time as "count of pages created so far" — but the split-review
queue is deliberately ordered worst-split-score-first (so a human fixes
the hardest splits first first), which has nothing to do with filename or
physical page order. Two scans with near-tied scores got approved out of
filename order, which silently scrambled `seq` for every page from that
point on, and stitching quietly produced wrong (or missing) entries as a
result — found only by pulling up the actual scanned images and noticing
a sentence that continued verbatim across a "gap." Separately, the same
investigation turned up 23 scans with duplicate pages: `approve-split`
had no guard against being called twice for the same scan, and the
split-review screen's approve action (bound to both a click and a
keyboard shortcut) could fire twice for the same still-rendered item
before React re-rendered without it.

Two durable lessons, not just a one-off fix:
- **Any screen that queues/orders work by something other than physical
  order (confidence, severity, age, random) is a candidate for this bug
  if anything downstream derives permanent identity, ordering, or
  position from the order items get acted on.** `insert_seq_for_scan`
  (`app/services/notebook_pages.py`) is the fix for this one instance —
  before building something similar elsewhere, check whether it has the
  same shape.
- **A mutating endpoint with no idempotency guard is exploitable by any
  double-fire, not just a malicious retry** — a fast double-press of a
  keyboard shortcut, a flaky double-click, or a slow response the client
  retries are all ordinary, expected user behavior. `approve_split`/
  `approve_row` (`app/routers/scans.py`) now check `scan.human_reviewed`
  first; this wasn't audited across every other mutating endpoint in the
  app, and probably should be.

## Git

Commit frequently rather than batching many unrelated changes into one
commit — the user has explicitly asked for this. Always check for
secrets before committing (`git add -A -n` dry run + grep for
secret-like patterns + `git check-ignore -v` spot-checks on
`.env`/`secrets/`/credential paths) — don't trust `.gitignore` as
written without verifying it against the real paths `docker-compose.yml`
mounts.

**Push often, not just commit often.** After committing, push to `origin
master` in the same turn rather than letting commits pile up unpushed —
this repo has a remote specifically so work isn't sitting only on this
one disk. A host cron job (`sync_git_repos.sh`, via a host-side
list of repos) also auto-commits/pushes
anything left dirty or unpushed once a day as a safety net, but that's a
backstop, not a substitute for pushing as you go.

## Frontend conventions

**Review-screen saves go through `PageTextSaver`** (`frontend/src/utils/pageTextSaver.ts`),
never a bare `api.updatePageText` call. Each save sends the page's whole
line array, and the api runs several worker processes, so unordered saves
can land out of order and an older array can overwrite a newer one
(audit 2026-12-15 #17). The saver sends one at a time, newest version
wins, sends the page text version each save is based on, and reports a
409 instead of retrying it. Any other review-screen mutation's error path
should go through `reportMutationError` so a 409 locks the page the same
way. Release a page's lease with `releaseAfterSaves`, not directly.
A save's answer also brings the page's date suggestions
(`pages_review.review_date_candidates`, the same list the page comes
with), so a date typed or fixed gets its suggestion at once. The screen
takes them only from the newest save of the page on screen (`onSaved`'s
`latest`); don't look for dates in the browser instead.

**A review lease belongs to one browser window, not one person** (audit
#21). Every request carries `X-Review-Window` (`REVIEW_WINDOW_ID` in
`api/client.ts`); `routers/pages.py` refuses any review-screen change from
a window that doesn't hold the page, and every such 409 carries an
`X-Conflict` code (`lease_held`, `lease_held_by_you`,
`not_awaiting_review`, `stale`) that the screen maps to its lock banner.
Windows in the same browser coordinate over `utils/reviewChannel.ts`
(lock on "taken", hand a page over on request, drop reviewed pages, take a
page back when it's "released"). A new page-mutating endpoint needs
`_assert_lease_free(..., window)` -- the reading screen's line-range edit
uses it too (`reading_screen=True`), so it's refused while the page is open
on the review screen. A new writer of page text needs nothing extra (the
version bump is automatic), but a new *editor* of page text should send
`base_version`. To tell whether a copy of a page the screen already holds
(e.g. the prefetched next page) is still current, compare
`review_version` (`pages_review.review_version`: a fingerprint of text
version, flags and date markers, computed per request), not
`text_version`, which misses flag/date changes.

**A panel that covers the page on a phone closes on back** (Android's
gesture, an iPhone's edge swipe): give it `useBackCloses(opened, close)`
(`hooks/useBackCloses.ts`), as the review screen's drawers, sheets and
full-screen views, the picture editor and the app's menu have. It adds a
marked history step per open panel and takes it off again when the panel
closes any other way; don't push history entries for panels by hand.
Only on a phone or touch screen: on a computer back still leaves the page.

**The review queue is shown through `QueueList`**
(`components/review/QueueList.tsx`), which draws only the rows in view.
Measured with a 1,492-page queue, drawing every row took the phone 8 s
to load and the computer 1.3 s per click (it was redrawn with the whole
screen). Keep its props the same from render to render (`openFromQueue`,
the `QUEUE_*` styles) so a click elsewhere doesn't draw it again, and
don't map the whole queue into elements anywhere else. Each fetch of the
queue is the whole list (220 KB for 1,500 pages), so it's fetched again
only while it's on screen (`keepQueueFresh`: always on a computer, on a
phone while its drawer is open or no page is shown), while the page on
screen is locked, and on coming back to the window -- never while the
window is hidden. Fetching it every 30 s in the background was 30 MB an
hour on a phone sitting on one page. A new background poll should be
gated the same way.

**Which page the review screen opens is the server's call**
(`GET .../pages/review-next`, `app/services/review_order.py`).
- The queue list is the same for everyone: every waiting page in
  reading order (journals by name, numbers read as numbers, then by
  page).
- Each reviewer carries on after their own place: the page they're on,
  or else their last "Save & mark reviewed" in that project. That's
  `review_positions`, written only there; removing someone from a
  project or deleting the project drops it.
- Someone else's place claims the pages after it. Their place is a page
  they have open, or for `CLAIM_WINDOW` (7 days) their last reviewed
  page. Reaching one moves you to the middle of the longest free
  stretch between people's places, and a first-timer starts there too.
- The screen asks once per page, as it opens, and prefetches the
  answer. If opening it is refused (someone got there first), it
  quietly asks again past it.
- Don't pick the next page from the client's copy of the queue: a
  phone's can be minutes old, and it knows nothing of anyone's place.

**The review screen is split by job** (audit #50).
- `pages/TranscriptionReview.tsx` keeps the state, saves, page
  reservations, other windows and the idle exit, and hands them to one of
  two layouts: `components/review/PhoneReview.tsx` or `DesktopReview.tsx`.
- The line edits are `hooks/review/useLineEdits.ts`, and the queue is
  `useReviewQueue.ts`.
- Flag placement and line spacing are `utils/flagLayout.ts` and
  `utils/lineSpacing.ts`.

A line's row is memoized on both layouts (`ReviewLine.tsx`'s `Line` on a
computer, `PhoneLine` in `PhoneReview.tsx`), so every prop it gets must be
about that line alone or the same every render. So handlers are the same
functions every render (useLineEdits reads state through refs; PhoneLine
gets one `handlers` object, made once), and only the line holding the flag
being decided is told which it is. `TranscriptionReview.test.tsx` fails if
a click redraws more than its own rows or a keystroke redraws anything;
`TranscriptionReview.phone.test.tsx` fails if a tap or a keystroke draws a
line it doesn't change.

**Split Review's line moves go through `moveLine`** (`SplitReview.tsx`,
audit #18): the move shows at once and updates the scan by `scan_id`,
never by its place in the list (approving shifts every scan up a place
while a save is in flight). `utils/latestValueSender.ts` saves it one at
a time per scan, newest wins. Anything the server does with a scan's line
(approve, rotate, fix layout) waits for `splitSaver.settled(scanId)`
first, so the pages are cut where the line is shown.

Whenever a field has a sensible way to enumerate its valid options (a
fixed list, or one derivable at runtime like the IANA timezone database
via `Intl.supportedValuesOf`), use a searchable Mantine `Select`/
`MultiSelect` backed by that list instead of a free-text `TextInput` —
see `LanguagePicker.tsx`/`constants/languages.ts` (hardcoded list) and
`constants/timezones.ts` (runtime-enumerated) for the two shapes this
takes. Free text invites typos a dropdown can't produce, and a
`searchable` Select scales fine even to large lists (400+ timezones).
Mantine builds a Select's whole list with the box, hidden until it opens:
one in something opened often, like a flag's choices, should build it on
opening instead (`LanguageSelect`'s `comboboxProps`).

## Commands

### Backend (from `backend/`)

```
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt

# run the API directly (without Docker)
JOURNAL_DATABASE_URL=sqlite:///./dev.db uvicorn app.main:app --reload

# migrations
alembic revision --autogenerate -m "description"
alembic upgrade head

# CLI (ingest/split/submit/collect/stitch/export) — see cli/__init__.py
python -m cli ingest <project>                 # a project's name or id
python -m cli split <project> <notebook>
python -m cli submit <project> [--notebook <name>] --engine batch|cli --model <model>
python -m cli stitch <project> <notebook> [--dry-run]
python -m cli export <project> --notebook <name> --format md|epub [--edition text|full]   # or --all
python -m cli auth google   # one-time OAuth consent flow (GOOGLE_AUTH_MODE=oauth only)

# tests
pytest                      # all tests
pytest tests/test_stitch.py -k idempotent   # one test by name
scripts/test_in_image.sh    # the same tests on production's Python 3.12 / SQLite
                            # (a throwaway container of the api image, no network)
```

`backend/tests/private/` is git-ignored and holds regression tests built
from real journal pages (frozen lines, line positions, OCR words, boxes),
since real text can't go in this public repo; they run with every local
pytest run. When a real page shows a bug, freeze it there as a fixture
with what's expected (see `test_real_pages.py`), as well as writing a
public test with made-up text.

Tests use a fresh temp-file SQLite DB per test (`tests/conftest.py`'s
`db_session` fixture — not `:memory:`, since some code under test opens a
second connection), with foreign keys on as on every live connection
(until 2026-12-23 they were off, and the deletion tests passed while
deleting a project failed live, audit #27; a test's project needs a real
user as its credential owner, `add_user(db, id)`), and a `client` fixture (FastAPI `TestClient` with that
same DB wired in via `dependency_overrides`). Identity is set via headers
(`tests.conftest.auth_headers("user", "groups")`), matching how Authelia's
forward-auth works in production, rather than mocking `get_current_user`.
`tests/test_project_isolation.py` is the regression test for the
cross-project page-leak pattern described below — extend it rather than
dropping the check when adding new project-scoped routes.

### Frontend (from `frontend/`)

```
npm install
npm run dev      # Vite dev server, proxies /api to the backend (see vite.config.ts)
npm run build
npx tsc --noEmit # type-check only
```

### Whole stack

```
docker compose up -d --build
docker compose exec api alembic upgrade head

# deploy a frontend change (only the frontend container is rebuilt)
docker compose up -d --build --no-deps frontend
```

Keep the `--no-deps`: the frontend `depends_on` the api, so without it
compose builds the api image too and, whenever `backend/` changed since
the last build, recreates `journal_api` (seen twice on 2026-12-29: a few
seconds of downtime, and a background "Submit batch" cut off partway).
The api image's own copies matter only for `alembic/` and
`requirements.txt` (`app/` and `cli/` are bind-mounted); rebuild it on
purpose when one of those changes.

**A model change that adds a column breaks the live worker the moment
the file is saved.** The worker runs under `watchfiles` with `app/`
bind-mounted, so it reloads onto the new model at once and every query on
that table fails until the migration runs (confirmed 2026-12-16: ~17
minutes of failed worker ticks while the frontend was still being
written). The migration itself isn't mounted (`alembic/` is baked into
the image). So for a schema change: pause the worker first (`docker
compose stop worker`), write the model and migration together, test the
migration on a copy of the live DB, then migrate the live DB (back it up
first; `docker cp` the new migration file into `journal_api` if the image
hasn't been rebuilt yet), graceful-restart the api, and start the worker
again *before* the work moves on to anything else.

**Every other test builds its tables from models.py, so only
`tests/test_migrations.py` sees what the migrations build.** It runs them
all on a blank database and compares the result with models.py (what
`alembic check` does): a model change without its migration fails it.
SQLite adds a foreign key or NOT NULL to an existing table only by
rebuilding it (`batch_alter_table`). A plain ADD COLUMN silently leaves
the foreign key out, which is how `projects.credential_owner_id` went
without one until d2f4a6c8e0b3. Rebuilding a table other tables point at
needs foreign keys off, as alembic's own connection has them (the app's
turns them on).

**Migrations also run against old restored backups** (`backend/scripts/
restore.py` migrates the snapshot it restores). A migration that reads
files must still work after later changes have moved them: rehearsing a
restore on 2026-12-18 found that every snapshot from before the
cache/->originals rename failed in b8d0f2a4c6e1, which opened originals
at their old path (fixed there with `_original_path`). Never restore by
copying a snapshot over `/data/journal.db` while the old `-wal` is
beside it -- use restore.py.

**The api does not auto-reload** (audit #20): an edit under `app/` is on
disk in the container at once but not running until the api's workers
restart -- `docker exec journal_api python -c "import os,signal;
os.kill(1, signal.SIGHUP)"`, then check for four new "Booting worker" log
lines. Don't call a backend change live before that.

## Architecture

One Docker Compose app: a FastAPI backend (`backend/app`), a background
worker (`backend/app/worker/worker.py`, same codebase as the API, separate
process), a Typer CLI (`backend/cli`) that calls the same service functions
as the HTTP routes, SQLite (WAL mode) for all state, and a React+Vite
frontend (`frontend/`). The transcription step is swappable: the app reads
transcription JSON and doesn't care whether it came from the Batch API or a
`claude -p` script.

**Layering**: routers (`app/routers/`) are thin — auth/validation plus a
call into `app/services/`, which holds the actual logic (ingest, split
scoring, transcription engines, flagging, stitching, date resolution,
export). The CLI and the worker both import from `app/services/` directly
rather than going through HTTP, so a function added there is usable from
all three entry points for free.

**Auth model, two layers**: Authelia (existing infra, not part of this
repo) decides who reaches the app at all — but there's no shared
nginx-proxy forward-auth hop in front of this app the way there is for
some other self-hosted apps on this host. Instead `app/auth.py`'s
`_verify_with_authelia` calls Authelia's own `/api/verify` directly,
passing along the browser's `authelia_session` cookie (apex-domain-scoped,
so it's already present once you've logged into anything), and reads
`Remote-User`/`Remote-Groups` off *that* response (same header names,
configurable in `.env`, just sourced differently) — same pattern as the
sibling projects `finance_projections`/`facewires_frontend`. Fails closed:
no cookie, an invalid one, or Authelia being unreachable all mean
"not authenticated," never "allowed anyway." A passed check is remembered
for `AUTH_RECHECK_SECONDS` (5 min, keyed by a hash of the cookie) -- keep
that well under Authelia's session inactivity timeout. The prod frontend's
own nginx (`frontend/nginx.conf.template`) also asks Authelia, but only for
the SPA shell, not `/api/` (it cost ~250 ms on every request, audit #14):
**the API's own check is the only thing protecting the data**, and
`tests/test_every_route_requires_login.py` fails if any route but
`/health` can be reached without it -- every new route must sit behind
`get_current_user` (usually via `require_project_role`). That nginx never
lets a browser keep the shell (a kept copy would skip its login check),
but lets it keep the hash-named code under `/assets/` for good, on a
200 or 304 only (never the redirect to login a logged-out request gets),
and gzips text but not pictures or exports. After changing it, run
`frontend/scripts/check_nginx.py` (needs Docker), which runs it for real,
logged in and out. The Vite dev
server (`frontend_dev`) is local-only, behind the compose `dev` profile --
don't publish it again. `get_current_user` then maps
that identity to a `users` row. Inside the app, `project_members` decides
which *projects* each person can
see — `require_project_role(min_role)` in `app/auth.py` is the dependency
every project-scoped route sits behind. **Every lookup of a scan, page, or
other project-owned row must check `.notebook.project_id == project_id`
against the route's own path parameter**, not just require *some*
membership — otherwise a guessed ID can leak across projects even though
the user is a legitimate member of a different one. See
`_get_page_in_project` in `app/routers/pages.py` and `_get_scan_in_project`
in `app/routers/scans.py` for the pattern to follow when
adding new project-scoped routes.

**Multi-admin, separate credentials per admin**: each admin is its own
domain. `Project.credential_owner_id` (nullable -- `None` means "predates
this column," handled as a permissive legacy fallback everywhere below,
not an error) is the admin whose Drive/Vision/Anthropic credential and
default engine/model apply to that project -- a different concept from
`project_members.role == "owner"`, which is about per-project access rank,
not whose credentials/billing apply. `app/config.py` splits settings into
`GLOBAL_FIELDS` (Authelia header names, admin group -- one copy, app-wide)
and `PER_ADMIN_FIELDS` (everything credential/engine-related); `get_settings
(user_id)` and `write_overrides(updates, user_id)` take that id explicitly
rather than inferring it. **The rule for which `user_id` to pass: anywhere
there's a `Project` in hand (ingest, transcription, Vision OCR, the
worker's three tick functions), use that project's `credential_owner_id`
-- never the currently-authenticated user, since the worker has no logged-
in user at all. Only the settings router/page itself ("my own settings")
and the Drive folder picker (no project exists yet) use the logged-in
admin's own id.** Per-admin credential *files* live under
`per_admin_secrets_dir(user_id)` (`/secrets/<user_id>/...`), not the flat
paths a single-admin install would use.

`require_project_role`'s admin bypass only applies to the admin who *owns*
the project (or an unowned/legacy one) -- a different admin with no
explicit `project_members` row is just a stranger there, same as a non-
admin. `require_credential_owner` (also in `app/auth.py`) is the stricter
dependency for actions that *manage* a project rather than just work
inside it (archiving, adding/removing members) -- being the owning admin
is required even though `require_project_role` might otherwise let a
different admin through via some membership row.
`ProjectOut.can_manage` (`auth.manages_project`, the same rule) tells
screens who that is. The admin screen offers a project's Members (a tab
of its edit window, also opened by the row's Members button) only then:
a GET the api refuses sends the whole app to /forbidden.

**Data model invariants** (`app/models.py`) — these matter more than the
table list itself:
- `pages.seq` is written only when pages are created or deleted
  (`insert_seq_for_scan` / `close_seq_gaps` in
  `app/services/notebook_pages.py`: filename order, no gaps), so naming
  scans in order is what orders the pages (a hand-reorder endpoint was
  removed 2026-12-22, audit #6b). Never derive
  page order from processing/batch-completion order — batches return in
  any order, and every result attaches back to its page by ID (`custom_id`
  = page ID). Shift seqs only through `_shift_seqs`: a one-step `UPDATE
  seq = seq + n` trips the UNIQUE (notebook_id, seq) row by row (audit #25).
  Seqs count from 0, but people count pages from 1: every page number on
  a screen or in an export is seq + 1, through the frontend's
  `utils/pageNumber.ts` or `export.page_number`. The api sends seq as it
  is.
- A page's picture is never saved. `pages.crop` holds where the page sits
  on its scan's original (rotation, left/right edges), set when the page
  is created or re-rotated and never re-derived; `app/services/
  page_image.py` cuts the picture from it on request, and every reader
  (review screen, transcription, Vision OCR, export) goes through there.
  OCR boxes and line positions are pixels on that picture, so don't make
  `render` depend on anything but the original and those numbers, and
  don't recompute an existing page's crop from current split rules.
  Drive originals live in `<data dir>/originals/<project id>/` (called
  `cache/` until 2026-12-17): they're the only copy of the pixels, never
  disposable. Since 2026-12-18 `/data/originals` is a bind mount of the
  host folder `JOURNAL_ORIGINALS_DIR` (not part of the Docker volume), so
  host backups see it; the in-container path, and so every
  `scans.source_ref`, didn't change. The worker's originals check
  (`app/services/originals_check.py`, also `cli check-originals`) stats
  every original each tick, re-hashes each against `scans.file_hash`
  about daily, and re-downloads a missing or changed Drive original only
  if Drive's copy has the ingested hash; problems land on
  `scans.original_problem`. Local-folder ingest reads a file again only
  when its size or modified time changes (`scans.source_size`/
  `source_mtime_ns`, audit #16), so that daily re-hash is the only thing
  that catches a change keeping both: keep local scans in it. A page
  whose scan has an `original_problem` is left out of
  transcription and Vision OCR -- a new consumer of page pictures should
  filter on it too, and treat `OriginalMissingError` (from
  `page_image`) as that page's problem, never a reason to stop the run. A page whose picture *is* its original (unrotated whole
  single, metadata-free JPEG -- `unchanged_original`) is sent as the file
  itself, and `claude -p` reads it in place; anything else is cut in
  memory, and `claude -p` gets a temporary file under `<data dir>/tmp`.
- `page_text.version` changes on every ORM write to the row (the
  `before_update` hook in `models.py` -- raw SQL `UPDATE`s would bypass
  it, so don't write page text that way). Editors send the version they
  loaded as `base_version` and get a 409 `stale` if it moved.
- `page_text.lines_json`, once set, is the page's *complete* line list,
  and `effective_lines` reads it alone -- never laid over the accepted
  run's original lines by `n` (that resurrected every original line an
  edit had renumbered, audit #23). Anything that writes `lines_json` must
  write every line, not just the changed ones.
- A human edit to `page_text` (`edited_by_human=True`) is never overwritten
  by a later transcription re-run. Re-running creates a new `runs` row; the
  accepted run is whichever `page_text.run_id` points at, and that only
  changes through the explicit review-screen edit path.
- `entries`/`entry_pages` are fully rebuilt on every `stitch` call (see
  `app/services/stitch.py` — it deletes the notebook's existing entries
  before regenerating), so fixing a page's text or date and re-stitching
  just updates the result. A review-screen save that leaves a page
  reviewed re-stitches every notebook showing it, after the response
  (`restitch_in_background`). Stitch deletes before it reads, which takes
  SQLite's write lock first, so overlapping stitches queue up instead of
  an older one finishing last; keep that order. Only `reviewed` pages are stitched; any other
  page is skipped as a gap (the entry before it ends there and no date
  carries across), while a deferred page is left out without being one.
  It never joins text across notebooks. Where an entry runs onto the
  next page, the join follows the paragraph mark on that page's first
  non-blank line (the mark the review screen edits): "continues" joins
  with a space, "new paragraph" with a blank line -- never the
  transcription's own `starts_mid_sentence`, which a reviewer can't edit.
- A boxed picture (`PagePicture`, drawn free-form on a page's picture)
  is pixels on the page picture, like OCR boxes, and is cut out on
  request, never saved. Stitch puts each one after the last line the box
  takes in -- right before the first line known to be mostly below it (a
  box that clips the next line's top doesn't count it); lines with no
  saved position are found by their words in Vision's OCR
  (`_picture_slots`, recorded on `Entry.pictures`). Saved line positions
  (`Run.line_anchors`) are keyed by the number as text: compare them as
  numbers ("11" is line 11.0). The
  reading screen and every export put it there, alongside the text,
  never instead of it (`export.entry_parts`). Anything that deletes
  pages must delete their pictures too (`project_delete` does it in bulk).
- Entries are shown and exported in reading order (each one's first page,
  then the line it starts on), never by date: undated entries belong
  where they were written. `notebook_entries` (`app/services/
  entry_order.py`) is the only place that order is worked out. The
  reading screen and every export call it, so a new export or entry
  view should too, rather than sorting entries itself (audit #13).
- Date resolution is `header` (read from the page) / `inferred` (inherits
  the previous entry's date) / `manual` (human-set, never auto-overwritten).
  Fixing a date needs nothing extra: stitch fills `inferred` dates
  forward itself on every rebuild (stopping at a gap), and a review-screen
  save re-stitches. (`reflow_inferred_dates`, which this rule used to
  name, had no callers and was removed 2026-12-21.)

**Never do slow work while holding SQLite's write lock** (audit #11).
The first flush or write of a transaction takes the database's one write
lock until commit, and every other write (a review-screen save) waits 5 s
and then fails. Measured: an ingest downloading 30 Drive files inside one
transaction failed half the saves made meanwhile. So ingest and
`score_pending_scans` download, hash and score with reads only, then write
in short batches that take the lock first and re-check under it (the
`_Writer` in `ingest.py`, `_write_scores` in `routers/scans.py`). Follow
the same shape for anything new that downloads, decodes images or calls
an API in the worker, and keep each batch write well under a second
(they measure about 0.1 s now).

**Phase boundary**: this comment used to say nothing calls into `ocr_runs`/
`ocr_words`/`vision_ocr.py` yet — confirmed stale (2026-12-15, while
investigating an unrelated duplicate-pages bug): `vision_ocr.py` is
actually wired into the worker's regular tick loop
(`worker.py`'s `run_vision_ocr_pending`, called from the same tick list as
`run_cli_credential_heartbeat`), and its output is real, actively-read
data — `pages_review.py`'s `ensure_review_cache` fuses each OCR run's
words into the accepted run's own line/bbox positions (cached via
`Run.cached_ocr_run_id`) to locate a flagged span on the page image. By
this date there were 1,693 `ocr_runs` rows and 426,560 OCR words in
the live database — not a dormant stub. (Since 2026-12-17 a run's words
are one list on `ocr_runs.words`, built with `ocr_align.pack_word`; the
old row-per-word `ocr_words` table was 82% of the database and is gone,
audit #15. Don't reintroduce per-word rows: a page's words are only ever
read all at once.) `benchmark.py`, on the other
hand, genuinely is still unused: nothing outside that file imports from
it (`transcribe.py`'s own comment referencing it is just a forward
pointer, not a real call site). When picking up whatever "phase 2" means
next, check what's actually wired with a fresh grep rather than trusting
this paragraph's history of going stale.

**Split detection** (`app/services/split.py`) is pure image code, no API
calls: the spine is found as the darkest smoothed column band in the
image's middle 30%, and the candidate split line is scored 0–1 from a
weighted combination (gutter clearance weighted heaviest, then spine
contrast, spine width, half balance). `TYPICAL_SPINE_WIDTH` and the other
constants at the top of that file are meant to be calibrated once real
scans exist — don't treat them as settled.

**Transcription engines** (`app/services/transcribe.py`) both write the
same JSON shape (`TRANSCRIPTION_PROMPT`'s schema) so `app/services/
flagging.py` and `stitch.py` don't need to know which engine produced a
run. `BatchEngine` submits/polls/collects via the Anthropic Message Batches
API; `split_into_batches` keeps each batch under the 256MB payload cap
accounting for base64 overhead. `CliEngine` calls the separate `claude_cli`
service (`claude_cli/app.py`, its own Dockerfile/container -- see
docker-compose.yml) over HTTP rather than shelling out locally: `claude` is
a Node CLI never installed in this (Python) image, and `/data` is a
Docker-managed named volume with no host path the bare binary could run
against anyway, so there was never a way to run it from inside `api`/
`worker` directly. `claude_cli` also owns the pty-driven `/auth/start` +
`/auth/complete` flow behind Settings' "Connect" button, and raises
`UsageLimitError` on a Pro-plan usage-limit error so the caller (CLI
`submit` command) can stop cleanly and resume later without reprocessing
already-done pages.

**`claude -p` engine's credential is an uploaded file, not an automated
login** (as of 2026-11-25): both of the CLI's documented headless-auth
mechanisms were tried first and are broken upstream -- `claude setup-token`
issues a token that's then rejected with a 401 by every real inference
call (a confirmed, open Anthropic GitHub issue), and `claude auth login
--claudeai` fails at the token-exchange step itself with an opaque 400.
What does work, confirmed live end-to-end: a normal interactive
`claude login` on a real terminal (any machine) produces
`~/.claude/.credentials.json`, which the admin uploads via Settings --
same pattern as the Google credential upload, see
`POST /admin/settings/claude-credential`. `claude_cli/app.py` stages each
admin's uploaded file into its own `HOME` before running `claude -p`, and
passes `--add-dir` with the picture's own folder (`_picture_folder`: a
cut picture's per-call folder under `/data/tmp/`, or the project's
originals folder; audit #36, it used to be all of `/data`) -- without
it, `claude -p` silently declines to read page images outside
directories it's been explicitly granted, with no error, just an
apologetic refusal in `result` text. Its tests are `claude_cli/test_app.py`
(run from `claude_cli/` with the backend's venv).
Don't resurrect the setup-token/auth-login automation without first
confirming Anthropic has fixed one of those two paths.

**`claude_cli` only runs `claude -p`. The api decides what the result
means** (audit #8). Both `/transcribe` and `/verify` return the raw
`{stdout, stderr, returncode}`. `claude -p` reports its own errors in the
stdout envelope with stderr empty, and its usage-limit wording changes
between versions ("You've hit your session limit · resets …" since at
least 2.1.197). So read every result through `transcribe.py`'s
`cli_failure` / `is_usage_limit`, and record a check through
`record_cli_check`, never with a substring test of your own. A usage limit
must never land in `cli_credential_error`: that pauses cli auto-submit
until someone clicks "Check it works".

**No claude -p failure may use calls over and over** (audit #9).
`submit_ready_pages_via_cli` sorts every failure: `CliUnreachableError`
(nothing was sent: no attempt counted, stop until the next tick), a usage
limit, or anything else, which counts an attempt against the page and
toward `MAX_CLI_FAILURES_IN_A_ROW`. Reaching that pauses auto-submit.
A new failure path there must land in one of those, never escape the loop
(an escape sends the same page again every tick). The in-a-row count
lives in the settings file, not the database, so it still counts when the
database is what's failing. Vision OCR follows the same rule (audit #10):
`VisionAccountError` (Google turned the request away) isn't counted
against the page, anything else is (`pages.ocr_attempts`, given up at
`MAX_VISION_ATTEMPTS`), and `MAX_VISION_FAILURES_IN_A_ROW` pauses that
admin's Vision for `VISION_PAUSE_HOURS`. Any new paid call should get the
same three things: a per-page limit, a stop after failures in a row, and
every call counted against the per-tick cap. `claude_cli`'s Dockerfile doesn't
pin the `claude` version, so a rebuild can upgrade it (2.1.197 to 2.1.353
on 2026-12-19). After one, check the limit wording again.

**Settings** (`app/config.py`, `GET`/`PUT /admin/settings`,
`POST /admin/settings/google-credential`, frontend `SettingsPage.tsx`):
admin-editable settings are **not** DB-backed — they live in small JSON
override files under `{JOURNAL_DATA_DIR}/`, layered over the env-sourced
`Settings` on every `get_settings(user_id)` call (re-checked by mtime, so
it's cheap and live — no restart, and `api`/`worker` both pick up a change
since they share the data volume). One file is global
(`settings_overrides.json`, for `GLOBAL_FIELDS`); one per admin
(`settings/<user_id>.json`, for `PER_ADMIN_FIELDS` — see the multi-admin
note above). This keeps the same trust boundary the app already had
(secrets on disk, not in SQLite) while still giving a real UI. The two
bootstrap fields (`journal_data_dir`, `journal_database_url`) are excluded from both whitelists since they have
to exist before any overrides file's own location is even known. Being in
a whitelist only means an overrides file *may* set a field; what the web
UI can change is `SettingsUpdate` (`app/schemas.py`, `extra="forbid"`).
That deliberately leaves out the credential path fields (derived per
admin) and the app-wide auth fields (Authelia header names, admin group:
env-only, shown read-only in Settings), since any admin could otherwise
read another admin's credential or lock everyone out (audit 2026-12-15
#7). Don't add either back. Google
credential *files* (JSON blobs, not key=value) go through a separate
upload endpoint that writes to `per_admin_secrets_dir(user_id)` — same
file a manual `scp` would produce, just namespaced per admin — and
requires an explicit `acknowledged_shared_credential=true` on the request
(enforced server-side, not just a frontend confirmation dialog): the
credential applies to every project that admin owns and everyone invited
into them, not per-project or per-person, and that's easy to get wrong
without stating it plainly at upload time.

**Setup status** (`app/services/setup_check.py`, `GET /admin/setup-status`,
`GET /me`): the admin-only banner in the frontend (`SetupStatusBanner.tsx`,
via `SetupStatusContext`) surfaces missing config — Anthropic key, Drive
credentials — as file-presence checks, not live API calls, since it runs
on every admin page load. `check_setup(db, user_id)` is scoped to that
admin's *own* domain — their own projects (`credential_owner_id ==
user_id`) and their own credentials — not the whole app; a second admin's
missing key isn't this admin's problem to see. It only flags Drive
credentials when some project's `source_type` is actually `drive`, or
Vision OCR is enabled (same shared credential either way); a local-only
install should never be nagged about Google setup. Each issue's `action`
links straight to `/admin/settings` or `/admin#projects`. `SetupStatusContext`'s
`refresh()` is called by any action that resolves an issue (creating a
project, saving a key, uploading a credential) so the banner updates
immediately rather than only on the next page load. Extend
`check_setup`'s issue list for any future config that can silently break a
feature rather than failing loudly at the point of use.

**Google Drive access** (`app/services/drive_client.py`) supports both a
service account and an OAuth installed-app flow behind one `DriveClient`
interface, selected by `GOOGLE_AUTH_MODE`; callers never branch on which
mode is active. `DriveClient(user_id)`/`get_shared_credentials(user_id)`
take the relevant admin's id explicitly — see the multi-admin note above
for which `user_id` that should be, depending on the caller. See
`docs/SETUP.md` for getting credentials, including how to reuse an
existing Google Cloud project instead of creating a new one.

`get_shared_credentials()` in that same module is also what Vision OCR
(`app/services/vision_ocr.py`) builds its client from -- one Google Cloud
project/credential for both rather than a separate upload for each, since
in practice that's usually a single already-existing project (e.g. one
already set up for handwriting OCR work). `SCOPES` in `drive_client.py`
covers both APIs for that reason; `check_api_status(user_id)` there
trial-calls both with that admin's credential (not the Service Usage API,
which would need an extra IAM grant) and backs
`GET /admin/settings/google-api-status`, called from the settings page
right after a service-account upload so a disabled API surfaces
immediately instead of only failing during the next real ingest/OCR run.
