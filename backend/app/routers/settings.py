import json
import os
from datetime import datetime
from pathlib import Path

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from sqlalchemy.orm import Session

from app.timeutil import utcnow
from app.auth import CurrentUser, require_admin
from app.config import Settings, get_settings, write_overrides
from app.db import get_db
from app.schemas import SettingsUpdate
from app.services.transcribe import record_cli_check

router = APIRouter(prefix="/admin/settings", tags=["settings"])


def _public_view(settings: Settings) -> dict:
    """Never returns a secret's actual value -- just whether it's set, and
    for the Anthropic key, its last 4 characters so an admin can tell which
    key is active without the full value crossing the network again.
    """
    return {
        "authelia_user_header": settings.authelia_user_header,
        "authelia_groups_header": settings.authelia_groups_header,
        "authelia_email_header": settings.authelia_email_header,
        "journal_admin_group": settings.journal_admin_group,
        "google_auth_mode": settings.google_auth_mode,
        "google_service_account_file": settings.google_service_account_file,
        "google_service_account_present": os.path.exists(settings.google_service_account_file),
        "google_oauth_client_secret_file": settings.google_oauth_client_secret_file,
        "google_oauth_client_secret_present": os.path.exists(settings.google_oauth_client_secret_file),
        "google_oauth_token_cache": settings.google_oauth_token_cache,
        "google_oauth_token_present": os.path.exists(settings.google_oauth_token_cache),
        "anthropic_api_key_set": bool(settings.anthropic_api_key),
        "anthropic_api_key_last4": settings.anthropic_api_key[-4:] if settings.anthropic_api_key else None,
        "claude_credentials_present": os.path.exists(settings.claude_credentials_file),
        "journal_default_engine": settings.journal_default_engine,
        "journal_default_model": settings.journal_default_model,
        "google_vision_enabled": settings.google_vision_enabled,
        "transcription_enabled": settings.transcription_enabled,
        "batch_min_pages": settings.batch_min_pages,
        "cli_max_calls_per_5h": settings.cli_max_calls_per_5h,
        "cli_max_calls_per_day": settings.cli_max_calls_per_day,
        "cli_max_calls_per_week": settings.cli_max_calls_per_week,
        "cli_week_reset_day": settings.cli_week_reset_day,
        "cli_week_reset_time": settings.cli_week_reset_time,
        "cli_timezone": settings.cli_timezone,
        "cli_heartbeat_interval_hours": settings.cli_heartbeat_interval_hours,
        "cli_last_heartbeat_at": settings.cli_last_heartbeat_at,
        "cli_credential_error": settings.cli_credential_error,
    }


@router.get("")
def get_settings_view(current: CurrentUser = Depends(require_admin)):
    """Always "my own settings" -- these are per-admin now (Drive/Vision
    credentials, Anthropic key, default engine/model), scoped to
    `current.user.id`. A second admin editing their own settings never
    touches this admin's values at all, by construction.
    """
    return _public_view(get_settings(current.user.id))


@router.put("")
def update_settings(body: SettingsUpdate, current: CurrentUser = Depends(require_admin), db: Session = Depends(get_db)):
    updates = body.model_dump(exclude_unset=True)

    # Validate a newly-entered Anthropic key immediately -- a free
    # call, so saving a bad key fails loudly here rather than only
    # surfacing the next time a real batch is submitted.
    new_key = updates.get("anthropic_api_key")
    if new_key:
        from app.services.anthropic_key import check_anthropic_key

        result = check_anthropic_key(new_key)
        if not result["valid"]:
            raise HTTPException(status_code=400, detail=f"This key doesn't look valid: {result['detail']}")

    # transcription_enabled's edge, not just its new value, drives two
    # Batch-API-specific safety behaviors (see BATCH_AUTO_SUBMIT_ARM_DELAY_
    # SECONDS and cancel_in_flight_batches in batch_submit.py) -- claude -p
    # doesn't need either: it's already throttled to a slow drip and only
    # spends Pro/Max plan usage, not a live API bill.
    canceled_batches: list[str] = []
    if "transcription_enabled" in updates:
        was_enabled = get_settings(current.user.id).transcription_enabled
        now_enabled = updates["transcription_enabled"]
        if now_enabled and not was_enabled:
            updates["batch_auto_submit_armed_at"] = utcnow().isoformat()
        elif was_enabled and not now_enabled:
            from app.services.batch_submit import cancel_in_flight_batches

            canceled_batches = cancel_in_flight_batches(db, current.user.id)

    new_settings = write_overrides(updates, current.user.id)
    view = _public_view(new_settings)
    if canceled_batches:
        view["canceled_batches"] = canceled_batches
    return view


