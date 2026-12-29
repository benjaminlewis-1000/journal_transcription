from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException
from sqlalchemy.orm import Session

from app.auth import CurrentUser, require_project_role
from app.config import get_settings
from app.db import get_db
from app.models import Batch, Notebook, Page, Project, Scan
from app.services.batch_collect import collect_batch_results
from app.services.batch_submit import SubmitBusy, preview_cli_submission, send_via_cli_in_background, submit_ready_pages
from app.services.notebook_pages import notebook_membership_clause, project_membership_clause
from app.services.batch_uploads import resend_unconfirmed
from app.services.transcribe import TranscriptionDisabledError, UploadUnconfirmed

router = APIRouter(prefix="/projects/{project_id}/batches", tags=["batches"])


def _get_project(db: Session, project_id: str) -> Project:
    """The project, or a 404: an admin's role check lets a missing id
    through so that the route can say it's missing, and these used to
    fail with a 500 instead (audit #38)."""
    project = db.get(Project, project_id)
    if project is None:
        raise HTTPException(status_code=404)
    return project


@router.get("/ready-count")
def ready_count(project_id: str, notebook_id: str | None = None, current: CurrentUser = Depends(require_project_role("viewer")), db: Session = Depends(get_db)):
    """Lets the UI show "N of M pages needed" before a submit is even
    attempted, rather than only finding out it was held after the fact.
    """
    project = _get_project(db, project_id)
    settings = get_settings(project.credential_owner_id)
    base_query = (
        db.query(Page)
        .join(Notebook, Page.notebook_id == Notebook.id)
        .filter(project_membership_clause(db, project_id), Page.status == "ready")
    )
    if notebook_id:
        base_query = base_query.filter(notebook_membership_clause(db, notebook_id))

    # Excludes deferred pages (covers/doodles a human marked as not
    # worth transcribing) -- confirmed live (2026-12-14): without this,
    # a page that will never actually be submitted (see
    # _gather_submittable_pages's own Page.deferred.is_(False) filter)
    # still counted here, so the dashboard said "N reviewed & ready"
    # for pages that could never move past that count. Reported
    # separately as `deferred` (not just silently dropped) so it's
    # obvious those pages aren't stuck, they're just excluded by design.
    query = base_query.filter(Page.deferred.is_(False))
    count = query.count()
    deferred_count = base_query.filter(Page.deferred.is_(True)).count()

    # The actually-submittable subset -- same human_reviewed gate as
    # submit_ready_pages. Reported separately from `ready` (not just
    # filtered into it) so the UI can tell "nothing ready at all" apart
    # from "pages exist but none have been reviewed yet."
    reviewed_query = query.join(Scan, Page.scan_id == Scan.id).filter(Scan.human_reviewed.is_(True))
    reviewed_count = reviewed_query.count()

    return {
        "ready": count,
        "deferred": deferred_count,
        "reviewed_ready": reviewed_count,
        "min_pages": settings.batch_min_pages,
        "transcription_enabled": settings.transcription_enabled,
    }


@router.post("/submit")
def submit_batch(
    project_id: str,
    background_tasks: BackgroundTasks,
    notebook_id: str | None = None,
    model: str | None = None,
    force: bool = False,
    current: CurrentUser = Depends(require_project_role("owner")),
    db: Session = Depends(get_db),
):
    """Submits all `ready` pages (optionally scoped to one notebook), via
    whichever engine the project's admin has configured
    (`journal_default_engine`) -- the Batch API (async, splitting into
    multiple batches if the 256MB payload cap requires it) or claude -p
    (one real call per page, same as an explicit `cli submit --engine cli`
    invocation -- no per-call page limit here the way the worker's own
    automatic tick has, since a human clicking this button is already an
    explicit, one-off action). For claude -p it answers at once with
    `{"sending": N}` and sends after answering
    (`batch_submit.send_via_cli_in_background`, audit #39).

    The actual gate/threshold/submit logic lives in
    app.services.batch_submit, shared with the CLI and the worker's
    auto-submit tick -- see there for the two guards
    (transcription_enabled, batch_min_pages unless force/aged-out).
    """
    project = _get_project(db, project_id)
    settings = get_settings(project.credential_owner_id)
    try:
        if settings.journal_default_engine == "cli":
            # Answers at once with what it's sending; the sending happens
            # after the answer, one page at a time (audit #39: inside the
            # request it outlasted nginx's 60 s).
            preview = preview_cli_submission(db, project, notebook_id=notebook_id, force=force)
            if preview.get("sending"):
                background_tasks.add_task(send_via_cli_in_background, db.get_bind(), project.id, notebook_id, model, force)
            return preview
        return submit_ready_pages(db, project, notebook_id=notebook_id, model=model, force=force)
    except TranscriptionDisabledError as exc:
        raise HTTPException(status_code=403, detail=str(exc))
    except SubmitBusy as exc:  # a double-click, another tab, or the worker's own tick (audit #26)
        raise HTTPException(status_code=409, detail=str(exc))
    except UploadUnconfirmed as exc:  # no answer from Anthropic: the pages are held while it's checked
        raise HTTPException(status_code=502, detail=str(exc))


@router.post("/{batch_id}/collect")
def collect_batch(project_id: str, batch_id: str, current: CurrentUser = Depends(require_project_role("owner")), db: Session = Depends(get_db)):
    """Manual trigger for the same collection the worker now also runs
    automatically once a batch ends (see worker.py's poll_batches) --
    a way to force an immediate check rather than waiting for the next
    tick. Only a still-`submitted` batch can be collected: re-collecting
    one used to re-apply every result over whatever had happened since,
    human review included (audit 2026-12-15 #1).
    """
    batch = db.get(Batch, batch_id)
    # Owner of *this* project isn't owner of the batch's project --
    # without the project check, any project owner could re-collect
    # another project's batch by ID (audit 2026-12-15 #6).
    if batch is None or batch.project_id != project_id:
        raise HTTPException(status_code=404)
    if batch.status != "submitted":
        raise HTTPException(status_code=409, detail=f"This batch is already {batch.status} -- there's nothing left to collect.")
    return collect_batch_results(db, batch)


@router.post("/{batch_id}/resend")
def resend_batch(project_id: str, batch_id: str, current: CurrentUser = Depends(require_project_role("owner")), db: Session = Depends(get_db)):
    """The admin banner's "Send them again", for an upload there's no
    telling whether Anthropic received (app/services/batch_uploads.py):
    its pages go back to `ready`, to be sent with the next submission.
    Only for one in that state -- any other is settled already."""
    batch = db.get(Batch, batch_id)
    if batch is None or batch.project_id != project_id:
        raise HTTPException(status_code=404)
    pages = resend_unconfirmed(db, batch)
    if pages is None:
        raise HTTPException(status_code=409, detail="This upload has already been settled -- there's nothing to send again.")
    return {"pages": pages}
