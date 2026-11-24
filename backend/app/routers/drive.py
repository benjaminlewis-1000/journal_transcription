from fastapi import APIRouter, Depends, HTTPException

from app.auth import CurrentUser, require_admin
from app.services.drive_client import DriveClient

router = APIRouter(prefix="/admin/drive", tags=["drive"])


@router.get("/folders")
def list_drive_folders(parent_id: str | None = None, current: CurrentUser = Depends(require_admin)):
    """Backs the new-project folder picker. With no `parent_id`, lists
    folders shared with this app's configured Drive identity (the
    picker's root); otherwise lists that folder's subfolders. 503s with a
    clear message rather than a raw traceback if Drive isn't configured
    yet -- credential files missing, or an OAuth consent never completed
    -- since the frontend needs to tell those apart from "folder not
    found" and show its own inline "not configured" state instead of the
    picker.
    """
    try:
        client = DriveClient(current.user.id)
        return [{"id": f.id, "name": f.name} for f in client.list_folders(parent_id)]
    except Exception as exc:
        # Broad on purpose: credential-file-missing, malformed-JSON, and
        # no-valid-OAuth-token all surface as different exception types
        # from google-auth/googleapiclient, but all mean the same thing to
        # the picker -- "not configured yet," not a 500.
        raise HTTPException(status_code=503, detail=f"Google Drive isn't configured yet: {exc}")
