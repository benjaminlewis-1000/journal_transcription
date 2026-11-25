from datetime import datetime, timedelta

from app.config import Settings
from app.models import Batch, Notebook, Page, Project, Scan
from app.worker import worker

OWNER = "admin-a"


class _FakeBatchEngine:
    def __init__(self, owner_id=None):
        pass

    def submit(self, pages, model):
        return "fake-batch-id"


def _make_project_with_ready_pages(db, tmp_path, count, created_at=None, human_reviewed=True):
    project = Project(name="p", source_type="local", source_path_or_folder_id=str(tmp_path), credential_owner_id=OWNER)
    db.add(project)
    db.flush()
    notebook = Notebook(project_id=project.id, label="nb", sort_key="nb")
    db.add(notebook)
    db.flush()
    for i in range(count):
        img_path = tmp_path / f"p{i}.jpg"
        img_path.write_bytes(b"fake-jpeg-bytes")
        scan = Scan(notebook_id=notebook.id, filename=f"p{i}.jpg", source_ref=str(img_path), file_hash=f"h{i}", human_reviewed=human_reviewed)
        db.add(scan)
        db.flush()
        page = Page(scan_id=scan.id, notebook_id=notebook.id, seq=i, side="single", image_path=str(img_path), status="ready")
        if created_at:
            page.created_at = created_at
        db.add(page)
    db.commit()
    return project


def _mock_settings(monkeypatch, **overrides):
    monkeypatch.setattr("app.services.batch_submit.get_settings", lambda user_id=None: Settings(**overrides))
    monkeypatch.setattr("app.services.transcribe.get_settings", lambda user_id=None: Settings(**overrides))


def test_auto_submit_is_silently_skipped_while_transcription_is_disabled(db_session, tmp_path, monkeypatch):
    monkeypatch.setattr("app.services.batch_submit.BatchEngine", _FakeBatchEngine)
    _mock_settings(monkeypatch, transcription_enabled=False)
    _make_project_with_ready_pages(db_session, tmp_path, count=25)

    worker.run_batch_auto_submit(db_session)  # must not raise

    assert db_session.query(Page).filter_by(status="submitted").count() == 0


def test_auto_submit_fires_once_the_threshold_is_met(db_session, tmp_path, monkeypatch):
    monkeypatch.setattr("app.services.batch_submit.BatchEngine", _FakeBatchEngine)
    _mock_settings(monkeypatch, transcription_enabled=True, batch_min_pages=20)
    _make_project_with_ready_pages(db_session, tmp_path, count=25)

    worker.run_batch_auto_submit(db_session)

    assert db_session.query(Page).filter_by(status="submitted").count() == 25
    assert db_session.query(Batch).count() == 1


def test_auto_submit_holds_a_small_fresh_batch(db_session, tmp_path, monkeypatch):
    monkeypatch.setattr("app.services.batch_submit.BatchEngine", _FakeBatchEngine)
    _mock_settings(monkeypatch, transcription_enabled=True, batch_min_pages=20)
    _make_project_with_ready_pages(db_session, tmp_path, count=3)

    worker.run_batch_auto_submit(db_session)

    assert db_session.query(Page).filter_by(status="submitted").count() == 0


def test_auto_submit_fires_for_a_small_batch_once_it_has_aged_past_24h(db_session, tmp_path, monkeypatch):
    monkeypatch.setattr("app.services.batch_submit.BatchEngine", _FakeBatchEngine)
    _mock_settings(monkeypatch, transcription_enabled=True, batch_min_pages=20)
    old = datetime.utcnow() - timedelta(hours=25)
    _make_project_with_ready_pages(db_session, tmp_path, count=3, created_at=old)

    worker.run_batch_auto_submit(db_session)

    assert db_session.query(Page).filter_by(status="submitted").count() == 3


def test_auto_submit_never_touches_pages_whose_scan_is_not_human_reviewed(db_session, tmp_path, monkeypatch):
    """The actual incident this guards against: enabling
    transcription_enabled must not be enough on its own to spend real
    money on a page nobody has actually looked at -- not even with
    force, not even aged past the hold window. See Scan.human_reviewed.
    """
    monkeypatch.setattr("app.services.batch_submit.BatchEngine", _FakeBatchEngine)
    _mock_settings(monkeypatch, transcription_enabled=True, batch_min_pages=1)
    old = datetime.utcnow() - timedelta(hours=25)
    _make_project_with_ready_pages(db_session, tmp_path, count=25, created_at=old, human_reviewed=False)

    worker.run_batch_auto_submit(db_session)

    assert db_session.query(Page).filter_by(status="submitted").count() == 0
    assert db_session.query(Page).filter_by(status="ready").count() == 25
    assert db_session.query(Batch).count() == 0


def test_auto_submit_only_touches_the_reviewed_subset_in_a_mixed_project(db_session, tmp_path, monkeypatch):
    monkeypatch.setattr("app.services.batch_submit.BatchEngine", _FakeBatchEngine)
    _mock_settings(monkeypatch, transcription_enabled=True, batch_min_pages=1)
    project = _make_project_with_ready_pages(db_session, tmp_path, count=5, human_reviewed=True)
    # Same project, same notebook structure, more pages added unreviewed.
    from app.models import Notebook as NotebookModel

    notebook = db_session.query(NotebookModel).filter_by(project_id=project.id).one()
    for i in range(5, 10):
        img_path = tmp_path / f"p{i}.jpg"
        img_path.write_bytes(b"fake-jpeg-bytes")
        scan = Scan(notebook_id=notebook.id, filename=f"p{i}.jpg", source_ref=str(img_path), file_hash=f"h{i}", human_reviewed=False)
        db_session.add(scan)
        db_session.flush()
        db_session.add(Page(scan_id=scan.id, notebook_id=notebook.id, seq=i, side="single", image_path=str(img_path), status="ready"))
    db_session.commit()

    worker.run_batch_auto_submit(db_session)

    assert db_session.query(Page).filter_by(status="submitted").count() == 5
    assert db_session.query(Page).filter_by(status="ready").count() == 5
