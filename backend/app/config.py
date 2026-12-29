import json
import logging
import os
import threading
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

from app.atomic_files import locked, write_atomically

log = logging.getLogger("journal.config")


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="", case_sensitive=False)

    # Bootstrap-only: needed before the data dir (and so the overrides file
    # inside it) can even be located, so these are never admin-editable --
    # they only ever come from the environment / .env.
    journal_data_dir: str = "/data"
    journal_database_url: str = "sqlite:////data/journal.db"

    authelia_user_header: str = "Remote-User"
    authelia_groups_header: str = "Remote-Groups"
    authelia_email_header: str = "Remote-Email"
    journal_admin_group: str = "journal-admins"

    # No shared nginx-proxy forward-auth hop in front of this app (see
    # sibling projects finance_projections/facewires_frontend for the same
    # pattern) -- the backend calls Authelia's own verify endpoint directly
    # with the browser's session cookie, and reads the three headers above
    # off *that* response instead of off the incoming request.
    authelia_verify_url: str = "https://auth.example.com/api/verify"
    authelia_session_cookie: str = "authelia_session"

    google_auth_mode: str = "service_account"  # service_account | oauth
    google_service_account_file: str = "/secrets/google_service_account.json"
    google_oauth_client_secret_file: str = "/secrets/google_client_secret.json"
    google_oauth_token_cache: str = "/secrets/google_token.json"

    # Internal-only, not expected to ever need changing outside dev/test --
    # same reasoning as authelia_verify_url below (infra wiring, not a
    # per-admin credential), kept configurable rather than hardcoded only
    # so a test can point it elsewhere.
    claude_cli_base_url: str = "http://claude_cli:8001"

    anthropic_api_key: str = ""
    # The `claude -p` engine's credential -- a `~/.claude/.credentials.json`
    # file the admin gets by running `claude login` interactively on their
    # own machine (a real terminal; see CLAUDE.md's "claude -p engine"
    # note for why the two headless/scripted alternatives don't work) and
    # uploading the result, same upload pattern as the Google credential
    # below. Separate from anthropic_api_key above: that one pays
    # per-token through the Batch API; this one rides on a Pro/Max plan's
    # flat-rate usage instead.
    claude_credentials_file: str = "/secrets/claude_credentials.json"
    journal_default_engine: str = "batch"  # batch | cli
    journal_default_model: str = "claude-sonnet-5-5"
    # Hard server-side gate on real transcription spend -- checked by
    # every call site that would actually hit the API (batches router,
    # CLI submit), not just left to "don't click submit". Defaults off
    # so a fresh admin never fires real spend before deliberately
    # opting in once they're ready. See require_transcription_enabled.
    transcription_enabled: bool = False
    # Below this many ready pages, a submit is held rather than fired
    # immediately -- an inefficient tiny batch costs about the same
    # Batch API overhead as a well-sized one. Callers can still force
    # a submit below this (e.g. for a deliberate small test batch).
    batch_min_pages: int = 20
    # Written by the settings PUT route on transcription_enabled's
    # False->True edge (an ISO datetime string), never set directly by
    # an admin -- see BATCH_AUTO_SUBMIT_ARM_DELAY_SECONDS in
    # batch_submit.py for why: the one-minute delay it gates only
    # matters for the Batch API, which is the engine that actually
    # spends money the instant a submit fires. None means either never
    # toggled since this field existed, or already on before it did --
    # both treated as "already armed" rather than blocked.
    batch_auto_submit_armed_at: str | None = None

    # Hard caps on real claude -p calls, tracked (not estimated) via
    # CliCallLog -- see app/services/cli_usage.py. None means uncapped
    # for that window. These exist because claude -p rides on a Pro/Max
    # plan's own 5-hour-session/weekly usage limits, which this app has
    # no API visibility into -- these are this app's own, separately
    # tracked ceilings, not a read of Anthropic's actual counters.
    cli_max_calls_per_5h: int | None = None
    cli_max_calls_per_day: int | None = None
    cli_max_calls_per_week: int | None = None
    # Daily resets at local midnight, five-hour resets on a fixed grid
    # from local midnight (00:00, 05:00, ...) -- both in cli_timezone,
    # neither configurable beyond that since only the weekly boundary
    # was asked to be adjustable.
    cli_week_reset_day: str = "monday"  # monday..sunday
    cli_week_reset_time: str = "00:00"  # "HH:MM", local to cli_timezone
    cli_timezone: str = "UTC"  # IANA name, e.g. "America/New_York"

    # A cheap "reply with one word" claude -p call, run by the worker on
    # this interval per admin (regardless of journal_default_engine --
    # an admin might keep a credential uploaded for occasional cli use
    # even while batch is the default), so a credential that's refreshed
    # only sporadically doesn't go stale purely from disuse. None
    # disables the heartbeat entirely.
    cli_heartbeat_interval_hours: int | None = 24
    # Written by the worker's heartbeat phase, never set directly by an
    # admin -- when the interval above last actually fired, so the next
    # tick knows whether it's due yet.
    cli_last_heartbeat_at: str | None = None
    # Written by the worker (both the heartbeat phase and real cli
    # auto-submit attempts), never set directly by an admin -- the most
    # recent "claude -p says this credential doesn't work" message, or
    # None if the last real check/attempt succeeded. Surfaced on the
    # admin setup banner (see app/services/setup_check.py) rather than
    # only in worker logs, since a dead credential otherwise fails
    # silently until someone happens to notice nothing's transcribing.
    cli_credential_error: str | None = None
    # Written by the worker when a real transcribe/probe attempt hits
    # claude -p's own Pro/Max 5-hour usage limit (UsageLimitError) --
    # distinct from cli_credential_error, which means the credential
    # itself is broken. None if the last attempt didn't hit it, or has
    # since been cleared by a successful probe. See
    # run_batch_auto_submit's cooldown/probe logic in worker.py.
    cli_usage_limit_hit_at: str | None = None
    # Written by submit_ready_pages_via_cli, never by an admin: how many
    # claude -p calls in a row have failed since the last page that
    # worked. At batch_submit.MAX_CLI_FAILURES_IN_A_ROW it sets
    # cli_credential_error, pausing auto-submit (audit #9). Only a page
    # that works resets it, not "Check it works", so after a pause is
    # lifted one more failure pauses again. Kept here rather than in the
    # database so it still counts when the database is what's failing.
    cli_failures_in_a_row: int = 0

    # Reuses whichever Drive credential is configured above (service
    # account or OAuth) -- see drive_client.get_shared_credentials -- not
    # a separate file, since in practice Vision and Drive access share one
    # Google Cloud project/credential more often than not.
    google_vision_enabled: bool = False
    # Written by the worker's Vision OCR phase, never by an admin (audit
    # #10), for the same reason as cli_failures_in_a_row: Vision calls
    # that failed one after another since the last page that worked. At
    # vision_ocr.MAX_VISION_FAILURES_IN_A_ROW, Vision pauses until
    # google_vision_paused_until, then tries one page; only a page that
    # works resets the count. Uploading a Google credential lifts the
    # pause (not the count). The reason is shown on the admin banner.
    google_vision_failures_in_a_row: int = 0
    google_vision_paused_until: str | None = None
    google_vision_pause_reason: str | None = None

    @property
    def database_url(self) -> str:
        return self.journal_database_url


