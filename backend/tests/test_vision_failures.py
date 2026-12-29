"""How Vision OCR failures are counted, so none of them can be paid for
over and over (audit 2026-12-15 #10). See the worker's
run_vision_ocr_pending and app/services/vision_ocr.py."""
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy.exc import OperationalError

from app.timeutil import utcnow
from app.config import Settings
from app.models import Notebook, OcrRun, Page, Project, Scan
from app.services import vision_ocr
from app.services.vision_ocr import VisionAccountError
from app.worker import worker
from tests.conftest import TEST_CROP, add_user, auth_headers, local_scans_folder

OWNER = "admin-a"


@pytest.fixture
def store(monkeypatch):
    """Per-admin settings that remember what's written to them, as the
    real overrides file does between ticks."""
    saved: dict = {}
    monkeypatch.setattr(worker, "get_settings", lambda user_id=None: Settings(google_vision_enabled=True, **saved))
    monkeypatch.setattr("app.config.write_overrides", lambda updates, owner_id=None: saved.update(updates))
    return saved


def _pages(db, count):
    project = Project(name="p", source_type="local", source_path_or_folder_id="/x", credential_owner_id=add_user(db, OWNER).id)
    db.add(project)
    db.flush()
    nb = Notebook(project_id=project.id, label="nb", sort_key="nb")
    db.add(nb)
    db.flush()
    pages = []
    for i in range(count):
        scan = Scan(notebook_id=nb.id, filename=f"s{i}.jpg", source_ref="/x", file_hash=f"h{i}")
        db.add(scan)
        db.flush()
        page = Page(scan_id=scan.id, notebook_id=nb.id, seq=i, crop=TEST_CROP, status="transcribed")
        db.add(page)
        pages.append(page)
    db.commit()
    return project, pages


def _vision(monkeypatch, decide):
    """Replaces the real Vision call: `decide(page)` raises to fail, or
    returns to succeed (an OcrRun is saved, as the real one does)."""
    calls = []

    def run(db, page, owner_id):
        calls.append(page.id)
        decide(page)
        db.add(OcrRun(page_id=page.id, words=[]))
        db.commit()

    monkeypatch.setattr("app.services.vision_ocr.run_vision_ocr", run)
    return calls


def _fail(error):
    def decide(page):
        raise error

    return decide


def test_an_account_problem_costs_the_pages_nothing_and_pauses_after_3(db_session, monkeypatch, store):
    _, pages = _pages(db_session, 10)
    calls = _vision(monkeypatch, _fail(VisionAccountError("credential revoked")))

    worker.run_vision_ocr_pending(db_session)

    assert len(calls) == 3
    assert all(p.ocr_attempts == 0 for p in pages)  # refused before any work: no page is to blame
    assert store["google_vision_pause_reason"] == "credential revoked"
    assert datetime.fromisoformat(store["google_vision_paused_until"]) > utcnow() + timedelta(hours=5)


def test_a_page_problem_counts_against_the_page(db_session, monkeypatch, store):
    _, (bad, good) = _pages(db_session, 2)
    _vision(monkeypatch, lambda page: (_ for _ in ()).throw(RuntimeError("Vision API error: bad image")) if page.id == bad.id else None)

    worker.run_vision_ocr_pending(db_session)

    db_session.refresh(bad)
    assert (bad.ocr_attempts, bad.last_ocr_error) == (1, "Vision API error: bad image")
    assert db_session.query(OcrRun).filter_by(page_id=good.id).count() == 1
    assert store["google_vision_failures_in_a_row"] == 0  # the page that worked reset it
    assert not store.get("google_vision_paused_until")


def test_a_page_is_given_up_on_after_3_tries(db_session, monkeypatch, store):
    _, (bad,) = _pages(db_session, 1)
    calls = _vision(monkeypatch, _fail(RuntimeError("Vision API error: bad image")))

    for _ in range(3):
        worker.run_vision_ocr_pending(db_session)
        store.pop("google_vision_paused_until", None)  # leave the overall pause out of this one
    for _ in range(5):
        worker.run_vision_ocr_pending(db_session)

    assert len(calls) == 3
    db_session.refresh(bad)
    assert bad.ocr_attempts == 3


