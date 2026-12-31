import hashlib
import threading
import time
from dataclasses import dataclass
from http.cookiejar import CookieJar, DefaultCookiePolicy
from typing import Mapping

import httpx
from fastapi import Depends, HTTPException, Request
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import get_db
from app.models import User

# How long a successful Authelia check is trusted before asking again
# (audit 2026-12-15 #14: asking on every request cost ~270 ms each, out
# through the tunnel). Logging out anywhere still takes effect at once --
# Authelia deletes its cookie from the browser, so the next request has
# nothing to match -- this only delays noticing a session ended on
# Authelia's side while the browser still holds the cookie (expiry, an
# admin revoking it), and a change to the user's groups. Must stay well
# under Authelia's session *inactivity* timeout: Authelia only sees the
# user as active when we ask, so a longer gap could time them out mid-use.
AUTH_RECHECK_SECONDS = 300

# sha256(session cookie) -> (monotonic expiry, identity headers). Only
# successful checks are stored, so a made-up cookie never gets in.
_verified: dict[str, tuple[float, dict[str, str]]] = {}
_verified_lock = threading.Lock()
_client: httpx.Client | None = None
_client_lock = threading.Lock()


def _make_authelia_client(transport: httpx.BaseTransport | None = None) -> httpx.Client:
    """One kept-alive connection to Authelia, shared by every request.
    Its cookie jar refuses to store anything: each check sends exactly
    the requesting browser's cookie, and a Set-Cookie on one user's check
    must never ride along on the next user's."""
    jar = CookieJar(policy=DefaultCookiePolicy(allowed_domains=[]))
    return httpx.Client(timeout=5, follow_redirects=False, cookies=jar, transport=transport)


def _authelia_client() -> httpx.Client:
    # Created lazily, inside each api worker process, never before a fork.
    global _client
    with _client_lock:
        if _client is None:
            _client = _make_authelia_client()
        return _client


@dataclass
class CurrentUser:
    user: User
    groups: list[str]

    @property
    def is_admin(self) -> bool:
        return self.user.is_admin


def _verify_with_authelia(request: Request) -> Mapping[str, str] | None:
    """Calls Authelia's own `/api/verify` directly with the browser's
    session cookie and returns its response headers (Remote-User /
    Remote-Groups / Remote-Email) on success, or None if there's no
    session, it's invalid, or Authelia can't be reached. Fails closed in
    every case -- never treat "couldn't check" as "allowed".

    This app sits directly behind the Cloudflare tunnel with no shared
    nginx-proxy forward-auth hop in front of it (see `docs/SETUP.md`) --
    same pattern as `finance_projections`/`facewires_frontend`. Authelia's
    session cookie is scoped to the apex domain, so it's already present
    in the browser once the user has logged into anything on it.

    Monkeypatched in tests (see `tests/conftest.py`'s `client` fixture) to
    read `Remote-User`/`Remote-Groups` straight off the test request
    instead of calling a real Authelia -- standing in for what Authelia
    would have echoed back for a verified session.
    """
    settings = get_settings()
    cookie = request.cookies.get(settings.authelia_session_cookie)
    if not cookie:
        return None
    # The site being opened, as nginx's own check for the app's page names
    # it (X-Original-URL), so Authelia applies the journal's own access
    # rule (two-factor, allowed users) rather than whichever rule matches
    # Authelia's own address (audit #34). nginx passes the browser's host
    # through to the API. No host, no way to say: refused.
    host = request.headers.get("host")
    if not host:
        return None

    # A check this cookie already passed for this site within
    # AUTH_RECHECK_SECONDS.
    key = hashlib.sha256(f"{host}\n{cookie}".encode()).hexdigest()
    now = time.monotonic()
    with _verified_lock:
        hit = _verified.get(key)
    if hit is not None and hit[0] > now:
        return hit[1]

    try:
        resp = _authelia_client().get(
            settings.authelia_verify_url,
            headers={"Cookie": f"{settings.authelia_session_cookie}={cookie}", "X-Original-URL": f"https://{host}/api/"},
        )
    except httpx.HTTPError:
        return None
    if resp.status_code != 200:
        with _verified_lock:
            _verified.pop(key, None)
        return None

    identity_names = (settings.authelia_user_header, settings.authelia_groups_header, settings.authelia_email_header)
    identity = {name: resp.headers[name] for name in identity_names if name in resp.headers}
    with _verified_lock:
        for stale in [k for k, (expires, _) in _verified.items() if expires <= now]:
            del _verified[stale]
        _verified[key] = (now + AUTH_RECHECK_SECONDS, identity)
    return identity


def get_current_user(request: Request, db: Session = Depends(get_db)) -> CurrentUser:
    """Identity comes from Authelia, not a login form of this app's own.

    `_verify_with_authelia` is the actual Authelia call; this just maps
    the identity it returns to a `users` row (creating it on first sight)
    and refreshes the cached `is_admin` flag from the groups header on
    every request.
    """
    settings = get_settings()
    headers = _verify_with_authelia(request)
    if headers is None:
        raise HTTPException(status_code=401, detail="Not authenticated with Authelia")

    subject = headers.get(settings.authelia_user_header)
    if not subject:
        raise HTTPException(status_code=401, detail="Authelia did not return an identity header")

    groups_raw = headers.get(settings.authelia_groups_header, "")
    groups = [g.strip() for g in groups_raw.split(",") if g.strip()]
    email = headers.get(settings.authelia_email_header)
    is_admin = settings.journal_admin_group in groups

    user = db.query(User).filter_by(auth_subject=subject).one_or_none()
    if user is None:
        user = User(auth_subject=subject, display_name=subject, email=email, is_admin=is_admin)
        db.add(user)
        db.commit()
    elif user.is_admin != is_admin or (email and user.email != email):
        user.is_admin = is_admin
        if email:
            user.email = email
        db.commit()

    return CurrentUser(user=user, groups=groups)


