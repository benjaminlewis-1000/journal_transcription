from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app.auth import CurrentUser, require_admin, require_credential_owner
from app.db import get_db
from app.models import AuditLog, Project, ProjectMember, User
from app.routers.activity import get_usage_rows
from app.schemas import MemberIn
from app.services.review_order import forget_reviewer
from app.services.setup_check import check_setup

router = APIRouter(prefix="/admin", tags=["admin"])


@router.get("/setup-status")
def setup_status(current: CurrentUser = Depends(require_admin), db: Session = Depends(get_db)):
    issues = check_setup(db, current.user.id)
    return [
        {
            "id": i.id,
            "severity": i.severity,
            "title": i.title,
            "detail": i.detail,
            "steps": i.steps,
            "action": i.action,
        }
        for i in issues
    ]


def _audit(db: Session, actor_user_id: str, action: str, target: str, details: dict | None = None):
    db.add(AuditLog(actor_user_id=actor_user_id, action=action, target=target, details=details or {}))


@router.get("/users")
def list_users(current: CurrentUser = Depends(require_admin), db: Session = Depends(get_db)):
    return [
        {"id": u.id, "auth_subject": u.auth_subject, "display_name": u.display_name, "is_admin": u.is_admin}
        for u in db.query(User).all()
    ]


@router.post("/users/preassign")
def preassign_user(auth_subject: str, display_name: str | None = None, current: CurrentUser = Depends(require_admin), db: Session = Depends(get_db)):
    """Creates a `users` row before someone's first login, so access can be
    granted ahead of time (e.g. Mom's project access is ready when she
    signs in through Authelia for the first time).
    """
    existing = db.query(User).filter_by(auth_subject=auth_subject).one_or_none()
    if existing:
        return {"id": existing.id, "already_existed": True}
    user = User(auth_subject=auth_subject, display_name=display_name or auth_subject)
    db.add(user)
    db.flush()
    _audit(db, current.user.id, "preassign_user", user.auth_subject)
    db.commit()
    return {"id": user.id, "already_existed": False}


@router.get("/projects/{project_id}/members")
def list_members(project_id: str, current: CurrentUser = Depends(require_credential_owner), db: Session = Depends(get_db)):
    """Who's in this project and with what role, for the admin screen's
    Members tab -- only for the admin who owns it, as adding and removing
    are. `project_admin` marks that admin: they can do everything here
    with or without a membership row (auth.check_project_role), so the
    screen offers no role or Remove for them; they're listed even without
    a row. The admin first, then by name."""
    project = db.get(Project, project_id)
    rows = (
        db.query(ProjectMember, User)
        .join(User, User.id == ProjectMember.user_id)
        .filter(ProjectMember.project_id == project_id)
        .all()
    )
    members = [
        {
            "user_id": user.id,
            "auth_subject": user.auth_subject,
            "display_name": user.display_name,
            "role": membership.role,
            "project_admin": user.id == project.credential_owner_id,
        }
        for membership, user in rows
    ]
    admin = db.get(User, project.credential_owner_id) if project.credential_owner_id else None
    if admin is not None and not any(m["project_admin"] for m in members):
        members.append(
            {"user_id": admin.id, "auth_subject": admin.auth_subject, "display_name": admin.display_name, "role": "owner", "project_admin": True}
        )
    return sorted(members, key=lambda m: (not m["project_admin"], m["display_name"].lower(), m["auth_subject"]))


@router.post("/projects/{project_id}/members")
def add_member(project_id: str, body: MemberIn, current: CurrentUser = Depends(require_credential_owner), db: Session = Depends(get_db)):
    user = db.query(User).filter_by(auth_subject=body.auth_subject).one_or_none()
    if user is None:
        user = User(auth_subject=body.auth_subject, display_name=body.auth_subject)
        db.add(user)
        db.flush()

    membership = db.query(ProjectMember).filter_by(project_id=project_id, user_id=user.id).one_or_none()
    if membership is None:
        membership = ProjectMember(project_id=project_id, user_id=user.id, role=body.role)
        db.add(membership)
    else:
        membership.role = body.role

    project = db.get(Project, project_id)
    project_label = project.name if project else project_id
    # Authelia username + project name, not raw ids -- audit log entries
    # are meant to be read by a human, not looked up against the DB.
    _audit(db, current.user.id, "set_member_role", f"{project_label}:{user.auth_subject}", {"role": body.role})
    db.commit()
    return {"ok": True}


@router.delete("/projects/{project_id}/members/{user_id}")
def remove_member(project_id: str, user_id: str, current: CurrentUser = Depends(require_credential_owner), db: Session = Depends(get_db)):
    membership = db.query(ProjectMember).filter_by(project_id=project_id, user_id=user_id).one_or_none()
    if membership is None:
        raise HTTPException(status_code=404)
    db.delete(membership)
    # Their place in the review queue would otherwise keep others out of
    # the pages after it for a week (app/services/review_order.py).
    forget_reviewer(db, project_id, user_id)

    user = db.get(User, user_id)
    project = db.get(Project, project_id)
    _audit(db, current.user.id, "remove_member", f"{project.name if project else project_id}:{user.auth_subject if user else user_id}")
    db.commit()
    return {"ok": True}


@router.get("/usage")
def usage_report(project_id: str | None = None, current: CurrentUser = Depends(require_admin), db: Session = Depends(get_db)):
    """Raw per-session rows with their real start/end timestamps -- not
    pre-bucketed into days -- so the frontend can roll them up by day,
    week, month, or an all-time total without the backend needing a
    separate query shape per period. API cost / pages-processed per
    project is a TODO once `runs.cost` is populated by the batch
    collector for a real run.

    Deliberately *not* scoped to `current`'s own domain the way projects
    and credentials are (see `visible_project_ids`) -- usage/activity
    time is household-oversight data, not a secret, so any admin can see
    everyone's, across every project and admin.
    """
    return get_usage_rows(db, project_id=project_id)


@router.get("/audit-log")
def audit_log(current: CurrentUser = Depends(require_admin), db: Session = Depends(get_db)):
    """`target` is written as human-readable text already (Authelia
    username / project name, not raw ids -- see the `_audit` calls
    above), but `actor_user_id` is a bare FK, so it's resolved to
    `actor_auth_subject` here, one batched lookup rather than a query per
    row.
    """
    rows = db.query(AuditLog).order_by(AuditLog.created_at.desc()).limit(500).all()
    actor_ids = {r.actor_user_id for r in rows}
    auth_subjects = {u.id: u.auth_subject for u in db.query(User).filter(User.id.in_(actor_ids)).all()}
    return [
        {
            "id": r.id,
            "actor_auth_subject": auth_subjects.get(r.actor_user_id, r.actor_user_id),
            "action": r.action,
            "target": r.target,
            "details": r.details,
            # "Z" suffix is load-bearing -- see the same note on
            # usage_report's started_at/last_seen_at above. Returning
            # the raw datetime here let FastAPI's default encoder emit
            # a naive (no-timezone) ISO string, which JS parses as
            # local time instead of UTC.
            "created_at": r.created_at.isoformat() + "Z",
        }
        for r in rows
    ]
