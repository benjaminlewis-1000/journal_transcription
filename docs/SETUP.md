# Setup

Most of what's below can be done two ways: editing `.env`/`secrets/` by
hand before first bringing the stack up, or — once it's running — through
**Admin → Settings** in the app itself (anyone in `journal-admins`). The
settings page writes to the same files/paths these instructions describe,
takes effect immediately with no restart, and is what the app's own setup
banner links to when something's missing. The handful of bootstrap values
below (`JOURNAL_SECRET_KEY`, `JOURNAL_DATA_DIR`, `JOURNAL_DATABASE_URL`)
are the exception — they have to exist before the app can even start, so
they're `.env`-only.

## 1. Basic config

Copy `.env.example` to `.env` at the repo root and fill it in as you go through
this doc. Put credential files in `./secrets/` (gitignored, mounted
read-write into the API container so the settings page can upload to it,
at `/secrets`).

```
cp .env.example .env
mkdir -p secrets
```

### Originals folder

Scans from a Drive project are downloaded once and kept: they're the only
copy of the pixels the app has, and every page picture is cut from them on
request. They live in a host folder, `JOURNAL_ORIGINALS_DIR` in `.env`,
bind-mounted at `/data/originals`, rather than inside the Docker volume, so
your host's backups can see them. Create it before the first `docker
compose up`; if it's missing, the containers refuse to start (Docker
won't quietly make an empty one).

```
mkdir -p /srv/backups/journal_transcription/originals   # or wherever
# .env: JOURNAL_ORIGINALS_DIR=/srv/backups/journal_transcription/originals
```

Local-folder projects aren't copied here; their scans are read where they
already are.

The worker checks every original each minute (is it there?) and re-hashes
each one about daily against the hash recorded at ingest. A Drive original
that has gone missing or changed is downloaded again, but only if Drive
still has the identical file; anything else shows up in the admin banner
and its pages are held out of transcription until it's restored. To check
by hand: `docker compose exec api python -m cli check-originals [--full]`.

If something copies this folder off-site, don't let it mirror deletions: a
file gone from here may be a mistake, and the off-site copy is how you get
it back. With rclone, for example, leave the folder out of a `sync` of its
parent and `copy` it on its own instead:

```
rclone sync /srv/backups remote:backups --exclude "/journal_transcription/originals/**"
rclone copy /srv/backups/journal_transcription/originals remote:backups/journal_transcription/originals --immutable
```

`sync` leaves excluded files alone on the remote, `copy` never deletes, and
`--immutable` makes it fail rather than overwrite a file that changed (the
app never rewrites an original; a changed Drive file is saved beside it as
`<name>.pending`).

## 2. Google Drive access

The app needs Drive access only if a project's source is a Google Drive
folder. A project using a local folder source can skip this section entirely.

There are two independent choices:

- **Which Google Cloud project** the credentials live under — a **new**
  dedicated one, or an **existing** one you already have.
- **Which auth mode** the app uses — a **service account** (recommended) or
  **OAuth** (a one-time browser consent, same pattern as `solar_dashboard`'s
  `google_drive_calculator.py`).

Pick one row from each table below; the rest of this section walks through
whichever combination you picked.

### 2a. Google Cloud project

| Case | What it means |
|---|---|
| **New project** | Clean isolation — journal data (real names, private family history) doesn't share quota, audit logs, or blast radius with anything else. Recommended if you're not sure. |
| **Existing project** | Faster. You already have at least one Google Cloud project with the Drive API enabled — e.g. `eq-email`, used by `solar_dashboard`'s Drive/Sheets integration (`~/git_repos/solar_dashboard/app/bill_calculator/`). You can add a new credential (service account or OAuth client) to that same project without affecting what's already using it. |

**New project:**
1. Go to the [Google Cloud Console](https://console.cloud.google.com/projectcreate) and create a project (e.g. `journal-transcription`).
2. In **APIs & Services → Library**, enable the **Google Drive API**.
3. Continue to 2b.

**Existing project:**
1. Go to the [Google Cloud Console](https://console.cloud.google.com/), switch to the existing project (e.g. `eq-email`).
2. In **APIs & Services → Library**, confirm the **Google Drive API** is enabled (it already is for `eq-email`, since `solar_dashboard` uses it). If reusing a different project, enable it if it isn't.
3. Continue to 2b. You'll create a *new* credential inside this project — don't reuse another app's credential file directly; a shared service account or OAuth client means a bug or leak in one app affects the other's Drive access too.

### 2b. Auth mode

| Case | What it means | Set in `.env` |
|---|---|---|
| **Service account (recommended)** | The app has its own robot identity. You share each project's Drive folder with that robot's email address, like sharing with a person. No browser, no consent screen, no token refresh to think about. | `GOOGLE_AUTH_MODE=service_account` |
| **OAuth** | The app acts as *you*. One-time browser sign-in produces a refresh token the app caches and reuses. Needed only if you want the app reading a Drive folder without explicitly sharing it (e.g. "my whole Drive"). | `GOOGLE_AUTH_MODE=oauth` |

**Service account:**
1. In the Cloud project (new or existing), go to **IAM & Admin → Service Accounts → Create Service Account**. Name it e.g. `journal-transcription`.
2. Skip granting it project-level roles (it doesn't need any — access comes from folder sharing, not IAM).
3. Open the new service account → **Keys → Add Key → Create new key → JSON**. Save the downloaded file as `secrets/google_service_account.json`.
4. Note the service account's email, shown on its detail page (looks like `journal-transcription@your-project.iam.gserviceaccount.com`).
5. In Google Drive, right-click each project's source folder → **Share** → paste that email in as a viewer (or editor, if you want the app to be able to reorganize files — it won't by default). The app reads `file_hash`/`source_ref` per file; it never needs write access for normal operation.
6. Set `GOOGLE_SERVICE_ACCOUNT_FILE=/secrets/google_service_account.json` in `.env`.

**OAuth:**
1. In the Cloud project, go to **APIs & Services → Credentials → Create Credentials → OAuth client ID**.
2. Application type: **Desktop app** (same as the existing `solar_dashboard`/`eq-email` client — this lets you run the consent flow once from a terminal/browser on the server rather than needing a public redirect URI).
3. Download the client secret JSON, save it as `secrets/google_client_secret.json`.
4. Add the scope `https://www.googleapis.com/auth/drive.readonly` (or `drive` if you'll ever want the app to write) when prompted during the OAuth consent screen setup, if asked.
5. Set `GOOGLE_AUTH_MODE=oauth` and `GOOGLE_OAUTH_CLIENT_SECRET_FILE=/secrets/google_client_secret.json` in `.env`.
6. Run the one-time consent flow:
   ```
   docker compose run --rm api python -m cli auth google
   ```
   This opens a URL to sign in with the Google account that owns (or can see) the Drive folders you want. The resulting token is cached at `GOOGLE_OAUTH_TOKEN_CACHE` (`secrets/google_token.json`) and refreshed automatically after that.

