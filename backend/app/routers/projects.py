import logging
import re
from datetime import datetime

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException
from sqlalchemy import case, func, or_
from sqlalchemy.orm import Session

from app.timeutil import utcnow
from app.auth import CurrentUser, get_current_user, manages_project, project_roles, require_admin, require_credential_owner, require_project_role, visible_project_ids
from app.db import get_db, lock_for_writing
from app.models import IngestRun, Notebook, Page, Project, ProjectMember, User
from app.schemas import ProjectCreate, ProjectOut, ProjectUpdate
from app.services.ingest_run import RECENT_CHECK, last_finished_run, run_ingest_tracked, running_ingest, start_run
from app.services.notebook_pages import project_membership_clause
from app.services.project_delete import delete_project as delete_project_cascade
from app.services.project_delete import remove_unused_originals

log = logging.getLogger("journal.projects")
router = APIRouter(prefix="/projects", tags=["projects"])


@router.get("", response_model=list[ProjectOut])
def list_my_projects(current: CurrentUser = Depends(get_current_user), db: Session = Depends(get_db)):
    """An admin sees projects they *own* (`credential_owner_id`) plus
    anything they've been invited into as a member -- not every project
    in the app. Each admin is its own domain with its own credentials; an
    unrelated admin having blanket visibility into another admin's
    private projects would defeat the point of that separation.
    """
    projects = (
        db.query(Project)
        .filter(Project.id.in_(visible_project_ids(db, current)))
        .order_by(Project.created_at)
        .all()
    )
    roles = project_roles(current, projects)
    out = []
    for project in projects:
        done, total = _page_progress(db, project.id)
        out.append(_out(project, current, roles, pages_done=done, pages_total=total))
    return out


def _out(project: Project, current: CurrentUser, roles: dict[str, str | None], **extra) -> ProjectOut:
    return ProjectOut.model_validate(project).model_copy(
        update={"my_role": roles.get(project.id), "can_manage": manages_project(current, project), **extra}
    )


def _page_progress(db: Session, project_id: str) -> tuple[int, int]:
    """(pages a person has decided -- reviewed, or deferred as not journal
    content -- , all pages) in this project, counted the same way the
    review queue decides what belongs to a project (pages pointer-linked
    in from another project included; see project_membership_clause).
    Scans still waiting to be split aren't pages yet, so they're not in
    the total until they are."""
    done_case = case((or_(Page.status == "reviewed", Page.deferred.is_(True)), 1), else_=0)
    total, done = (
        db.query(func.count(Page.id), func.coalesce(func.sum(done_case), 0))
        .join(Notebook, Page.notebook_id == Notebook.id)
        .filter(project_membership_clause(db, project_id))
        .one()
    )
    return int(done), int(total)


def _check_source(source_type: str, source: str) -> None:
    if source_type == "drive" and not re.fullmatch(r"[A-Za-z0-9_-]+", source):
        # A Drive folder id is letters, digits, "-" and "_" (audit #38).
        raise HTTPException(status_code=400, detail="That doesn't look like a Drive folder id. Pick the folder with the folder picker.")
    if source_type == "local":
        from app.services.ingest import LocalFolderRefused, check_local_folder

        try:
            check_local_folder(source)
        except LocalFolderRefused as exc:
            raise HTTPException(status_code=400, detail=str(exc))


@router.post("", response_model=ProjectOut)
def create_project(body: ProjectCreate, current: CurrentUser = Depends(require_admin), db: Session = Depends(get_db)):
    _check_source(body.source_type, body.source_path_or_folder_id)
    # A fast double-click made two (audit #38). The write lock first, so
    # two requests at the same instant can't both find no such project.
    lock_for_writing(db, User.display_name, current.user.id)
    if db.query(Project).filter_by(name=body.name, credential_owner_id=current.user.id).first() is not None:
        db.rollback()
        raise HTTPException(status_code=409, detail=f"You already have a project called {body.name}.")
    project = Project(**body.model_dump(), credential_owner_id=current.user.id)
    db.add(project)
    db.flush()
    db.add(ProjectMember(project_id=project.id, user_id=current.user.id, role="owner"))
    db.commit()
    return _out(project, current, {project.id: "owner"})


@router.get("/{project_id}", response_model=ProjectOut)
def get_project(project_id: str, current: CurrentUser = Depends(require_project_role("viewer")), db: Session = Depends(get_db)):
    project = db.get(Project, project_id)
    if project is None:
        raise HTTPException(status_code=404)
    return _out(project, current, project_roles(current, [project]))