def test_waste_is_capped_when_every_call_fails(db_session, monkeypatch, store):
    """The cost guarantee: 3 failed calls, then 6 hours' pause, then one
    page; while it keeps failing, one call per pause."""
    _pages(db_session, 30)
    calls = _vision(monkeypatch, _fail(TypeError("a bug after Google already read the page")))

    worker.run_vision_ocr_pending(db_session)
    assert len(calls) == 3

    for _ in range(5):  # paused
        worker.run_vision_ocr_pending(db_session)
    assert len(calls) == 3

    store["google_vision_paused_until"] = (utcnow() - timedelta(minutes=1)).isoformat()  # 6 h later
    worker.run_vision_ocr_pending(db_session)
    assert len(calls) == 4
    assert datetime.fromisoformat(store["google_vision_paused_until"]) > utcnow()


def test_failures_count_toward_the_per_tick_cap(db_session, monkeypatch, store):
    _, pages = _pages(db_session, 40)
    bad = {p.id for p in pages[::2]}  # every other page fails, so the in-a-row pause never trips
    calls = _vision(monkeypatch, lambda page: (_ for _ in ()).throw(RuntimeError("bad image")) if page.id in bad else None)

    worker.run_vision_ocr_pending(db_session)

    assert len(calls) == worker.VISION_OCR_BATCH_SIZE


def test_a_page_that_worked_clears_a_pause_that_has_run_out(db_session, monkeypatch, store):
    _pages(db_session, 2)
    store.update(
        google_vision_failures_in_a_row=7,
        google_vision_paused_until=(utcnow() - timedelta(minutes=1)).isoformat(),
        google_vision_pause_reason="credential revoked",
    )
    calls = _vision(monkeypatch, lambda page: None)

    worker.run_vision_ocr_pending(db_session)

    assert len(calls) == 2
    assert store["google_vision_failures_in_a_row"] == 0
    assert store["google_vision_paused_until"] is None and store["google_vision_pause_reason"] is None


def test_a_paid_result_gets_a_second_try_when_the_database_is_busy(db_session, monkeypatch):
    _, (page,) = _pages(db_session, 1)
    monkeypatch.setattr(vision_ocr, "get_settings", lambda user_id=None: Settings(google_vision_enabled=True))
    monkeypatch.setattr(vision_ocr, "page_jpeg", lambda page: b"jpeg")
    monkeypatch.setattr(vision_ocr, "SAVE_RETRY_SECONDS", 0)
    response = SimpleNamespace(error=SimpleNamespace(message=""), full_text_annotation=SimpleNamespace(pages=[]))
    sent = []
    monkeypatch.setattr(vision_ocr, "_vision_client", lambda owner_id: SimpleNamespace(document_text_detection=lambda image, retry=None, timeout=None: sent.append(1) or response))
    real_commit = db_session.commit
    commits = []

    def commit():
        commits.append(1)
        if len(commits) == 1:
            raise OperationalError("INSERT", {}, Exception("database is locked"))
        real_commit()

    monkeypatch.setattr(db_session, "commit", commit)
    vision_ocr.run_vision_ocr(db_session, page, OWNER)

    assert len(sent) == 1
    assert db_session.query(OcrRun).filter_by(page_id=page.id).count() == 1


@pytest.mark.parametrize("failure", ["credential", "refused"])
def test_account_failures_are_told_apart_from_page_failures(db_session, monkeypatch, failure):
    from google.api_core import exceptions as google_errors

    _, (page,) = _pages(db_session, 1)
    monkeypatch.setattr(vision_ocr, "get_settings", lambda user_id=None: Settings(google_vision_enabled=True))
    monkeypatch.setattr(vision_ocr, "page_jpeg", lambda page: b"jpeg")
    if failure == "credential":
        monkeypatch.setattr(vision_ocr, "get_shared_credentials", lambda owner_id: (_ for _ in ()).throw(FileNotFoundError("no file")))
    else:

        def refuse(image, retry=None, timeout=None):
            raise google_errors.PermissionDenied("Cloud Vision API has not been used in project")

        monkeypatch.setattr(vision_ocr, "_vision_client", lambda owner_id: SimpleNamespace(document_text_detection=refuse))
    with pytest.raises(VisionAccountError):
        vision_ocr.run_vision_ocr(db_session, page, OWNER)