_CREDENTIAL_TARGETS = {
    "service_account": "google_service_account_file",
    "oauth_client_secret": "google_oauth_client_secret_file",
}


def _own_secrets_target(path: str, user_id: str) -> Path:
    """`path` resolved, provided it's inside this admin's own
    per_admin_secrets_dir -- otherwise a 400 and nothing is written.
    SettingsUpdate no longer accepts the path fields at all (audit
    2026-12-15 #7), so this only bites a leftover per-admin override from
    before that, or a hand-edited overrides file: an upload must never be
    able to overwrite another admin's credential or an arbitrary file the
    api can write. Looked up through the module (not imported by name) so
    tests that redirect per_admin_secrets_dir into tmp_path apply here too.
    """
    from app import config

    target = Path(path).resolve()
    root = config.per_admin_secrets_dir(user_id).resolve()
    if not target.is_relative_to(root):
        raise HTTPException(
            status_code=400,
            detail=f"Refusing to write a credential outside your own secrets directory ({root}); "
            f"a settings override points this file at {target}.",
        )
    return target


@router.post("/google-credential")
async def upload_google_credential(
    kind: str,
    acknowledged_shared_credential: bool = False,
    file: UploadFile = File(...),
    current: CurrentUser = Depends(require_admin),
):
    """Saves an uploaded Google credential JSON straight to the path this
    admin's own Drive/Vision access is configured to read it from -- the
    same file a `scp` would have landed, just uploaded through the
    settings page instead.

    `acknowledged_shared_credential` must be explicitly true: this one
    credential is used for every project this admin creates and every
    member (including other admins) invited into those projects, not
    scoped per-project or per-person. Enforced server-side, not just by
    the frontend showing a confirmation dialog first, since this is a
    real, easy-to-get-wrong access-boundary fact about the credential
    being uploaded.
    """
    if not acknowledged_shared_credential:
        raise HTTPException(
            status_code=400,
            detail="Must acknowledge that this credential is shared across every project you own and everyone in them.",
        )

    field = _CREDENTIAL_TARGETS.get(kind)
    if field is None:
        raise HTTPException(status_code=400, detail="kind must be 'service_account' or 'oauth_client_secret'")

    contents = await file.read()
    try:
        json.loads(contents)
    except json.JSONDecodeError:
        raise HTTPException(status_code=400, detail="Uploaded file is not valid JSON")

    target = _own_secrets_target(getattr(get_settings(current.user.id), field), current.user.id)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(contents)
    # A new credential is worth trying at once rather than after a Vision
    # pause runs out (audit #10). The failure count stays, so if it still
    # doesn't work, one more failure pauses again.
    write_overrides({"google_vision_paused_until": None, "google_vision_pause_reason": None}, current.user.id)
    return {"ok": True, "path": str(target)}


@router.get("/anthropic-api-status")
def anthropic_api_status(current: CurrentUser = Depends(require_admin)):
    """On-demand recheck of the currently-saved key -- catches a key that
    was valid when entered but has since expired or been revoked, since
    that can happen at any time without the admin touching Settings.
    """
    from app.services.anthropic_key import check_anthropic_key

    return check_anthropic_key(get_settings(current.user.id).anthropic_api_key)


