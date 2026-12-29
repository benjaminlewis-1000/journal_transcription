"""Runs `ingest_project` in the background (FastAPI's `BackgroundTasks`,
which runs sync functions in a threadpool) and writes its progress into
an `IngestRun` row as it goes, so `GET /projects/{id}/ingest-status` has
something live to report -- "walking through folders", "found N files",
"adding to database", then done/failed. The row is created by the route
*before* backgrounding the work, so polling can start immediately.

Opens its own DB session rather than reusing the triggering request's --
that session is closed once the response is sent, well before this
actually runs.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta

from sqlalchemy.orm import Session

from app.timeutil import utcnow
from app.db import SessionLocal, lock_for_writing
from app.models import IngestRun, Project
from app.services.ingest import IngestProgress, ingest_project

log = logging.getLogger("journal.ingest_run")

# A running ingest moves last_progress_at at every step (a Drive download
# takes about 0.6 s; listing even a big folder well under this). One still
# marked "running" that hasn't moved for this long has stopped -- the api
# restarted under it -- and is marked failed instead of showing as running
# forever (audit #26). The worker's own auto-discovery picks the files up
# either way.
STALLED_AFTER = timedelta(minutes=10)

# Opening the app asks for a check of each Drive project (the projects
# page, once per browser tab -- audit #45), unless one succeeded this
# recently: two tabs, or a reload, needn't list Drive again.
RECENT_CHECK = timedelta(minutes=10)


def running_ingest(db: Session, project_id: str) -> IngestRun | None:
    """The project's ingest that's really still running, if any. One that
    has stalled (see STALLED_AFTER) is marked failed, with the reason,
    and isn't returned."""
    run = (
        db.query(IngestRun)
        .filter_by(project_id=project_id, status="running")
        .order_by(IngestRun.started_at.desc())
        .first()
    )
    if run is None:
        return None
    last = run.last_progress_at or run.started_at
    if utcnow() - last < STALLED_AFTER:
        return run
    run.status = "failed"
    run.error = f"Stopped partway: no progress since {last:%Y-%m-%d %H:%M} UTC (the server probably restarted). Start it again."
    run.finished_at = utcnow()
    db.commit()
    log.warning("ingest run %s for project %s stalled: %s", run.id, project_id, run.error)
    return None


def last_finished_run(db: Session, project_id: str, status: str | None = None) -> IngestRun | None:
    """The project's most recently finished check (`done` or `failed`, or
    only `status`), whoever started it: the worker's daily one, the
    projects page on opening, or the Ingest button."""
    query = db.query(IngestRun).filter(IngestRun.project_id == project_id, IngestRun.finished_at.isnot(None))
    query = query.filter(IngestRun.status == status) if status else query.filter(IngestRun.status.in_(("done", "failed")))
    return query.order_by(IngestRun.finished_at.desc()).first()


def start_run(db: Session, project_id: str) -> tuple[IngestRun, bool]:
    """A new `running` IngestRun for the project, committed, or the one
    already running: (run, already_running). One at a time (audit #26: a
    double-click started two, downloading everything twice), so the write
    lock comes first and two callers at the same instant can't both find
    none running. The caller then runs it with run_ingest_tracked."""
    lock_for_writing(db, Project.name, project_id)
    running = running_ingest(db, project_id)
    if running is not None:
        db.commit()
        return running, True
    run = IngestRun(project_id=project_id, last_progress_at=utcnow())
    db.add(run)
    db.commit()
    return run, False


def _record_outcome_on_project(db: Session, project: Project, error: str | None) -> None:
    """For the admin banner (setup_check._check_ingest_failures): a failed
    check is shown there until one succeeds. Any check counts, the Ingest
    button's too: with Drive checked once a day, waiting for the worker's
    next one to clear it could take a day."""
    if error is None:
        if project.last_ingest_error is not None:
            log.info("checking for new scans works again for project %s", project.name)
            project.last_ingest_error = None
            project.last_ingest_error_at = None
    else:
        project.last_ingest_error = error[:1000]
        project.last_ingest_error_at = utcnow()


def run_ingest_tracked(project_id: str, run_id: str) -> None:
    db = SessionLocal()
    try:
        project = db.get(Project, project_id)
        run = db.get(IngestRun, run_id)
        if project is None or run is None:
            return

        def on_progress(progress: IngestProgress) -> None:
            run.phase = progress.phase
            run.total_files = progress.total_files
            run.processed_files = progress.processed_files
            run.last_progress_at = utcnow()
            db.commit()

        try:
            outcome = ingest_project(db, project, on_progress=on_progress)

            # Split-scoring runs right here, automatically, rather than
            # waiting on the worker's next auto-discovery tick -- a
            # manually triggered ingest from the UI should leave every
            # new scan already scored (and non-spread scans already
            # turned into pages), not sitting in limbo until some later
            # background pass happens to pick it up.
            from app.routers.scans import score_pending_scans

            notebook_ids = sorted({s.notebook_id for s in outcome.new_scans})
            total_to_score = len(outcome.new_scans)
            scored_so_far = 0
            run.phase = "scoring"
            run.total_files = total_to_score
            run.processed_files = 0
            db.commit()

            def on_score_progress(i: int, total: int) -> None:
                nonlocal scored_so_far
                scored_so_far += 1
                run.processed_files = scored_so_far
                run.last_progress_at = utcnow()
                db.commit()

            for notebook_id in notebook_ids:
                score_pending_scans(db, notebook_id, on_progress=on_score_progress)

            run.status = "done"
            run.phase = "done"
            run.added_count = len(outcome.new_scans)
            run.changed_files = outcome.changed_files
            run.finished_at = utcnow()
            _record_outcome_on_project(db, project, None)
            db.commit()
            if outcome.new_scans:
                log.info("ingested %d new scans for project %s", len(outcome.new_scans), project.name)
            if outcome.changed_files:
                log.warning("%d file(s) changed since last ingest for project %s: %s", len(outcome.changed_files), project.name, outcome.changed_files)
        except Exception as exc:
            # First: a database error leaves the session unusable until
            # it's rolled back, and the run's own row is what records it.
            db.rollback()
            log.exception("checking for new scans failed for project %s", project_id)
            run.status = "failed"
            run.error = str(exc) or repr(exc)
            run.finished_at = utcnow()
            _record_outcome_on_project(db, project, run.error)
            db.commit()
    finally:
        db.close()