def test_failed_pages_lists_pages_vision_gave_up_on_and_retry_requeues_them(client, db_session, monkeypatch, tmp_path):
    headers = auth_headers("root", "journal-admins")
    monkeypatch.setattr("app.config._base_settings", lambda: Settings(journal_data_dir=str(tmp_path)))
    project_id = client.post(
        "/projects",
        json={"name": "M", "source_type": "local", "source_path_or_folder_id": str(local_scans_folder(tmp_path)), "languages": ["en"]},
        headers=headers,
    ).json()["id"]
    nb = Notebook(project_id=project_id, label="Journal 1", sort_key="1")
    db_session.add(nb)
    db_session.flush()
    scan = Scan(notebook_id=nb.id, filename="a.jpg", source_ref="/x", file_hash="h")
    db_session.add(scan)
    db_session.flush()
    page = Page(scan_id=scan.id, notebook_id=nb.id, seq=0, crop=TEST_CROP, status="transcribed", ocr_attempts=3, last_ocr_error="bad image")
    db_session.add(page)
    db_session.commit()

    items = client.get(f"/projects/{project_id}/pages/failed", headers=headers).json()
    assert [(i["kind"], i["attempts"], i["last_error"]) for i in items] == [("vision", 3, "bad image")]

    assert client.post(f"/projects/{project_id}/pages/{page.id}/retry-vision-ocr", headers=headers).status_code == 200
    db_session.refresh(page)
    assert (page.ocr_attempts, page.last_ocr_error) == (0, None)
    assert client.get(f"/projects/{project_id}/pages/failed", headers=headers).json() == []


def test_uploading_a_google_credential_lifts_a_vision_pause_but_keeps_the_count(client, db_session, monkeypatch, tmp_path):
    import io

    from app.config import get_settings, write_overrides
    from app.models import User

    monkeypatch.setattr("app.config._base_settings", lambda: Settings(journal_data_dir=str(tmp_path)))
    monkeypatch.setattr("app.config.per_admin_secrets_dir", lambda user_id: tmp_path / "secrets" / user_id)
    headers = auth_headers("root", "journal-admins")
    client.get("/admin/settings", headers=headers)  # creates the user row
    user_id = db_session.query(User).filter_by(auth_subject="root").one().id
    write_overrides(
        {"google_vision_failures_in_a_row": 3, "google_vision_paused_until": "2999-01-01T00:00:00", "google_vision_pause_reason": "revoked"},
        user_id,
    )

    resp = client.post(
        "/admin/settings/google-credential?kind=service_account&acknowledged_shared_credential=true",
        files={"file": ("sa.json", io.BytesIO(b'{"type": "service_account"}'), "application/json")},
        headers=headers,
    )

    assert resp.status_code == 200
    settings = get_settings(user_id)
    assert (settings.google_vision_paused_until, settings.google_vision_pause_reason) == (None, None)
    assert settings.google_vision_failures_in_a_row == 3  # one more failure pauses again


def test_the_admin_banner_shows_a_vision_pause_and_given_up_pages(db_session, monkeypatch):
    from app.services import setup_check

    project, (page,) = _pages(db_session, 1)
    page.ocr_attempts = 3
    db_session.commit()
    until = (utcnow() + timedelta(hours=5)).isoformat()
    monkeypatch.setattr(
        setup_check,
        "get_settings",
        lambda user_id=None: Settings(google_vision_enabled=True, google_vision_paused_until=until, google_vision_pause_reason="revoked"),
    )

    issues = {issue.id: issue for issue in setup_check.check_setup(db_session, OWNER)}

    assert issues["vision_ocr_paused"].detail == "revoked"
    assert "1 page" in issues[f"vision_failures_{project.id}"].title