@router.post("/claude-credential")
async def upload_claude_credential(file: UploadFile = File(...), current: CurrentUser = Depends(require_admin)):
    """Saves an uploaded `~/.claude/.credentials.json` to this admin's own
    path -- the file a normal, interactive `claude login` on the admin's
    own machine produces. Deliberately *not* the pty-driven setup-token/
    auth-login automation this used to be: both of the CLI's scripted/
    headless auth paths turned out to be broken upstream (see CLAUDE.md's
    "claude -p engine currently blocked" note) -- a real terminal login,
    done once, is the only path confirmed to actually work, so that's
    what this uploads instead of trying to drive.
    """
    contents = await file.read()
    try:
        parsed = json.loads(contents)
    except json.JSONDecodeError:
        raise HTTPException(status_code=400, detail="Uploaded file is not valid JSON")
    if "claudeAiOauth" not in parsed:
        raise HTTPException(status_code=400, detail="Doesn't look like a claude .credentials.json file (missing claudeAiOauth)")

    target = _own_secrets_target(get_settings(current.user.id).claude_credentials_file, current.user.id)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(contents)
    # Optimistic: a fresh upload is the admin's own fix for exactly the
    # "inactive" state this field records, so clear it immediately
    # rather than leaving the setup banner red until the next heartbeat
    # (up to cli_heartbeat_interval_hours away) or real cli attempt
    # happens to run. If it's somehow still bad, the next heartbeat or
    # attempt sets it again.
    write_overrides({"cli_credential_error": None}, current.user.id)
    return {"ok": True}


@router.post("/claude-cli/check")
def claude_cli_check(current: CurrentUser = Depends(require_admin)):
    """Runs one real (cheap) `claude -p` call through the claude_cli
    service with this admin's uploaded credential -- `claude auth status`
    alone isn't trustworthy here: the setup-token bug this replaced showed
    "logged in" while every real call still 401'd, so this checks the
    thing that actually matters.
    """
    import httpx

    settings = get_settings(current.user.id)
    if not os.path.exists(settings.claude_credentials_file):
        raise HTTPException(status_code=400, detail="No credential uploaded yet")
    try:
        resp = httpx.post(f"{settings.claude_cli_base_url}/verify", json={"owner_id": current.user.id}, timeout=30)
        resp.raise_for_status()
    except httpx.HTTPError as exc:
        raise HTTPException(status_code=502, detail=f"Couldn't reach the claude_cli service: {exc}")
    # Same real check, and the same reading of it, as the worker's
    # heartbeat -- so clicking "Check it works" after a fix clears the
    # setup banner at once, and clicking it during a usage limit records
    # the limit rather than a broken credential (audit #8).
    return record_cli_check(current.user.id, resp.json())


@router.get("/cli-usage")
def cli_usage(current: CurrentUser = Depends(require_admin), db: Session = Depends(get_db)):
    """Live used/max + next-reset time for each of the three claude -p
    windows, for the Settings page -- the same numbers
    check_cli_usage_caps actually enforces, computed fresh on each
    request rather than cached, since a call can land at any moment.
    """
    from app.services.cli_usage import get_cli_usage_summary

    settings = get_settings(current.user.id)
    return {"windows": get_cli_usage_summary(db, current.user.id, settings)}


@router.get("/google-api-status")
def google_api_status(current: CurrentUser = Depends(require_admin)):
    """Trial-calls Drive and Vision with whatever credential is currently
    configured for this admin, so a disabled API surfaces right after
    upload instead of only failing later during a real ingest/OCR run.
    See `drive_client.check_api_status` for how each call is interpreted.
    """
    from app.services.drive_client import check_api_status

    try:
        return check_api_status(current.user.id)
    except Exception as exc:
        # Credentials themselves aren't usable yet (missing file, no
        # OAuth consent completed) -- same "not configured" shape either
        # API would report, not a 500.
        return {"drive": {"enabled": False, "detail": str(exc)}, "vision": {"enabled": False, "detail": str(exc)}}
