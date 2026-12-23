from app.models import Project
from app.worker import worker
from tests.conftest import add_user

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


def test_a_failed_ingest_records_the_error_on_the_project(db_session, tmp_path, monkeypatch):
    def _raise(db, project, on_progress=None):
        raise RuntimeError("HttpError 500: Unknown Error")

    monkeypatch.setattr("app.services.ingest.ingest_project", _raise)
    project = _make_project(db_session, tmp_path)

    worker.run_auto_discovery(db_session)

    db_session.refresh(project)
    assert project.last_ingest_error == "HttpError 500: Unknown Error"
    assert project.last_ingest_error_at is not None


def test_a_later_successful_tick_clears_a_previously_recorded_error(db_session, tmp_path, monkeypatch):
    from app.services.ingest import IngestOutcome

    monkeypatch.setattr("app.services.ingest.ingest_project", lambda db, project, on_progress=None: IngestOutcome(new_scans=[], changed_files=[]))
    project = _make_project(db_session, tmp_path, last_ingest_error="stale from before", last_ingest_error_at=__import__("datetime").datetime.utcnow())

    worker.run_auto_discovery(db_session)

    db_session.refresh(project)
    assert project.last_ingest_error is None
    assert project.last_ingest_error_at is None


def test_a_clean_tick_with_no_prior_error_does_not_write_anything_needlessly(db_session, tmp_path, monkeypatch):
    from app.services.ingest import IngestOutcome

    monkeypatch.setattr("app.services.ingest.ingest_project", lambda db, project, on_progress=None: IngestOutcome(new_scans=[], changed_files=[]))
    project = _make_project(db_session, tmp_path)

    worker.run_auto_discovery(db_session)

    db_session.refresh(project)
    assert project.last_ingest_error is None
