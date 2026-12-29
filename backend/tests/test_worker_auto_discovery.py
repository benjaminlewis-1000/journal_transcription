from datetime import timedelta

import pytest
from sqlalchemy.orm import sessionmaker

from app.models import IngestRun, Project
from app.services.ingest import IngestOutcome
from app.timeutil import utcnow
from app.worker import worker
from tests.conftest import add_user, local_scans_folder

OWNER = "admin-a"


def _make_project(db, tmp_path, **overrides):
    project = Project(
        name="p",
        source_type="drive",
        source_path_or_folder_id="folder-id",
        credential_owner_id=add_user(db, OWNER).id,
        **overrides,
    )
    db.add(project)
    db.commit()
    return project


class _Calls(list):
    fail: str | None = None


@pytest.fixture
def ingest_calls(db_session, monkeypatch):
    """A fake ingest for both ways the worker looks for new scans: a Drive
    check goes through ingest_run.run_ingest_tracked (its own session, the
    same database), a local folder calls ingest_project directly. Returns
    the list of project ids it was called for; set `.fail` to make it raise."""
    calls = _Calls()

    def fake(db, project, on_progress=None):
        calls.append(project.id)
        if calls.fail:
            raise RuntimeError(calls.fail)
        return IngestOutcome(new_scans=[], changed_files=[])

    monkeypatch.setattr("app.services.ingest_run.SessionLocal", sessionmaker(bind=db_session.bind))
    monkeypatch.setattr("app.services.ingest_run.ingest_project", fake)
    monkeypatch.setattr("app.services.ingest.ingest_project", fake)
    return calls


def _finished_run(db, project, status, ago):
    finished = utcnow() - ago
    run = IngestRun(project_id=project.id, status=status, phase="done", started_at=finished - timedelta(seconds=6), finished_at=finished)
    db.add(run)
    db.commit()
    return run


def test_a_failed_ingest_records_the_error_on_the_project(db_session, tmp_path, ingest_calls):
    ingest_calls.fail = "HttpError 500: Unknown Error"
    project = _make_project(db_session, tmp_path)

    worker.run_auto_discovery(db_session)

    db_session.refresh(project)
    assert project.last_ingest_error == "HttpError 500: Unknown Error"
    assert project.last_ingest_error_at is not None


def test_a_later_successful_tick_clears_a_previously_recorded_error(db_session, tmp_path, ingest_calls):
    project = _make_project(db_session, tmp_path, last_ingest_error="stale from before", last_ingest_error_at=utcnow())

    worker.run_auto_discovery(db_session)

    db_session.refresh(project)
    assert project.last_ingest_error is None
    assert project.last_ingest_error_at is None


def test_a_clean_tick_with_no_prior_error_does_not_write_anything_needlessly(db_session, tmp_path, ingest_calls):
    project = _make_project(db_session, tmp_path)

    worker.run_auto_discovery(db_session)

    db_session.refresh(project)
    assert project.last_ingest_error is None


# --- How often a Drive folder is checked (audit #45) ---


def test_a_drive_project_never_checked_is_checked_and_the_check_recorded(db_session, tmp_path, ingest_calls):
    project = _make_project(db_session, tmp_path)

    worker.run_auto_discovery(db_session)

    assert ingest_calls == [project.id]
    runs = db_session.query(IngestRun).filter_by(project_id=project.id).all()
    assert [(r.status, r.finished_at is not None) for r in runs] == [("done", True)]


def test_a_drive_project_is_checked_once_a_day_not_on_every_pass(db_session, tmp_path, ingest_calls):
    project = _make_project(db_session, tmp_path)
    last = _finished_run(db_session, project, "done", timedelta(hours=23, minutes=59))

    worker.run_auto_discovery(db_session)
    assert ingest_calls == []

    last.finished_at = utcnow() - timedelta(hours=24, minutes=1)
    db_session.commit()
    worker.run_auto_discovery(db_session)
    assert ingest_calls == [project.id]


def test_a_check_from_the_projects_page_or_the_button_resets_the_daily_clock(db_session, tmp_path, ingest_calls):
    project = _make_project(db_session, tmp_path)
    _finished_run(db_session, project, "done", timedelta(days=3))
    _finished_run(db_session, project, "done", timedelta(minutes=30))  # the latest, of any kind

    worker.run_auto_discovery(db_session)

    assert ingest_calls == []


def test_a_failed_check_is_tried_again_after_an_hour_not_a_day(db_session, tmp_path, ingest_calls):
    project = _make_project(db_session, tmp_path)
    failed = _finished_run(db_session, project, "failed", timedelta(minutes=59))

    worker.run_auto_discovery(db_session)
    assert ingest_calls == []

    failed.finished_at = utcnow() - timedelta(minutes=61)
    db_session.commit()
    worker.run_auto_discovery(db_session)
    assert ingest_calls == [project.id]


def test_no_second_check_while_one_is_running(db_session, tmp_path, ingest_calls):
    project = _make_project(db_session, tmp_path)
    db_session.add(IngestRun(project_id=project.id, status="running", last_progress_at=utcnow()))
    db_session.commit()

    worker.run_auto_discovery(db_session)

    assert ingest_calls == []
    assert db_session.query(IngestRun).filter_by(project_id=project.id).count() == 1


def test_a_local_folder_is_still_checked_on_every_pass_without_a_record_each_time(db_session, tmp_path, ingest_calls):
    project = Project(name="local", source_type="local", source_path_or_folder_id=str(local_scans_folder(tmp_path)))
    db_session.add(project)
    db_session.commit()
    _finished_run(db_session, project, "done", timedelta(minutes=5))

    worker.run_auto_discovery(db_session)
    worker.run_auto_discovery(db_session)

    assert ingest_calls == [project.id, project.id]
    assert db_session.query(IngestRun).filter_by(project_id=project.id).count() == 1
