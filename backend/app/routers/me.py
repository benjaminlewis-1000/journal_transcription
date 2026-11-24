from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.auth import CurrentUser, get_current_user
from app.db import get_db

router = APIRouter(tags=["me"])


def _public_view(current: CurrentUser) -> dict:
    return {
        "id": current.user.id,
        "auth_subject": current.user.auth_subject,
        "display_name": current.user.display_name,
        "is_admin": current.is_admin,
        "timezone": current.user.timezone,
    }


@router.get("/me")
def whoami(current: CurrentUser = Depends(get_current_user)):
    """Lets the frontend know who's logged in and whether to show
    admin-only UI (the setup banner, the Admin nav link) without probing an
    admin route and handling the 403 itself.
    """
    return _public_view(current)


class MyPreferencesUpdate(BaseModel):
    timezone: str | None = None


@router.patch("/me")
def update_my_preferences(body: MyPreferencesUpdate, current: CurrentUser = Depends(get_current_user), db: Session = Depends(get_db)):
    """Self-service -- any authenticated user sets their own display
    preferences, not admin-gated the way project/credential settings
    are (see User.timezone).
    """
    if body.timezone is not None:
        current.user.timezone = body.timezone
    db.commit()
    return _public_view(current)
