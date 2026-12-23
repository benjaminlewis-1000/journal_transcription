"""A database error in one part of a worker tick must not spoil the rest
of it (audit 2026-12-15 #12): a failed flush leaves the session refusing
every query until it's rolled back."""
from sqlalchemy.orm import sessionmaker

from app.config import Settings
from app.models import Notebook, Page, Project, Scan
from app.worker import worker
from tests.conftest import TEST_CROP, add_user


def _break_session(db):
    db.add(Notebook())  # no project_id or label: the flush fails
    db.flush()


def _project(db, name):
    project = Project(name=name, source_type="local", source_path_or_folder_id="/x", credential_owner_id=add_user(db, "o").id)
    db.add(project)
    db.commit()
    return project


def test_a_failed_phase_does_not_spoil_the_phases_after_it(db_session, monkeypatch):
    _project(db_session, "p")
    monkeypatch.setattr(worker, "SessionLocal", sessionmaker(bind=db_session.get_bind(), autoflush=False))
    seen = []
    monkeypatch.setattr(worker, "run_originals_check", _break_session)
    monkeypatch.setattr(worker, "run_auto_discovery", lambda db: seen.append(db.query(Project).count()))
    for name in ("poll_batches", "run_cli_credential_heartbeat", "run_batch_auto_submit", "run_vision_ocr_pending"):
        monkeypatch.setattr(worker, name, lambda db: None)

    worker.tick()

    assert seen == [1]


def test_a_failed_project_does_not_spoil_auto_submit_for_the_next(db_session, monkeypatch):
    _project(db_session, "first")
    _project(db_session, "second")
    monkeypatch.setattr("app.config.get_settings", lambda user_id=None: Settings(journal_default_engine="cli"))
    reached = []

    def submit(db, project, max_pages=None):
        if not reached:
            reached.append(project.name)
            _break_session(db)
        reached.append(db.query(Project).filter_by(id=project.id).one().name)
        return {"done": 0, "skipped": 0, "usage_limit_hit": False, "credential_error": None, "cap_hit": None}

    monkeypatch.setattr("app.services.batch_submit.submit_ready_pages_via_cli", submit)
    worker.run_batch_auto_submit(db_session)

    assert len(reached) == 2, reached  # the first project failed, the second still ran


def test_a_failed_page_does_not_spoil_vision_ocr_for_the_next(db_session, monkeypatch):
    monkeypatch.setattr(worker, "get_settings", lambda user_id=None: Settings(google_vision_enabled=True))
    project = _project(db_session, "p")
    nb = Notebook(project_id=project.id, label="nb", sort_key="nb")
    db_session.add(nb)
    db_session.flush()
    for i in range(2):
        scan = Scan(notebook_id=nb.id, filename=f"s{i}.jpg", source_ref="/x", file_hash=f"h{i}")
        db_session.add(scan)
        db_session.flush()
        db_session.add(Page(scan_id=scan.id, notebook_id=nb.id, seq=i, crop=TEST_CROP, status="ready"))
    db_session.commit()
    done = []

    def ocr(db, page, owner_id):
        if not done:
            done.append("broke")
            _break_session(db)
        done.append(db.query(Page).filter_by(id=page.id).one().id)

    monkeypatch.setattr("app.services.vision_ocr.run_vision_ocr", ocr)
    worker.run_vision_ocr_pending(db_session)

    assert len(done) == 2, done  # the first page failed, the second still ran