def require_admin(current: CurrentUser = Depends(get_current_user)) -> CurrentUser:
    if not current.is_admin:
        raise HTTPException(status_code=403, detail="Admin access required")
    return current


_ROLE_RANK = {"viewer": 0, "editor": 1, "owner": 2}


def require_project_role(min_role: str = "viewer"):
    """Dependency factory: 403s unless the user is an admin or a project
    member with at least `min_role`. Every route touching project-scoped data
    (scans, pages, images, exports) should sit behind this, not just behind
    `get_current_user` — Authelia controls who reaches the app, this controls
    which projects they can see once they're in.

    Usage: `current: CurrentUser = Depends(require_project_role("editor"))`
    on a route with a `project_id` path parameter — FastAPI resolves
    `project_id` below from that same path parameter.
    """

    def _check(
        project_id: str,
        current: CurrentUser = Depends(get_current_user),
        db: Session = Depends(get_db),
    ) -> CurrentUser:
        check_project_role(db, current, project_id, min_role)
        return current

    return _check


def check_project_role(db: Session, current: CurrentUser, project_id: str, min_role: str = "viewer") -> None:
    """`require_project_role`'s check, for a route that gets the project id
    some other way (the activity heartbeat has it in its body). 403s unless
    the user may see the project with at least `min_role`."""
    from app.models import Project, ProjectMember

    if current.is_admin:
        project = db.get(Project, project_id)
        # Only the admin who owns this project gets the automatic
        # bypass -- a *different* admin (e.g. a sibling running their
        # own side of the family journals) is just a regular member
        # here, same as anyone else, so their own per-project role
        # still applies below. An un-owned (pre-migration) project
        # keeps the old blanket-admin-access behavior, and a
        # nonexistent id is let through too so the route's own lookup
        # produces a 404 instead of this masking it as a 403.
        if project is None or project.credential_owner_id in (None, current.user.id):
            return

    membership = (
        db.query(ProjectMember)
        .filter_by(project_id=project_id, user_id=current.user.id)
        .one_or_none()
    )
    if membership is None or _ROLE_RANK[membership.role] < _ROLE_RANK[min_role]:
        raise HTTPException(status_code=403, detail="Not a member of this project")


def project_roles(current: CurrentUser, projects) -> dict[str, str | None]:
    """The role `current` has in each of `projects`, judged as
    `check_project_role` judges it: the owning admin (any admin, for an
    un-owned project) is its owner, anyone else has their membership's
    role, or None. For screens to leave out what that role can't do
    (`ProjectOut.my_role`, audit #33); the routes still check for
    themselves."""
    by_membership = {m.project_id: m.role for m in current.user.memberships}
    return {
        project.id: "owner"
        if current.is_admin and project.credential_owner_id in (None, current.user.id)
        else by_membership.get(project.id)
        for project in projects
    }


def manages_project(current: CurrentUser, project) -> bool:
    """Whether `current` may manage `project` -- edit, archive or delete it,
    and add or remove its members: its own admin (any admin, for an
    un-owned legacy project). `require_credential_owner`'s rule, also
    told to screens (`ProjectOut.can_manage`) so they offer only what
    this person can do."""
    return current.is_admin and project.credential_owner_id in (None, current.user.id)


def require_credential_owner(project_id: str, current: CurrentUser = Depends(require_admin), db: Session = Depends(get_db)) -> CurrentUser:
    """For admin actions that are specifically about *managing* a project
    (archiving it, adding/removing its members) rather than just working
    inside it -- `require_project_role`'s blanket bypass for the owning
    admin isn't enough here, since any admin could otherwise reconfigure
    membership on a project they don't own. An un-owned (pre-migration)
    project is left manageable by any admin, same as `require_project_role`.
    """
    from app.models import Project

    project = db.get(Project, project_id)
    if project is None:
        raise HTTPException(status_code=404)
    if not manages_project(current, project):
        raise HTTPException(status_code=403, detail="Only the admin who owns this project can manage it")
    return current


def visible_project_ids(db: Session, current: CurrentUser) -> list[str]:
    """Projects `current` owns (`credential_owner_id`) plus anything
    they've been invited into as a member -- the same rule
    `routers/projects.py`'s `list_my_projects` uses, factored out so
    `usage_report` can scope to the same domain (a different admin's
    usage data is exactly as private as their projects/credentials).
    """
    from app.models import Project

    member_ids = [m.project_id for m in current.user.memberships]
    query = db.query(Project.id).filter(Project.archived.is_(False))
    if current.is_admin:
        query = query.filter(Project.id.in_(member_ids) | (Project.credential_owner_id == current.user.id))
    else:
        query = query.filter(Project.id.in_(member_ids))
    return [row[0] for row in query.all()]