# Genuinely app-wide fields -- one copy regardless of which admin is
# asking, since they're about the auth plumbing itself (how identity is
# established at all), not a credential any one admin "owns".
GLOBAL_FIELDS = {
    "authelia_user_header",
    "authelia_groups_header",
    "authelia_email_header",
    "journal_admin_group",
    "authelia_verify_url",
    "authelia_session_cookie",
    "claude_cli_base_url",
}

# Per-admin fields: each admin has their own Drive/Vision credential and
# Anthropic key, scoped to the projects *they* own (Project.
# credential_owner_id) -- so a second admin (e.g. a sibling running their
# own side of the family journals) brings their own Drive folder and pays
# for their own Anthropic usage, independent of anyone else's. Which admin
# a given call means is the caller's job: the settings router uses
# whichever admin is logged in ("my settings"), everything else
# (ingest/transcribe/Vision OCR/the worker) uses the relevant *project's*
# credential_owner_id, never the currently-authenticated user.
PER_ADMIN_FIELDS = {
    "google_auth_mode",
    "google_service_account_file",
    "google_oauth_client_secret_file",
    "google_oauth_token_cache",
    "anthropic_api_key",
    "claude_credentials_file",
    "journal_default_engine",
    "journal_default_model",
    "google_vision_enabled",
    "transcription_enabled",
    "batch_min_pages",
    "batch_auto_submit_armed_at",
    "cli_max_calls_per_5h",
    "cli_max_calls_per_day",
    "cli_max_calls_per_week",
    "cli_week_reset_day",
    "cli_week_reset_time",
    "cli_timezone",
    "cli_heartbeat_interval_hours",
    "cli_usage_limit_hit_at",
    "cli_last_heartbeat_at",
    "cli_credential_error",
    "cli_failures_in_a_row",
    "google_vision_failures_in_a_row",
    "google_vision_paused_until",
    "google_vision_pause_reason",
}

