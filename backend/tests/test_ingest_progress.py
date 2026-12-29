import os
import time
from datetime import datetime, timedelta, timezone

from PIL import Image
from sqlalchemy.orm import sessionmaker

from app.models import IngestRun, Notebook, Project
from app.services.ingest import IngestProgress, ingest_local_folder
from app.services.ingest_run import run_ingest_tracked
from app.timeutil import utcnow
from tests.conftest import auth_headers, local_scans_folder


def _independent_session_factory(db_session):
    """`run_ingest_tracked` closes its session when it's done -- sharing
    `db_session` itself as that session leaves it unusable afterward
    (`close()` detaches everything, and reuse hits SQLAlchemy lifecycle
    errors). A separate `Session` bound to the exact same engine behaves
    like the real deployment does (a background task and the request
    that triggered it are different processes hitting the same database
    file) while letting the test keep using `db_session` normally
    afterward.
    """
    return sessionmaker(bind=db_session.bind)


def _write_stable_file(path, color=200):
    """Ingest skips a file that's been modified in the last 30s (half-
    written scan protection, see ingest.py's STABLE_SECONDS) -- backdate
    the mtime so a freshly-created test file doesn't get skipped as
    "still being written". A real (if tiny) JPEG, not placeholder bytes
    -- ingest_run now runs split-scoring automatically right after
    ingest, which opens every new scan with PIL.
    """
    Image.new("L", (100, 140), color=color).save(path)
    old = time.time() - 60
    os.utime(path, (old, old))


def _make_local_project(db, tmp_path, name="p"):
    # Distinct pixel content -- ingest dedupes by file hash, so two
    # files that hash identically would correctly collapse into one
    # scan, which would look like an ingest bug here rather than the
    # dedup working.
    scans = local_scans_folder(tmp_path)
    _write_stable_file(scans / "page_0001.jpg", color=100)
    _write_stable_file(scans / "page_0002.jpg", color=200)
    project = Project(name=name, source_type="local", source_path_or_folder_id=str(scans))
    db.add(project)
    db.commit()
    return project


def test_ingest_local_folder_reports_listing_then_adding_phases(db_session, tmp_path):
    project = _make_local_project(db_session, tmp_path)
    progress_calls: list[IngestProgress] = []

    ingest_local_folder(db_session, project, on_progress=progress_calls.append)

    assert progress_calls[0].phase == "listing"
    adding_calls = [p for p in progress_calls if p.phase == "adding"]
    assert adding_calls[0].total_files == 2
    assert adding_calls[0].processed_files == 0
    assert adding_calls[-1].processed_files == 2


def test_run_ingest_tracked_marks_the_run_done_with_the_right_added_count(db_session, tmp_path, monkeypatch):
    from app.config import Settings

    monkeypatch.setattr("app.config._base_settings", lambda: Settings(journal_data_dir=str(tmp_path)))
    monkeypatch.setattr("app.services.ingest_run.SessionLocal", _independent_session_factory(db_session))
    project = _make_local_project(db_session, tmp_path)
    run = IngestRun(project_id=project.id)
    db_session.add(run)
    db_session.commit()

    run_ingest_tracked(project.id, run.id)

    # db_session's identity map still holds its own (now stale) copy of
    # `run` from before the background task's separate session updated
    # the row -- expire it so the next attribute access re-reads from
    # the database instead of returning cached pre-ingest values.
    db_session.expire(run)
    assert run.status == "done"
    assert run.phase == "done"
    assert run.added_count == 2
    assert run.total_files == 2
    assert run.processed_files == 2
    assert run.finished_at is not None


def test_run_ingest_tracked_marks_the_run_failed_on_an_exception(db_session, tmp_path, monkeypatch):
    monkeypatch.setattr("app.services.ingest_run.SessionLocal", _independent_session_factory(db_session))
    # Deterministic failure, rather than relying on a particular pathlib
    # edge case (e.g. rglob on a missing directory doesn't reliably
    # raise) -- this is purely testing run_ingest_tracked's own
    # exception handling, not ingest_project's actual failure modes.
    monkeypatch.setattr(
        "app.services.ingest_run.ingest_project",
        lambda db, project, on_progress=None: (_ for _ in ()).throw(RuntimeError("Drive API unavailable")),
    )
    project = _make_local_project(db_session, tmp_path)
    run = IngestRun(project_id=project.id)
    db_session.add(run)
    db_session.commit()

    run_ingest_tracked(project.id, run.id)

    db_session.expire(run)
    assert run.status == "failed"
    assert run.error
    assert run.finished_at is not None


