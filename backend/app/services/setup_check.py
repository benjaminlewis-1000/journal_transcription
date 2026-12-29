"""Computes what's still missing before the app is actually usable, for the
admin-only setup banner. Deliberately file-existence checks, not live
network calls (e.g. refreshing an OAuth token) — this runs on every admin
page load, so it needs to stay cheap and side-effect-free.
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path

from sqlalchemy.orm import Session

from app.timeutil import utcnow
from app.config import get_settings
from app.models import Notebook, Page, Project, Scan
from app.services.notebook_pages import project_membership_clause


@dataclass
class SetupIssue:
    id: str
    severity: str  # "error" | "warning"
    title: str
    detail: str
    steps: list[str] = field(default_factory=list)
    # {"label": str, "to": str} -- an in-app route to fix it, if there is one --
    # or {"label": str, "post": str, "confirm": str}: an API call the banner
    # makes after asking `confirm`.
    action: dict | None = None


def check_setup(db: Session, user_id: str | None = None) -> list[SetupIssue]:
    """Scoped to the logged-in admin's *own* domain -- their own projects
    and their own credentials (see app/config.py's per-admin settings),
    not the whole app. A second admin's missing Anthropic key isn't this
    admin's problem to see or fix.
    """
    settings = get_settings(user_id)
    issues: list[SetupIssue] = []

    projects = db.query(Project).filter_by(archived=False, credential_owner_id=user_id).all()

    if not projects:
        issues.append(
            SetupIssue(
                id="no_projects",
                severity="warning",
                title="No projects yet",
                detail="Nothing can be ingested or transcribed until you create at least one project.",
                steps=["Go to Admin → Projects and create one."],
                action={"label": "Create a project", "to": "/admin#projects"},
            )
        )

    issues.extend(_check_backup(settings))
    issues.extend(_check_worker(settings))
    issues.extend(_check_submissions(projects))
    issues.extend(_check_uploads(db, projects))
    issues.extend(_check_originals(db, projects))
    issues.extend(_check_transcription_failures(db, projects))
    issues.extend(_check_vision_failures(db, projects, settings))
    issues.extend(_check_ingest_failures(projects))

    # Same credential backs both Drive access and Vision OCR (see
    # drive_client.get_shared_credentials), so either needing it is reason
    # enough to check for it -- not just a Drive-sourced project.
    needs_google_credentials = any(p.source_type == "drive" for p in projects) or settings.google_vision_enabled
    if needs_google_credentials:
        issues.extend(_check_drive_credentials(settings, vision_enabled=settings.google_vision_enabled))

    # Written by the worker when the heartbeat fails or several real
    # transcriptions fail in a row (batch_submit.MAX_CLI_FAILURES_IN_A_ROW),
    # which pauses cli auto-submit -- surfaced here rather than only in
    # worker logs, since otherwise nothing transcribes and nobody knows
    # why. Cleared the next time the heartbeat or "Check it works"
    # succeeds. A bad login is only one cause (audit #9), so the steps
    # cover both rather than guess from the message.
    if settings.cli_credential_error:
        issues.append(
            SetupIssue(
                id="claude_cli_credential_inactive",
                severity="error",
                title="claude -p transcription is paused",
                detail=settings.cli_credential_error,
                steps=[
                    "If it says you're not logged in or the credential is invalid: run `claude login` again "
                    "on a real terminal and upload the fresh ~/.claude/.credentials.json in Admin → Settings.",
                    "Otherwise, fix what the message describes, then click \"Check it works\" in Admin → Settings "
                    "(the daily check also lifts the pause). Until a page succeeds, one more failure pauses it again.",
                ],
                action={"label": "Open Settings", "to": "/admin/settings"},
            )
        )

    if not settings.anthropic_api_key:
        issues.append(
            SetupIssue(
                id="anthropic_api_key",
                severity="warning",
                title="No Anthropic API key configured",
                detail="The Batch API transcription engine needs ANTHROPIC_API_KEY. "
                "Skip this if you only plan to use the claude -p / Pro-plan engine.",
                steps=[
                    "Get a key from the Claude Console (console.claude.com) → API Keys.",
                    "Add prepaid credit and turn auto-reload OFF.",
                    "Paste it into Admin → Settings — no restart needed.",
                ],
                action={"label": "Open Settings", "to": "/admin/settings"},
            )
        )

    return issues


def _check_drive_credentials(settings, vision_enabled: bool = False) -> list[SetupIssue]:
    needs = "A Drive-sourced project and/or Vision OCR need" if vision_enabled else "At least one project uses a Drive source and can't ingest until"

    if settings.google_auth_mode == "service_account":
        if not os.path.exists(settings.google_service_account_file):
            return [
                SetupIssue(
                    id="google_service_account_missing",
                    severity="error",
                    title="Google service account key not found",
                    detail=f"GOOGLE_AUTH_MODE is 'service_account' but "
                    f"{settings.google_service_account_file} doesn't exist. "
                    f"{needs} this is fixed.",
                    steps=[
                        "See docs/SETUP.md §2b (Service account).",
                        "Download the service account's JSON key and upload it from Admin → Settings.",
                        "Share any Drive project folders with the service account's email address.",
                    ],
                    action={"label": "Open Settings", "to": "/admin/settings"},
                )
            ]
        return []

    if settings.google_auth_mode == "oauth":
        if not os.path.exists(settings.google_oauth_token_cache):
            return [
                SetupIssue(
                    id="google_oauth_not_authorized",
                    severity="error",
                    title="Google OAuth consent not completed",
                    detail=f"GOOGLE_AUTH_MODE is 'oauth' but no cached token was found. {needs} this is fixed.",
                    steps=[
                        "See docs/SETUP.md §2b (OAuth).",
                        "Upload the OAuth client secret JSON from Admin → Settings.",
                        "Run: docker compose run --rm api python -m cli auth google",
                        "Complete the one-time browser consent as the Google account that can see the relevant Drive folders.",
                    ],
                    action={"label": "Open Settings", "to": "/admin/settings"},
                )
            ]
        return []

    return [
        SetupIssue(
            id="google_auth_mode_invalid",
            severity="error",
            title=f"Unknown GOOGLE_AUTH_MODE: '{settings.google_auth_mode}'",
            detail="Expected 'service_account' or 'oauth'.",
            steps=["Fix GOOGLE_AUTH_MODE in .env."],
        )
    ]


BACKUP_STATUS_FILE = "backup_status.json"
# The backup runs nightly; past this, a night was missed.
BACKUP_STALE_HOURS = 36


# The worker finishes a pass every minute; this long without one means it
# has hung or died (see worker._record_heartbeat).
WORKER_STALLED_AFTER = timedelta(minutes=15)
WORKER_HEARTBEAT_FILE = "worker_heartbeat.json"
# How long an interrupted submission stays on the banner.
SUBMIT_INTERRUPTED_SHOWN_FOR = timedelta(hours=24)


def _check_worker(settings, now: datetime | None = None) -> list[SetupIssue]:
    """Whether the background worker is still finishing its passes -- a
    hang or crash anywhere in it shows here rather than only as things
    quietly not happening (audit #26). App-wide, so every admin sees it."""
    now = now or datetime.now(timezone.utc)
    path = Path(settings.journal_data_dir) / WORKER_HEARTBEAT_FILE
    try:
        finished = datetime.fromisoformat(json.loads(path.read_text())["finished_at"])
    except FileNotFoundError:
        finished = None
    except (OSError, ValueError, KeyError) as exc:
        return [SetupIssue(id="worker_heartbeat_unreadable", severity="error", title="Can't tell whether the background worker is running", detail=str(exc))]
    if finished is not None and now - finished < WORKER_STALLED_AFTER:
        return []
    detail = (
        f"It last finished a pass {_ago(now - finished)}; it normally runs one every minute."
        if finished is not None
        else "It hasn't reported finishing a pass yet; it normally runs one every minute."
    )
    return [
        SetupIssue(
            id="worker_stalled",
            severity="error",
            title="The background worker has stalled",
            detail=detail + " Until it's running again, nothing new is picked up from Drive, transcribed, read by Vision OCR or checked.",
            steps=[
                "Restart it on the server: docker compose restart worker",
                "If it stalls again, its log shows where: docker compose logs --tail 200 worker",
            ],
        )
    ]


def _check_submissions(projects: list[Project], now: datetime | None = None) -> list[SetupIssue]:
    """Submissions that failed or stopped partway (audit #26), which
    otherwise only reach the worker's log."""
    now = now or utcnow()
    issues: list[SetupIssue] = []
    for project in projects:
        if project.last_submit_error:
            issues.append(
                SetupIssue(
                    id=f"submit_error_{project.id}",
                    severity="error",
                    title=f"Automatic submission for '{project.name}' is failing",
                    detail=project.last_submit_error,
                    steps=[
                        "It tries again every minute; the pages wait, ready, in the meantime.",
                        "If it's the Anthropic key or its credit, fix it in Admin → Settings.",
                    ],
                    action={"label": "Open Settings", "to": "/admin/settings"},
                )
            )
        at = project.submit_interrupted_at
        if at is not None and now - at < SUBMIT_INTERRUPTED_SHOWN_FOR:
            issues.append(
                SetupIssue(
                    id=f"submit_interrupted_{project.id}",
                    severity="warning",
                    title=f"A submission for '{project.name}' stopped partway",
                    detail=(
                        f"It was cut off (a crash or a hang) and was found {at:%Y-%m-%d %H:%M} UTC. The next submission "
                        "picked up the pages it hadn't sent; a Batch API upload it was in the middle of is checked "
                        "with Anthropic automatically, so nothing is sent twice."
                    ),
                    steps=["Nothing to do if transcriptions are coming in; this note clears after a day."],
                )
            )
    return issues


def _check_uploads(db: Session, projects: list[Project], now: datetime | None = None) -> list[SetupIssue]:
    """Batch API uploads that never got an answer (app/services/
    batch_uploads.py): a note while the app checks with Anthropic, an
    error with a "Send them again" button when there's no telling, and a
    note for a day after pages were sent again by themselves."""
    from app.models import Batch, Run
    from app.services.batch_uploads import (
        CHECK_AFTER,
        NOT_SENT,
        RESEND_AFTER,
        RESENT_NOTE_FOR,
        RESULTS_KEPT,
        SENDING,
        UNCONFIRMED,
        resent_by_itself,
    )

    now = now or utcnow()
    issues: list[SetupIssue] = []
    by_id = {project.id: project for project in projects}
    uploads = (
        db.query(Batch)
        .filter(Batch.project_id.in_(list(by_id)), Batch.status.in_([SENDING, UNCONFIRMED, NOT_SENT]))
        .order_by(Batch.submitted_at)
    )
    for batch in uploads:
        project = by_id[batch.project_id]
        when = f"{batch.submitted_at:%Y-%m-%d %H:%M} UTC" if batch.submitted_at else "an unknown time"
        if batch.status == NOT_SENT:
            resent = resent_by_itself(batch)
            if resent is None or now - resent["at"] >= RESENT_NOTE_FOR:
                continue
            pages = f"{resent['pages']} page{'s' if resent['pages'] != 1 else ''}"
            issues.append(
                SetupIssue(
                    id=f"upload_resent_{batch.id}",
                    severity="warning",
                    title=f"{pages} in '{project.name}' were sent again after {RESULTS_KEPT.days} days",
                    detail=(
                        f"The upload at {when} never got a clear answer, and in {RESULTS_KEPT.days} days the app couldn't find out "
                        "whether it reached Anthropic. Anthropic deletes a batch's results after that long, so holding the pages "
                        "could no longer save anything: they've gone back to be transcribed the usual way. If that first upload "
                        "did arrive, these pages are paid for twice."
                    ),
                    steps=["Nothing to do: this note goes away by itself after a day."],
                )
            )
            continue
        count = db.query(Run).filter_by(batch_id=batch.id).count()
        pages = f"{count} page{'s' if count != 1 else ''}"
        if batch.status == SENDING:
            if batch.submitted_at and now - batch.submitted_at < CHECK_AFTER:
                # Still being uploaded, as far as anyone knows: nothing to say yet,
                # unless the upload itself already came back without an answer.
                if not batch.error:
                    continue
            issues.append(
                SetupIssue(
                    id=f"upload_checking_{batch.id}",
                    severity="warning",
                    title=f"Checking whether {pages} in '{project.name}' reached Anthropic",
                    detail=(
                        f"The upload at {when} didn't get a clear answer. "
                        f"{batch.error or ''} The pages are held, not sent again, until it's known."
                    ).replace("  ", " "),
                    steps=[
                        f"About {CHECK_AFTER.seconds // 60} minutes after the upload the app asks Anthropic which batches were "
                        "created then. If one has these pages, it's collected as usual; if none does, they're sent again.",
                        "Nothing to do: this clears by itself.",
                    ],
                )
            )
            continue
        by_itself = f"{batch.submitted_at + RESEND_AFTER:%Y-%m-%d}" if batch.submitted_at else "a month after the upload"
        issues.append(
            SetupIssue(
                id=f"upload_unconfirmed_{batch.id}",
                severity="error",
                title=f"Can't tell whether {pages} in '{project.name}' reached Anthropic",
                detail=(
                    f"The upload at {when} got no clear answer, and checking didn't settle it: {batch.error or 'no reason recorded.'} "
                    "The pages are held, so nothing is sent twice on its own."
                ),
                steps=[
                    f"To look first: the Anthropic console lists batches -- one of {count} request{'s' if count != 1 else ''} "
                    f"created around {when} would be it.",
                    "Send them again to have them transcribed. If they did arrive, that means paying for them twice.",
                    "Or leave it: the app checks again every hour, so fixing what stopped the checks settles it by itself. "
                    f"If it still can't tell by {by_itself}, it sends them again by itself -- by then Anthropic has deleted "
                    "the results of any batch from that time, so there'd be nothing left to collect.",
                ],
                action={
                    "label": "Send them again",
                    "post": f"/projects/{project.id}/batches/{batch.id}/resend",
                    "confirm": f"If these {pages} did reach Anthropic, sending them again means paying for them twice. Send them again?",
                },
            )
        )
    return issues


def _check_backup(settings, now: datetime | None = None) -> list[SetupIssue]:
    """Reads what backend/scripts/backup.py (host cron) recorded about its
    last run in <data dir>/backup_status.json -- so a backup that failed,
    or stopped running at all, shows up here rather than only in a log
    file on the host. App-wide, so every admin sees it."""
    now = now or datetime.now(timezone.utc)
    path = Path(settings.journal_data_dir) / BACKUP_STATUS_FILE
    try:
        status = json.loads(path.read_text())
    except FileNotFoundError:
        return [
            SetupIssue(
                id="backup_never_recorded",
                severity="warning",
                title="No backup has been recorded",
                detail="Nothing has recorded a backup of the database, settings and secrets yet.",
                steps=["Set up the nightly backup: docs/SETUP.md (\"Backups\")."],
            )
        ]
    except (OSError, ValueError) as exc:
        return [SetupIssue(id="backup_status_unreadable", severity="error", title="Can't read the backup status", detail=str(exc))]

    last = status.get("last_success_at")
    age = now - datetime.fromisoformat(last) if last else None
    since = f"The last good backup was {_ago(age)}." if age is not None else "There has never been a good backup."
    steps = [
        "See backup.log in the backup folder on the host for the details.",
        "Run it by hand to retry: python3 backend/scripts/backup.py",
    ]
    if not status.get("ok"):
        return [
            SetupIssue(
                id="backup_failed",
                severity="error",
                title="The last backup failed",
                detail=f"{'; '.join(status.get('errors') or ['unknown error'])}. {since}",
                steps=steps,
            )
        ]
    if age is None or age > timedelta(hours=BACKUP_STALE_HOURS):
        return [
            SetupIssue(
                id="backup_stale",
                severity="error",
                title="The backup hasn't run lately",
                detail=f"{since} It should run every night -- is the host's cron job still in place?",
                steps=steps,
            )
        ]
    return []


def _ago(age: timedelta) -> str:
    hours = age.total_seconds() / 3600
    return f"{hours:.0f} hours ago" if hours < 48 else f"{hours / 24:.0f} days ago"


ORIGINALS_LISTED = 5


def _check_originals(db: Session, projects: list[Project]) -> list[SetupIssue]:
    """Originals the worker's check (app/services/originals_check.py)
    found missing or changed -- the only copy of those pages' pixels, so
    this is an error, and it stays up until the file is back. Clears on
    its own within a minute of the file being restored (or re-downloaded
    from Drive). One issue per project."""
    from app.services.originals_check import MISSING, too_many_missing

    issues: list[SetupIssue] = []
    for project in projects:
        in_project = db.query(Scan).join(Notebook, Scan.notebook_id == Notebook.id).filter(Notebook.project_id == project.id)
        troubled = in_project.filter(Scan.original_problem.isnot(None)).order_by(Scan.filename).all()
        if not troubled:
            continue
        total = in_project.count()
        missing = sum(1 for scan in troubled if scan.original_problem == MISSING)
        if too_many_missing(missing, total):
            issues.append(
                SetupIssue(
                    id=f"originals_mostly_missing_{project.id}",
                    severity="error",
                    title=f"{missing} of {total} original scans in '{project.name}' are missing",
                    detail="So many at once usually means the originals folder isn't the right one, or its disk "
                    "isn't mounted, rather than files deleted -- so nothing was re-downloaded from Drive. "
                    "Their pages are held out of transcription and OCR.",
                    steps=[
                        "Check JOURNAL_ORIGINALS_DIR in .env points at the folder holding the originals "
                        f"(it should contain a {project.id} folder), and that its disk is mounted.",
                        "Then recreate the containers: docker compose up -d",
                        "If the files really are gone, restore the folder from backup.",
                    ],
                )
            )
            continue
        listed = "; ".join(
            f"{scan.filename} ({scan.original_problem}): {scan.original_problem_note or ''}".strip()
            for scan in troubled[:ORIGINALS_LISTED]
        )
        more = f"; and {len(troubled) - ORIGINALS_LISTED} more" if len(troubled) > ORIGINALS_LISTED else ""
        count = len(troubled)
        issues.append(
            SetupIssue(
                id=f"originals_{project.id}",
                severity="error",
                title=f"{count} original scan{'s' if count != 1 else ''} in '{project.name}' "
                f"{'are' if count != 1 else 'is'} missing or changed",
                detail=f"Their pages are held out of transcription and OCR until restored. {listed}{more}",
                steps=[
                    "Drive scans are re-downloaded automatically when Drive still has the identical file "
                    "(tried again every 6 hours).",
                    f"Otherwise copy the file back from backup into JOURNAL_ORIGINALS_DIR/{project.id}/ "
                    "under the same name.",
                    "It clears within a minute; to list or re-check now: "
                    "docker compose exec api python -m cli check-originals",
                ],
            )
        )
    return issues


def _check_ingest_failures(projects: list[Project]) -> list[SetupIssue]:
    """Project.last_ingest_error is written by a failed check for new
    scans (a Drive API error, typically) -- the worker's (daily for Drive,
    every pass for a local folder), the projects page's on opening, or the
    Ingest button's -- and cleared by the next one that succeeds, so this
    issue disappears on its own once whatever was wrong heals, same as the
    claude -p credential check above. Before this field existed, an
    auto-discovery failure only ever reached the worker's own container
    logs -- the one ingestion path with no human expected to notice it's
    stuck.
    """
    issues: list[SetupIssue] = []
    for project in projects:
        if project.last_ingest_error:
            issues.append(
                SetupIssue(
                    id=f"auto_ingest_failing_{project.id}",
                    severity="warning",
                    title=f"Checking for new scans is failing for '{project.name}'",
                    detail=project.last_ingest_error,
                    steps=[
                        "Often transient (a Drive API hiccup) -- it clears itself the next time a check succeeds: "
                        "the worker tries a Drive folder again an hour after a failure, and Ingest on the projects "
                        "page checks at once.",
                        "If it keeps failing, check the Drive credential and the folder's sharing permissions.",
                    ],
                )
            )
    return issues


def _check_vision_failures(db: Session, projects: list[Project], settings) -> list[SetupIssue]:
    """Vision OCR paused after failures in a row, and pages it gave up on
    (audit #10) -- otherwise both would only be in the worker's log."""
    from app.models import OcrRun
    from app.services.vision_ocr import MAX_VISION_ATTEMPTS

    issues: list[SetupIssue] = []
    if settings.google_vision_enabled and settings.google_vision_paused_until:
        until = datetime.fromisoformat(settings.google_vision_paused_until)
        when = (
            f"It tries one page again after {until:%Y-%m-%d %H:%M} UTC"
            if until > utcnow()
            else "It tries one page again the next time a page needs OCR"
        )
        issues.append(
            SetupIssue(
                id="vision_ocr_paused",
                severity="error",
                title="Vision OCR is paused after several failures in a row",
                detail=settings.google_vision_pause_reason or "",
                steps=[
                    f"{when}; if that fails too, it pauses again.",
                    "Fix what the message describes. Uploading a Google credential in Admin → Settings retries right away.",
                ],
                action={"label": "Open Settings", "to": "/admin/settings"},
            )
        )
    for project in projects:
        count = (
            db.query(Page)
            .join(Notebook, Page.notebook_id == Notebook.id)
            .outerjoin(OcrRun, OcrRun.page_id == Page.id)
            .filter(project_membership_clause(db, project.id), OcrRun.id.is_(None), Page.ocr_attempts >= MAX_VISION_ATTEMPTS)
            .count()
        )
        if count:
            issues.append(
                SetupIssue(
                    id=f"vision_failures_{project.id}",
                    severity="error",
                    title=f"Vision OCR gave up on {count} page{'s' if count != 1 else ''} in '{project.name}'",
                    detail=f"Each failed {MAX_VISION_ATTEMPTS} times and won't be tried again automatically.",
                    steps=["Open the project's Failed Pages screen to see why, and retry once it's fixed."],
                    action={"label": "View failed pages", "to": f"/projects/{project.id}/failed"},
                )
            )
    return issues


def _check_transcription_failures(db: Session, projects: list[Project]) -> list[SetupIssue]:
    """A page past MAX_TRANSCRIPTION_ATTEMPTS lands at status="errored"
    (see batch_submit.record_transcription_failure) instead of being
    silently resubmitted forever -- this is the only place that ever
    surfaces to an admin, so it has to actually fire here rather than
    staying invisible until someone happens to notice a notebook is
    missing pages. One issue per affected project (not pooled into one),
    since the fix-it link is necessarily project-scoped.
    """
    issues: list[SetupIssue] = []
    for project in projects:
        count = (
            db.query(Page)
            .join(Notebook, Page.notebook_id == Notebook.id)
            .filter(project_membership_clause(db, project.id), Page.status == "errored")
            .count()
        )
        if count:
            issues.append(
                SetupIssue(
                    id=f"transcription_failures_{project.id}",
                    severity="error",
                    title=f"{count} page{'s' if count != 1 else ''} in '{project.name}' failed transcription",
                    detail="Each failed 3 times in a row and won't be retried automatically anymore. "
                    "Fix the underlying cause (if any) and retry them manually.",
                    steps=["Open the project's Failed Pages screen and retry (or investigate) each one."],
                    action={"label": "View failed pages", "to": f"/projects/{project.id}/failed"},
                )
            )
    return issues