# Combined whitelist, kept for anything that just wants to validate a key
# is admin-editable at all without caring which bucket it's in.
EDITABLE_FIELDS = GLOBAL_FIELDS | PER_ADMIN_FIELDS

# Per-admin file-path fields default to a location namespaced by user id
# instead of the flat bootstrap default above, so two admins' credential
# files never collide on disk. Only used when a user_id is given and that
# admin hasn't already got an override for the field (e.g. from before
# this per-admin split existed).
_PER_ADMIN_PATH_DEFAULTS = {
    "google_service_account_file": "google_service_account.json",
    "google_oauth_client_secret_file": "google_client_secret.json",
    "google_oauth_token_cache": "google_token.json",
    "claude_credentials_file": "claude_credentials.json",
}


@lru_cache
def _base_settings() -> Settings:
    """Environment-sourced settings. Cached: these come from the process
    environment, set once at container start, and never change at runtime.
    """
    return Settings()


def _global_overrides_path() -> Path:
    return Path(_base_settings().journal_data_dir) / "settings_overrides.json"


def _per_admin_overrides_path(user_id: str) -> Path:
    return Path(_base_settings().journal_data_dir) / "settings" / f"{user_id}.json"


# The secrets volume mount (docker-compose.yml): every credential file.
SECRETS_DIR = Path("/secrets")


def per_admin_secrets_dir(user_id: str) -> Path:
    """Where a given admin's uploaded credential files live -- a
    subdirectory of the same /secrets volume mount every other credential
    already used, just namespaced per admin instead of flat.
    """
    return SECRETS_DIR / user_id


# Keyed by the overrides file's own path (as a string) rather than a
# single fixed location, since there can now be many of these (one global
# + one per admin). Each holds the file's last good contents and which
# version of the file that was (`_file_version`).
_overrides_caches: dict[str, dict] = {}
_overrides_lock = threading.Lock()


def _file_version(stat: os.stat_result) -> tuple:
    """Changes whenever the file does. Every save swaps in a new file
    (`write_atomically`), so the inode and change time tell two saves apart
    even inside one tick of the file clock, which the modified time alone
    can't (it moves every few milliseconds)."""
    return (stat.st_mtime_ns, stat.st_ctime_ns, stat.st_size, stat.st_ino)


def _load_overrides_file(path: Path) -> dict:
    key = str(path)
    with _overrides_lock:
        cache = _overrides_caches.setdefault(key, {"version": None, "data": {}})
        try:
            version = _file_version(path.stat())
        except FileNotFoundError:
            cache["version"] = None
            cache["data"] = {}
            return {}
        if version != cache["version"]:
            try:
                data = json.loads(path.read_text())
            except (json.JSONDecodeError, OSError, UnicodeDecodeError):
                # Not remembered, so the next call reads the file again; and
                # meanwhile the last good copy, not the defaults (no model, no
                # engine, no key). Caching this as "no settings" used to keep
                # a copy caught half-written until the next save (audit #31).
                # Saves swap the whole file in now, so this means a damaged
                # file: said once per version of it.
                if cache.get("unreadable") != version:
                    cache["unreadable"] = version
                    log.warning("settings file %s can't be read; using the last copy read", path)
                return dict(cache["data"])
            cache["data"] = data if isinstance(data, dict) else {}
            cache["version"] = version
        return dict(cache["data"])