def test_run_ingest_tracked_is_a_noop_for_an_unknown_project_or_run(db_session, monkeypatch):
    monkeypatch.setattr("app.services.ingest_run.SessionLocal", _independent_session_factory(db_session))
    run_ingest_tracked("not-a-real-project", "not-a-real-run")  # should not raise


def test_trigger_ingest_runs_in_the_background_and_reports_status(client, db_session, tmp_path, monkeypatch):
    from app.config import Settings

    source_dir = tmp_path / "source"
    source_dir.mkdir()
    monkeypatch.setattr("app.config._base_settings", lambda: Settings(journal_data_dir=str(tmp_path / "data")))
    monkeypatch.setattr("app.services.ingest_run.SessionLocal", _independent_session_factory(db_session))
    headers = auth_headers("root", "journal-admins")
    created = client.post(
        "/projects",
        json={"name": "Mine", "source_type": "local", "source_path_or_folder_id": str(source_dir), "languages": []},
        headers=headers,
    ).json()
    _write_stable_file(source_dir / "page_0001.jpg")

    resp = client.post(f"/projects/{created['id']}/ingest", headers=headers)
    assert resp.status_code == 200
    assert "ingest_run_id" in resp.json()

    # TestClient runs background tasks to completion before returning, so
    # the status is already final by the time we poll it here.
    status = client.get(f"/projects/{created['id']}/ingest-status", headers=headers).json()
    assert status["status"] == "done"
    assert status["added_count"] == 1
    assert status["phase"] == "done"


def test_ingest_status_is_null_before_any_ingest_has_run(client, db_session):
    headers = auth_headers("root", "journal-admins")
    created = client.post(
        "/projects",
        json={"name": "Mine", "source_type": "local", "source_path_or_folder_id": "/x", "languages": []},
        headers=headers,
    ).json()

    resp = client.get(f"/projects/{created['id']}/ingest-status", headers=headers)
    assert resp.status_code == 200
    assert resp.json() is None


def test_ingest_run_is_deleted_along_with_its_project(client, db_session, tmp_path, monkeypatch):
    monkeypatch.setattr("app.services.ingest_run.SessionLocal", _independent_session_factory(db_session))
    headers = auth_headers("root", "journal-admins")
    created = client.post(
        "/projects",
        json={"name": "Mine", "source_type": "local", "source_path_or_folder_id": str(tmp_path), "languages": []},
        headers=headers,
    ).json()
    client.post(f"/projects/{created['id']}/ingest", headers=headers)
    assert db_session.query(IngestRun).filter_by(project_id=created["id"]).count() == 1

    client.delete(f"/projects/{created['id']}?confirm_name=Mine", headers=headers)

    assert db_session.query(IngestRun).filter_by(project_id=created["id"]).count() == 0


def test_run_ingest_tracked_scores_splits_automatically_not_waiting_for_a_later_step(db_session, tmp_path, monkeypatch):
    """The actual point of this feature: a scan shouldn't sit unscored
    after a manually triggered ingest waiting on the worker's next
    auto-discovery tick. Both fixture pages are single portrait pages
    (not spreads), so each should come out the other side as its own
    ready Page, with no split review needed.
    """
    from app.config import Settings
    from app.models import Page, Scan

    monkeypatch.setattr("app.config._base_settings", lambda: Settings(journal_data_dir=str(tmp_path)))
    monkeypatch.setattr("app.services.ingest_run.SessionLocal", _independent_session_factory(db_session))
    project = _make_local_project(db_session, tmp_path)
    run = IngestRun(project_id=project.id)
    db_session.add(run)
    db_session.commit()

    run_ingest_tracked(project.id, run.id)

    scans = db_session.query(Scan).join(Notebook).filter(Notebook.project_id == project.id).all()
    assert len(scans) == 2
    assert all(s.split_score is not None for s in scans)
    assert all(s.split_status == "auto" for s in scans)
    assert db_session.query(Page).filter(Page.scan_id.in_([s.id for s in scans])).count() == 2

    db_session.expire(run)
    assert run.phase == "done"


# --- Opening the projects page asks for a check (audit #45) ---


