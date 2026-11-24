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

from datetime import datetime

from app.db import SessionLocal
from app.models import IngestRun, Project
from app.services.ingest import IngestProgress, ingest_project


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
                db.commit()

            for notebook_id in notebook_ids:
                score_pending_scans(db, notebook_id, on_progress=on_score_progress)

            run.status = "done"
            run.phase = "done"
            run.added_count = len(outcome.new_scans)
            run.changed_files = outcome.changed_files
            run.finished_at = datetime.utcnow()
            db.commit()
        except Exception as exc:
            run.status = "failed"
            run.error = str(exc)
            run.finished_at = datetime.utcnow()
            db.commit()
    finally:
        db.close()
