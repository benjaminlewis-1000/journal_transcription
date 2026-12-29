"""Google Drive access, in either of the two auth modes documented in
docs/SETUP.md. Callers (ingest.py) only use `DriveClient`; they don't care
which mode is behind it.

The same credential this module builds is also what `vision_ocr.py` uses
for Google Vision OCR -- one Google Cloud project/service account for
both, rather than a separate upload for each, since in practice that's
usually a single already-existing project (e.g. one already set up for
handwriting OCR) rather than two. `SCOPES` below covers both APIs for
that reason.
"""
from __future__ import annotations

import io
import os
from dataclasses import dataclass
from pathlib import Path

from google.auth.credentials import Credentials as BaseCredentials
from google.auth.transport.requests import Request as GoogleAuthRequest
from google.oauth2 import service_account
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError
from googleapiclient.http import MediaIoBaseDownload

from app.config import get_settings

SCOPES = [
    "https://www.googleapis.com/auth/drive.readonly",
    "https://www.googleapis.com/auth/cloud-vision",
]


@dataclass
class DriveFile:
    id: str
    name: str
    modified_time: str
    size: int


@dataclass
class DriveFolder:
    id: str
    name: str


def _service_account_credentials(user_id: str | None):
    settings = get_settings(user_id)
    return service_account.Credentials.from_service_account_file(
        settings.google_service_account_file, scopes=SCOPES
    )


def _oauth_credentials(user_id: str | None):
    """Loads a cached token if present and valid, refreshing as needed.
    Does NOT run the interactive consent flow — that's `run_oauth_flow`
    below, invoked explicitly via `journal auth google` since it needs a
    browser and shouldn't happen implicitly inside a worker loop.
    """
    settings = get_settings(user_id)
    creds = None
    if os.path.exists(settings.google_oauth_token_cache):
        creds = Credentials.from_authorized_user_file(settings.google_oauth_token_cache, SCOPES)
    if creds and creds.expired and creds.refresh_token:
        creds.refresh(GoogleAuthRequest())
        with open(settings.google_oauth_token_cache, "w") as f:
            f.write(creds.to_json())
    if not creds or not creds.valid:
        raise RuntimeError(
            "No valid Google OAuth token cached. Run `journal auth google` to "
            "complete the one-time browser consent flow (see docs/SETUP.md)."
        )
    return creds


def run_oauth_flow(user_id: str | None) -> None:
    """Interactive, one-time: `python -m cli journal auth google --user <id-or-auth_subject>`."""
    settings = get_settings(user_id)
    flow = InstalledAppFlow.from_client_secrets_file(settings.google_oauth_client_secret_file, SCOPES)
    creds = flow.run_local_server(port=0)
    Path(settings.google_oauth_token_cache).parent.mkdir(parents=True, exist_ok=True)
    with open(settings.google_oauth_token_cache, "w") as f:
        f.write(creds.to_json())


def get_shared_credentials(user_id: str | None = None) -> BaseCredentials:
    """The one credential both Drive access and Vision OCR use -- exposed
    (not just internal to this module) so `vision_ocr.py` builds its
    client from the exact same source instead of needing its own.

    `user_id` identifies *which admin's* credential to use -- the
    project's `credential_owner_id` for anything project-scoped
    (ingest/transcribe/Vision OCR), or the logged-in admin's own id for
    the settings page / folder picker, where there's no project yet.
    `None` falls back to the legacy global/bootstrap credential (see
    `get_settings`).
    """
    settings = get_settings(user_id)
    if settings.google_auth_mode == "oauth":
        return _oauth_credentials(user_id)
    return _service_account_credentials(user_id)


def _tiny_blank_jpeg() -> bytes:
    """A guaranteed-valid 1x1 JPEG, built with Pillow (already a
    dependency) rather than a hand-written byte blob -- a malformed image
    would make Vision return a "bad image" error that looks like "API not
    enabled" to a naive check, misreporting a working API as disabled.
    """
    import io as _io

    from PIL import Image

    buf = _io.BytesIO()
    Image.new("RGB", (1, 1), "white").save(buf, format="JPEG")
    return buf.getvalue()