def _project_with_last_check(client, db_session, tmp_path, monkeypatch, status, ago):
    """A project whose last finished check was `status`, `ago` ago (none if
    status is None), with ingest itself faked. Returns (project id, admin
    headers, the project ids the fake ingest was called for)."""
    from app.config import Settings
    from app.services.ingest import IngestOutcome

    monkeypatch.setattr("app.config._base_settings", lambda: Settings(journal_data_dir=str(tmp_path / "data")))
    monkeypatch.setattr("app.services.ingest_run.SessionLocal", _independent_session_factory(db_session))
    started = []

    def fake(db, project, on_progress=None):
        started.append(project.id)
        return IngestOutcome(new_scans=[], changed_files=[])

    monkeypatch.setattr("app.services.ingest_run.ingest_project", fake)
    headers = auth_headers("root", "journal-admins")
    created = client.post(
        "/projects",
        json={"name": "Mine", "source_type": "local", "source_path_or_folder_id": str(local_scans_folder(tmp_path)), "languages": []},
        headers=headers,
    ).json()
    if status is not None:
        finished = utcnow() - ago
        db_session.add(IngestRun(project_id=created["id"], status=status, phase="done", started_at=finished, finished_at=finished))
        db_session.commit()
    return created["id"], headers, started


def test_opening_the_page_skips_the_check_when_one_succeeded_minutes_ago(client, db_session, tmp_path, monkeypatch):
    pid, headers, started = _project_with_last_check(client, db_session, tmp_path, monkeypatch, "done", timedelta(minutes=5))
    last_id = db_session.query(IngestRun).filter_by(project_id=pid).one().id

    resp = client.post(f"/projects/{pid}/ingest?if_not_recent=true", headers=headers)

    assert resp.status_code == 200
    assert resp.json() == {"ingest_run_id": last_id, "skipped": True}
    assert started == []
    assert db_session.query(IngestRun).filter_by(project_id=pid).count() == 1


def test_opening_the_page_checks_when_the_last_success_is_older_than_ten_minutes(client, db_session, tmp_path, monkeypatch):
    pid, headers, started = _project_with_last_check(client, db_session, tmp_path, monkeypatch, "done", timedelta(minutes=11))

    resp = client.post(f"/projects/{pid}/ingest?if_not_recent=true", headers=headers)

    assert "skipped" not in resp.json()
    assert started == [pid]
    assert db_session.query(IngestRun).filter_by(project_id=pid).count() == 2


def test_a_check_that_failed_minutes_ago_doesnt_count_as_recent(client, db_session, tmp_path, monkeypatch):
    pid, headers, started = _project_with_last_check(client, db_session, tmp_path, monkeypatch, "failed", timedelta(minutes=2))

    client.post(f"/projects/{pid}/ingest?if_not_recent=true", headers=headers)

    assert started == [pid]


def test_the_ingest_button_always_checks_however_recent_the_last_check(client, db_session, tmp_path, monkeypatch):
    pid, headers, started = _project_with_last_check(client, db_session, tmp_path, monkeypatch, "done", timedelta(minutes=1))

    client.post(f"/projects/{pid}/ingest", headers=headers)

    assert started == [pid]


def test_ingest_status_times_are_marked_utc_for_the_page_to_show_in_the_viewers_timezone(client, db_session, tmp_path, monkeypatch):
    pid, headers, _ = _project_with_last_check(client, db_session, tmp_path, monkeypatch, None, None)
    client.post(f"/projects/{pid}/ingest", headers=headers)

    status = client.get(f"/projects/{pid}/ingest-status", headers=headers).json()

    assert status["started_at"].endswith("Z") and status["finished_at"].endswith("Z")
    assert datetime.fromisoformat(status["finished_at"].replace("Z", "+00:00")) <= datetime.now(timezone.utc)


def test_any_check_that_works_clears_the_banners_error_and_one_that_fails_sets_it(db_session, tmp_path, monkeypatch):
    # With Drive checked once a day, the Ingest button's success has to
    # clear it too, or the banner would wait up to a day for the worker.
    monkeypatch.setattr("app.services.ingest_run.SessionLocal", _independent_session_factory(db_session))
    project = _make_local_project(db_session, tmp_path)
    project.last_ingest_error = "HttpError 500"
    project.last_ingest_error_at = utcnow()
    run = IngestRun(project_id=project.id)
    db_session.add(run)
    db_session.commit()

    run_ingest_tracked(project.id, run.id)

    db_session.expire_all()
    assert run.status == "done"
    assert project.last_ingest_error is None and project.last_ingest_error_at is None

    monkeypatch.setattr(
        "app.services.ingest_run.ingest_project",
        lambda db, project, on_progress=None: (_ for _ in ()).throw(RuntimeError("Drive API unavailable")),
    )
    again = IngestRun(project_id=project.id)
    db_session.add(again)
    db_session.commit()

    run_ingest_tracked(project.id, again.id)

    db_session.expire_all()
    assert again.status == "failed"
    assert project.last_ingest_error == "Drive API unavailable"
