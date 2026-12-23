from app.config import Settings
from app.models import Notebook, OcrRun, Page, Project, Scan
from app.worker import worker
from tests.conftest import TEST_CROP, add_user

ADMIN_A = "admin-a"
ADMIN_B = "admin-b"


def _make_page(db, seq, owner_id=ADMIN_A, status="transcribed", deferred=False):
    project = Project(name=f"p-{owner_id}-{seq}", source_type="local", source_path_or_folder_id="/x", credential_owner_id=add_user(db, owner_id).id)
    db.add(project)
    db.flush()
    notebook = Notebook(project_id=project.id, label="nb", sort_key="nb")
    db.add(notebook)
    db.flush()
    scan = Scan(notebook_id=notebook.id, filename=f"s{seq}.jpg", source_ref=f"/x/s{seq}.jpg", file_hash=f"h{seq}")
    db.add(scan)
    db.flush()
    page = Page(scan_id=scan.id, notebook_id=notebook.id, seq=seq, crop=TEST_CROP, status=status, deferred=deferred)
    db.add(page)
    # Committed, as the worker only ever sees committed rows: a failed
    # page's rollback (audit #12) would otherwise throw these away.
    db.commit()
    return page


def _mock_vision_enabled(monkeypatch, enabled_for: set):
    monkeypatch.setattr(worker, "get_settings", lambda user_id=None: Settings(google_vision_enabled=user_id in enabled_for))


def test_noop_when_vision_disabled(db_session, monkeypatch):
    _mock_vision_enabled(monkeypatch, enabled_for=set())
    calls = []
    monkeypatch.setattr("app.services.vision_ocr.run_vision_ocr", lambda db, page, owner_id: calls.append(page.id))

    _make_page(db_session, 0)
    worker.run_vision_ocr_pending(db_session)

    assert calls == []


def test_processes_pages_without_an_existing_ocr_run(db_session, monkeypatch):
    _mock_vision_enabled(monkeypatch, enabled_for={ADMIN_A})
    calls = []
    monkeypatch.setattr("app.services.vision_ocr.run_vision_ocr", lambda db, page, owner_id: calls.append(page.id))

    page = _make_page(db_session, 0)
    worker.run_vision_ocr_pending(db_session)

    assert calls == [page.id]


def test_skips_a_deferred_page(db_session, monkeypatch):
    # A deferred page (a cover/doodle a human marked "don't transcribe")
    # is never going anywhere near the review queue, so there's no point
    # spending a Vision OCR call on it either.
    _mock_vision_enabled(monkeypatch, enabled_for={ADMIN_A})
    calls = []
    monkeypatch.setattr("app.services.vision_ocr.run_vision_ocr", lambda db, page, owner_id: calls.append(page.id))

    _make_page(db_session, 0, deferred=True)
    worker.run_vision_ocr_pending(db_session)

    assert calls == []


def test_skips_pages_that_already_have_an_ocr_run(db_session, monkeypatch):
    _mock_vision_enabled(monkeypatch, enabled_for={ADMIN_A})
    calls = []
    monkeypatch.setattr("app.services.vision_ocr.run_vision_ocr", lambda db, page, owner_id: calls.append(page.id))

    page = _make_page(db_session, 0)
    db_session.add(OcrRun(page_id=page.id, engine="google_vision", raw_json={}))
    db_session.commit()

    worker.run_vision_ocr_pending(db_session)

    assert calls == []


def test_skips_pages_still_pending_split(db_session, monkeypatch):
    _mock_vision_enabled(monkeypatch, enabled_for={ADMIN_A})
    calls = []
    monkeypatch.setattr("app.services.vision_ocr.run_vision_ocr", lambda db, page, owner_id: calls.append(page.id))

    _make_page(db_session, 0, status="split_pending")
    worker.run_vision_ocr_pending(db_session)

    assert calls == []


def test_one_admins_disabled_toggle_does_not_affect_anothers_pages(db_session, monkeypatch):
    """The core of the per-admin change: Vision being off for admin A
    must not silently also skip admin B's pages, and vice versa.
    """
    _mock_vision_enabled(monkeypatch, enabled_for={ADMIN_B})
    calls = []
    monkeypatch.setattr("app.services.vision_ocr.run_vision_ocr", lambda db, page, owner_id: calls.append((page.id, owner_id)))

    page_a = _make_page(db_session, 0, owner_id=ADMIN_A)
    page_b = _make_page(db_session, 1, owner_id=ADMIN_B)
    worker.run_vision_ocr_pending(db_session)

    assert calls == [(page_b.id, ADMIN_B)]
    assert page_a.id not in [c[0] for c in calls]


def test_one_failing_page_does_not_block_the_rest(db_session, monkeypatch):
    _mock_vision_enabled(monkeypatch, enabled_for={ADMIN_A})

    calls = []

    def _tracked(db, page, owner_id):
        calls.append(page.id)
        if page.seq == 0:
            raise RuntimeError("Vision API error: quota exceeded")

    monkeypatch.setattr("app.services.vision_ocr.run_vision_ocr", _tracked)

    _make_page(db_session, 0)
    page1 = _make_page(db_session, 1)
    worker.run_vision_ocr_pending(db_session)

    assert page1.id in calls
    assert len(calls) == 2