def check_api_status(user_id: str | None = None) -> dict:
    """Trial-calls Drive and Vision with whatever credential is currently
    configured for `user_id` (the logged-in admin), rather than querying
    the Service Usage API (which would need an extra IAM grant beyond
    what either API itself requires) -- each API's own error message
    already says clearly enough when it's the API being disabled
    specifically, vs. some other problem. Meant to be called right after
    a credential is uploaded (service account mode) so a disabled API
    surfaces immediately instead of failing silently during the next real
    ingest/OCR run.
    """
    def _check(build_and_call):
        try:
            build_and_call(get_shared_credentials(user_id))
            return {"enabled": True, "detail": None}
        except HttpError as exc:
            reason = ""
            try:
                reason = exc.error_details[0].get("reason", "") if exc.error_details else ""
            except (AttributeError, IndexError, TypeError):
                pass
            message = str(exc)
            if reason in ("SERVICE_DISABLED", "accessNotConfigured") or "has not been used in project" in message:
                return {"enabled": False, "detail": "API is not enabled for this Google Cloud project."}
            return {"enabled": False, "detail": message}
        except Exception as exc:  # credentials themselves unusable, etc.
            return {"enabled": False, "detail": str(exc)}

    def _drive_call(creds):
        build("drive", "v3", credentials=creds, cache_discovery=False).files().list(pageSize=1, fields="files(id)").execute()

    def _vision_call(creds):
        from google.cloud import vision

        client = vision.ImageAnnotatorClient(credentials=creds)
        client.document_text_detection(image=vision.Image(content=_tiny_blank_jpeg()), retry=None, timeout=30)

    return {"drive": _check(_drive_call), "vision": _check(_vision_call)}


def _quoted(value: str) -> str:
    """`value` as a quoted string in a Drive search, its quotes and
    backslashes escaped: an id with a ' in it used to break the search
    (audit #38). Real Drive ids never have either."""
    return "'" + value.replace("\\", "\\\\").replace("'", "\\'") + "'"


class DriveClient:
    def __init__(self, user_id: str | None = None):
        self._service = build("drive", "v3", credentials=get_shared_credentials(user_id), cache_discovery=False)

    def list_files(self, folder_id: str) -> list[DriveFile]:
        files: list[DriveFile] = []
        page_token = None
        query = f"{_quoted(folder_id)} in parents and trashed = false"
        while True:
            resp = (
                self._service.files()
                .list(
                    q=query,
                    fields="nextPageToken, files(id, name, modifiedTime, size)",
                    pageToken=page_token,
                )
                .execute()
            )
            for f in resp.get("files", []):
                files.append(
                    DriveFile(
                        id=f["id"],
                        name=f["name"],
                        modified_time=f.get("modifiedTime", ""),
                        size=int(f.get("size", 0)),
                    )
                )
            page_token = resp.get("nextPageToken")
            if not page_token:
                break
        return files

    def list_folders(self, parent_id: str | None) -> list[DriveFolder]:
        """Folders only, for the project-creation folder picker. With no
        `parent_id`, lists folders shared with this app's Drive identity
        directly (the picker's root) -- a service account's own "My Drive"
        is otherwise empty, so `sharedWithMe` is the only way to discover
        anything without already knowing a folder ID. With a `parent_id`,
        lists that folder's immediate subfolders instead, letting the
        picker descend into a shared folder's structure.
        """
        folders: list[DriveFolder] = []
        page_token = None
        if parent_id:
            query = f"{_quoted(parent_id)} in parents and mimeType = 'application/vnd.google-apps.folder' and trashed = false"
        else:
            query = "sharedWithMe = true and mimeType = 'application/vnd.google-apps.folder' and trashed = false"
        while True:
            resp = (
                self._service.files()
                .list(q=query, fields="nextPageToken, files(id, name)", pageToken=page_token)
                .execute()
            )
            for f in resp.get("files", []):
                folders.append(DriveFolder(id=f["id"], name=f["name"]))
            page_token = resp.get("nextPageToken")
            if not page_token:
                break
        return folders

    def download(self, file_id: str, dest_path: str) -> None:
        request = self._service.files().get_media(fileId=file_id)
        buf = io.BytesIO()
        downloader = MediaIoBaseDownload(buf, request)
        done = False
        while not done:
            _, done = downloader.next_chunk()
        with open(dest_path, "wb") as f:
            f.write(buf.getvalue())