### Reusing `eq-email` specifically

If you pick **existing project** + **OAuth**, note that `eq-email`'s current
client (`~/git_repos/solar_dashboard/app/bill_calculator/client_secret.json`)
already requests `drive` and `spreadsheets` scopes and is a Desktop-app
client — structurally exactly what this app needs. You still shouldn't point
`GOOGLE_OAUTH_CLIENT_SECRET_FILE` straight at that file, though: its cached
token (`token.json`) is tied to whatever Google account ran its consent flow
for solar_dashboard, and reusing the same client ID across two apps makes the
two harder to reason about (unclear whose token is whose, and revoking one
app's access revokes both). Instead, create a second OAuth client inside the
`eq-email` project (step 1 above) — same project, same enabled APIs, but its
own client ID and its own token cache for this app.

### Reusing `location_track`'s Drive access

`location_track` also talks to Drive, but not through the Python Drive
library this app uses — it shells out to the third-party `gdrive` CLI
(`/usr/local/bin/gdrive` inside that container; see
`~/docker_via_tunnels/location_track/sync_gdrive_gps.py`), authorized as
`speedyswimmer1000@gmail.com`, with its token stored at
`/mnt/fast_storage/appdata/location_tracks/gdrive_home/.config/gdrive3/`
(root-owned on the host).

**Don't point this app at that exact token.** `gdrive` v3 requires its own
self-registered OAuth client (the `secret.json` next to the token is proof
of that — modern Google policy killed the old shared default client), so
the Cloud project behind it is already yours and already has Drive enabled.
But the token itself is a single refresh token tied to one OAuth client;
sharing it means revoking or rotating access for either app breaks both,
and Drive's own audit log can't tell which app made a given call. Mint a
second, independent OAuth client in that same project instead — same
one-time cost as the eq-email path, none of the coupling:

1. Find the project: open the [Google Cloud Console](https://console.cloud.google.com/), and in the project switcher look for whichever project has an OAuth client associated with Drive access as `speedyswimmer1000@gmail.com` (check **APIs & Services → Credentials** in each candidate project — `eq-email` is one candidate already confirmed to have Drive enabled, but `location_track`'s client may live in a different project). If you have root on the server and want to confirm from the other end instead: `sudo cat /mnt/fast_storage/appdata/location_tracks/gdrive_home/.config/gdrive3/speedyswimmer1000@gmail.com/secret.json` shows the `client_id`, which you can paste into Cloud Console's credential search to find its project directly.
2. In that project, confirm the **Google Drive API** is enabled (**APIs & Services → Library**).
3. Create a new OAuth client for this app: **APIs & Services → Credentials → Create Credentials → OAuth client ID**, type **Desktop app**. This is a separate client from both `eq-email`'s and `gdrive`'s — same project, own identity.
4. Download it as `secrets/google_client_secret.json`, set `GOOGLE_AUTH_MODE=oauth` and `GOOGLE_OAUTH_CLIENT_SECRET_FILE=/secrets/google_client_secret.json` in `.env`.
5. Run the one-time consent flow as the same Google account: `docker compose run --rm api python -m cli auth google`.

### Per-project config

Each journal project (Phase 1's `projects` table) stores its own
`source_type` (`drive` or `local`) and `source_path_or_folder_id`. Multiple
projects can share one set of Drive credentials — e.g. your mission journals
and Grandpa's journals can both use the same service account, as long as both
folders are shared with it. Set the folder per project in the admin panel.

## 3. Anthropic API

Needed for the Batch API engine. Not needed if you only plan to use the
`claude -p` / Pro-plan engine for everything.

1. Get an API key from the [Claude Console](https://console.claude.com/) → **API Keys**.
2. Add prepaid credit. **Turn auto-reload off** so a bug can't run up an unbounded bill.
3. Set `ANTHROPIC_API_KEY` in `.env`.

## 4. `claude -p` engine (optional, no extra API cost)

Uses your existing Claude Pro plan instead of the API. Requires the `claude`
CLI to be installed and logged in on the host (or baked into the worker
image) and plan usage credits turned **off** in your Claude account settings,
so a runaway script can't start paying per token. See
`docs` in the build outline for the chunking/resume behavior.

## 5. Authelia

The app expects to sit behind your existing Authelia forward-auth proxy and
reads identity from the `Remote-User` / `Remote-Groups` headers (configurable
via `AUTHELIA_USER_HEADER` / `AUTHELIA_GROUPS_HEADER` in `.env`). Add a
forward-auth rule for this app's hostname pointing at your existing Authelia
instance — no changes to Authelia itself are needed. Membership in the
`journal-admins` group (configurable via `JOURNAL_ADMIN_GROUP`) grants the
admin panel; everything else is controlled per-project in that panel.

## 6. Expose via Cloudflare Tunnel + Authelia

This matches the pattern your other multi-user apps already use (Grafana,
InfluxDB, Heimdall): the shared `cloudflared-tunnel` container runs in
**token mode**, so its public hostnames are managed remotely in the
Cloudflare Zero Trust dashboard, not a local `config.yml`. A shared
`nginx-proxy` container in front of it does the Authelia `auth_request`
dance and injects the `Remote-User` / `Remote-Groups` headers this app's
`auth.py` reads. `location_track`'s direct-to-container pattern (no app-level
auth) is **not** the right model here, since this app has real per-project
access control to enforce.

Only the `frontend` container is exposed this way — it's a small nginx that
serves the built React app and reverse-proxies `/api/*` to the `api`
container over the stack's own internal network, so `api`/`worker` never
need to touch the shared network at all.

1. **Join the shared network.** `docker-compose.yml`'s `frontend` service
   already lists `traefik_proxy` (external) alongside `default`, and sets a
   stable `container_name: journal_frontend` — on a shared network, relying
   on Compose's default service-name DNS risks colliding with another
   project's same-named service, which is why every container your other
   apps put on this network (`location_track`, `authelia`, `proxy`,
   `cloudflared-tunnel`) pins an explicit, unique `container_name` too.
   `docker compose up -d --build` is enough; nothing else to configure here.

2. **Add a server block to the shared nginx-proxy.** This is
   `~/docker_via_tunnels/cloudflared/nginx/redirects.conf` — a file shared
   with your other live apps, so I won't edit it without you saying so.
   Pick a hostname (e.g. `journal.example.com`) and add a block
   matching the existing `solar.example.com` one:

   ```nginx
   server {
       listen 80;
       server_name journal.example.com;

       resolver 127.0.0.11 valid=30s ipv6=off;

       error_page 401 = @error401;
       location @error401 {
           return 302 https://auth.example.com/?rd=https://$http_host$request_uri;
       }

       location / {
           auth_request /authelia;
           auth_request_set $user $upstream_http_remote_user;
           auth_request_set $groups $upstream_http_remote_groups;
           proxy_set_header Remote-User $user;
           proxy_set_header Remote-Groups $groups;
           proxy_set_header Origin "";

           set $journal_backend http://journal_frontend:80;
           proxy_pass $journal_backend;
       }

       location = /authelia {
           internal;
           set $authelia_backend http://authelia:9091;
           proxy_pass $authelia_backend/api/verify;
           proxy_set_header X-Forwarded-Proto https;
           proxy_set_header X-Forwarded-Host $http_host;
           proxy_set_header X-Original-URL https://$http_host$request_uri;
           proxy_set_header X-Forwarded-For $remote_addr;
           proxy_pass_request_body off;
           proxy_set_header Content-Length "";
       }

       location /logout {
           return 302 https://auth.example.com/logout?rd=https://journal.example.com;
       }
   }
   ```

   Then reload: `docker exec proxy nginx -s reload` (no downtime for the
   other server blocks in that same file).

3. **Add the public hostname in Cloudflare.** Zero Trust dashboard →
   Networks → Tunnels → your tunnel → Public Hostname → Add a public
   hostname. Subdomain `journal`, domain `example.com`, service
   type **HTTP**, URL `http://proxy:80` — same target every other
   Authelia-protected app on this tunnel uses; nginx's `server_name`
   matching on the `Host` header is what actually routes it to the right
   backend from there. Token-mode tunnels pick this up automatically, no
   restart needed.

4. **Add yourself to the `journal-admins` Authelia group** (or whichever
   group `JOURNAL_ADMIN_GROUP` in `.env` names) in Authelia's
   `users_database.yml`, if you haven't already, so your first login
   lands with admin access to create the first project.

### Optional: a local dev server with live reload

`docker-compose.yml` also has a `frontend_dev` service — Vite's own dev
server with `./frontend` bind-mounted in, so editing a file on the host
shows up in the browser immediately (HMR). It used to be published on its
own `journal-dev` hostname, but that meant the same real data behind a
weaker front (no login gate on its page, and a dev server isn't built to
face the internet), so it's now local-only: it's behind the `dev` profile
(a plain `docker compose up -d` never starts it), off `traefik_proxy`, and
bound to `127.0.0.1:5173`.

```
docker compose --profile dev up -d frontend_dev
# then http://localhost:5173 on this machine, or from another one:
ssh -L 5173:localhost:5173 <this-host>
```

Without it, a frontend change goes live with
`docker compose up -d --build frontend` (about 15–20 seconds). If you had
wired up a dev hostname in Cloudflare/nginx-proxy/Authelia before, remove
it there; with nothing behind it, it just answers 502.

## 7. Bring it up

```
docker compose up -d --build
docker compose exec api alembic upgrade head
```

Then open the frontend URL (behind Authelia) and, as a `journal-admins`
member, create your first project from the admin panel.

## 8. Backups

`backend/scripts/backup.py` backs up what exists nowhere else -- the
database, the settings overrides, `secrets/` and `.env` -- into a backup
folder (`BACKUP_DIR` at the top of the script), keeping 7 daily and 13
weekly copies. Run it nightly from the host's cron, through
`backend/scripts/cronjob_backup.sh` (it takes a lock and appends to
`backup.log` in the backup folder):

```
25 2 * * * bash /path/to/journal_transcription/backend/scripts/cronjob_backup.sh
```

A database snapshot is kept only once it passes SQLite's integrity check
and its compressed file tests clean; older ones are pruned only after
that. Each run records how it went in the app, and the admin banner says
when the last backup failed, or hasn't run for a day and a half. Secrets
copies are readable by their owner only -- but they're still plain text,
so think about where an off-site copy of the backup folder goes.

The originals aren't copied by the backup: keep `JOURNAL_ORIGINALS_DIR`
inside the backup folder (see "Originals folder" above), or back it up
separately.

To restore a database snapshot:

```
python3 backend/scripts/restore.py /path/to/backups/daily/journal_YYYY-MM-DD.sqlite.zst
```

It checks the snapshot before stopping anything, keeps a copy of the
database it replaces (`/data/backups/journal-before-restore-<time>.db`),
removes the old `-wal`/`-shm` files before putting the snapshot in place
(copying a snapshot over the database with the old `-wal` beside it can
corrupt it), migrates it to the current schema, restarts the app and runs
the originals check. Settings and secrets are plain files: copy them back
from `settings_<date>/` and `secrets_<date>/` by hand if needed.