def _read_overrides_for_update(path: Path) -> dict:
    """The file as it is now (not this process's cached copy: another
    process may have saved since), for `_write_overrides_file` to change.
    A damaged file is set aside, not overwritten, so its settings can
    still be recovered by hand; the save then starts from the last good
    copy this process read."""
    try:
        text = path.read_text()
    except FileNotFoundError:
        return {}
    try:
        data = json.loads(text)
        if isinstance(data, dict):
            return data
    except json.JSONDecodeError:
        pass
    aside = path.with_name(f"{path.name}.unreadable-{datetime.now(timezone.utc):%Y%m%dT%H%M%S%f}")
    os.replace(path, aside)
    log.error("settings file %s couldn't be read; kept it as %s and saved from the last good copy", path, aside.name)
    with _overrides_lock:
        return dict(_overrides_caches.get(str(path), {}).get("data") or {})


def _write_overrides_file(path: Path, updates: dict, allowed_fields: set) -> None:
    """Read, change and save under a file lock, swapping the whole file in.
    The api's processes and the worker save the same file (the worker on
    most ticks: failure counts, heartbeats, Vision pauses). Saved in place
    with no lock, 2% of reads in a stress test found it empty, and two
    saves at once wiped an admin's model, engine and API key (audit #31)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with locked(path):
        current = _read_overrides_for_update(path)
        current.update({k: v for k, v in updates.items() if k in allowed_fields})
        write_atomically(path, json.dumps(current, indent=2))
    key = str(path)
    with _overrides_lock:
        if key in _overrides_caches:
            _overrides_caches[key]["version"] = None  # force a re-read on the next load in THIS process


def get_settings(user_id: str | None = None) -> Settings:
    """The effective settings: env/.env values with the global overrides
    layered on top, and -- when `user_id` is given -- that admin's own
    overrides layered on top of *that*. Re-checks each overrides file's
    mtime on every call (cheap -- a few bytes) rather than caching the
    merged result, so a save from the settings page is visible on the
    very next call, in this process or any other sharing the same data
    volume.

    `user_id=None` means "no admin scoping" -- global fields still apply,
    but per-admin fields fall back to the plain bootstrap `Settings`
    defaults (the pre-multi-admin flat /secrets paths). That's the right
    behavior for a `Project` row that predates `credential_owner_id`
    (nullable, see models.py), not a bug to special-case away.
    """
    merged: dict = {}

    global_overrides = _load_overrides_file(_global_overrides_path())
    merged.update({k: v for k, v in global_overrides.items() if k in GLOBAL_FIELDS})

    if user_id:
        for field, filename in _PER_ADMIN_PATH_DEFAULTS.items():
            merged[field] = str(per_admin_secrets_dir(user_id) / filename)
        per_admin_overrides = _load_overrides_file(_per_admin_overrides_path(user_id))
        merged.update({k: v for k, v in per_admin_overrides.items() if k in PER_ADMIN_FIELDS})

    if not merged:
        return _base_settings()
    return _base_settings().model_copy(update=merged)


def write_overrides(updates: dict, user_id: str | None = None) -> Settings:
    """Merges `updates` into the global and/or per-admin overrides file as
    appropriate (silently drops any key in neither whitelist) and returns
    the new effective Settings for `user_id`.
    """
    global_updates = {k: v for k, v in updates.items() if k in GLOBAL_FIELDS}
    per_admin_updates = {k: v for k, v in updates.items() if k in PER_ADMIN_FIELDS}

    if global_updates:
        _write_overrides_file(_global_overrides_path(), global_updates, GLOBAL_FIELDS)
    if per_admin_updates:
        if not user_id:
            raise ValueError("per-admin settings require a user_id")
        _write_overrides_file(_per_admin_overrides_path(user_id), per_admin_updates, PER_ADMIN_FIELDS)

    return get_settings(user_id)