@router.patch("/{project_id}", response_model=ProjectOut)
def update_project(
    project_id: str,
    body: ProjectUpdate,
    current: CurrentUser = Depends(require_credential_owner),
    db: Session = Depends(get_db),
):
    """Fixing a project's source/name/languages after the fact -- e.g. a
    Drive folder ID that was pasted wrong -- without needing to delete
    and recreate it (which would also lose its notebooks/pages/history).
    Only the owning admin can edit it, same as archiving or managing
    membership.
    """
    project = db.get(Project, project_id)
    if project is None:
        raise HTTPException(status_code=404)
    changes = body.model_dump(exclude_unset=True)
    if {"source_type", "source_path_or_folder_id"} & changes.keys():
        _check_source(changes.get("source_type", project.source_type), changes.get("source_path_or_folder_id", project.source_path_or_folder_id))
    for field, value in changes.items():
        setattr(project, field, value)
    db.commit()
    return _out(project, current, project_roles(current, [project]))


@router.delete("/{project_id}")
def delete_project(
    project_id: str,
    confirm_name: str,
    current: CurrentUser = Depends(require_credential_owner),
    db: Session = Depends(get_db),
):
    """Permanently deletes the project and everything under it
    (notebooks, scans, pages, runs, entries, people, usage history --
    see `project_delete.delete_project`). Irreversible, unlike
    `/archive` -- `confirm_name` must match the project's current name
    exactly, enforced here rather than trusting the frontend's type-the-
    name confirmation alone, since this is destructive enough to be
    worth a server-side check too.
    """
    project = db.get(Project, project_id)
    if project is None:
        raise HTTPException(status_code=404)
    if confirm_name != project.name:
        raise HTTPException(status_code=400, detail="confirm_name must exactly match the project's current name")
    delete_project_cascade(db, project)
    db.commit()
    # Only now that the deletion is saved (see remove_unused_originals).
    try:
        remove_unused_originals(db, project_id)
    except OSError:
        log.exception("project %s deleted, but removing its originals failed -- `cli prune-originals` retries", project_id)
    return {"ok": True}


@router.post("/{project_id}/ingest")
def trigger_ingest(
    project_id: str,
    background_tasks: BackgroundTasks,
    if_not_recent: bool = False,
    current: CurrentUser = Depends(require_project_role("owner")),
    db: Session = Depends(get_db),
):
    """Starts ingest in the background and returns immediately with the
    new `IngestRun`'s id -- poll `GET /{project_id}/ingest-status` for
    its live phase/counts rather than waiting on this request, which
    could otherwise block for as long as the whole folder takes to walk
    and download.

    `if_not_recent`: the projects page asking on opening (audit #45) --
    skipped, with the last check's id, if one succeeded within
    RECENT_CHECK. The Ingest button always checks.
    """
    project = db.get(Project, project_id)
    if project is None:
        raise HTTPException(status_code=404)
    if if_not_recent:
        last = last_finished_run(db, project_id, status="done")
        if last is not None and utcnow() - last.finished_at < RECENT_CHECK:
            return {"ingest_run_id": last.id, "skipped": True}
    run, already_running = start_run(db, project_id)
    if already_running:
        return {"ingest_run_id": run.id, "already_running": True}
    background_tasks.add_task(run_ingest_tracked, project_id, run.id)
    return {"ingest_run_id": run.id}


@router.get("/{project_id}/ingest-status")
def ingest_status(project_id: str, current: CurrentUser = Depends(require_project_role("viewer")), db: Session = Depends(get_db)):
    """The most recent ingest attempt for this project, for the frontend
    to poll while one is running. `None` if ingest has never been
    triggered (manually or by the worker's auto-discovery) for this
    project yet.
    """
    running_ingest(db, project_id)  # a stalled one shows as failed, not running forever
    run = db.query(IngestRun).filter_by(project_id=project_id).order_by(IngestRun.started_at.desc()).first()
    if run is None:
        return None
    return {
        "id": run.id,
        "status": run.status,
        "phase": run.phase,
        "total_files": run.total_files,
        "processed_files": run.processed_files,
        "added_count": run.added_count,
        "changed_files": run.changed_files,
        "error": run.error,
        # UTC, marked so ("Z"): the projects page shows when the last
        # check was, in the viewer's own timezone.
        "started_at": run.started_at.isoformat() + "Z",
        "finished_at": run.finished_at.isoformat() + "Z" if run.finished_at else None,
    }


@router.post("/{project_id}/archive")
def archive_project(project_id: str, current: CurrentUser = Depends(require_credential_owner), db: Session = Depends(get_db)):
    project = db.get(Project, project_id)
    if project is None:
        raise HTTPException(status_code=404)
    project.archived = True
    db.commit()
    return {"ok": True}
