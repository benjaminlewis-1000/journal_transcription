from fastapi import APIRouter, Depends

from app.auth import CurrentUser, get_current_user

router = APIRouter(tags=["me"])


@router.get("/me")
def whoami(current: CurrentUser = Depends(get_current_user)):
    """Lets the frontend know who's logged in and whether to show
    admin-only UI (the setup banner, the Admin nav link) without probing an
    admin route and handling the 403 itself.
    """
    return {
        "id": current.user.id,
        "auth_subject": current.user.auth_subject,
        "display_name": current.user.display_name,
        "is_admin": current.is_admin,
    }
