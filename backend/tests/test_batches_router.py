from app.timeutil import utcnow
from app.config import Settings
from app.models import Notebook, Page, Scan
from tests.conftest import TEST_CROP, auth_headers, write_test_original, local_scans_folder


class _FakeBatchEngine:
    def __init__(self, owner_id=None):
        pass

    def submit(self, pages, model):
        return "fake-batch-id"


class _FakeCliEngine:
    def __init__(self, owner_id=None):
        pass

    def transcribe_one(self, page, model=None):
        return {"lines": [{"n": 1, "text": "ok", "new_paragraph": True}], "uncertain": []}


def _patch_engine(monkeypatch, tmp_path):
    monkeypatch.setattr("app.services.batch_submit.BatchEngine", _FakeBatchEngine)
    monkeypatch.setattr("app.services.batch_submit.CliEngine", _FakeCliEngine)
    monkeypatch.setattr("app.config._base_settings", lambda: Settings(journal_data_dir=str(tmp_path)))


def _make_project_with_ready_pages(client, headers, tmp_path, db_session, count, notebook_label="nb", human_reviewed=True):
    project_id = client.post(
        "/projects",
        json={"name": "Mission", "source_type": "local", "source_path_or_folder_id": str(local_scans_folder(tmp_path)), "languages": ["en"]},
        headers=headers,
    ).json()["id"]
    notebook = Notebook(project_id=project_id, label=notebook_label, sort_key=notebook_label, layout="single")
    db_session.add(notebook)
    db_session.flush()
    for i in range(count):
        img_path = tmp_path / f"p{i}.jpg"
        write_test_original(img_path)
        scan = Scan(notebook_id=notebook.id, filename=f"p{i}.jpg", source_ref=str(img_path), file_hash=f"h{i}", human_reviewed=human_reviewed)
        db_session.add(scan)
        db_session.flush()
        db_session.add(Page(scan_id=scan.id, notebook_id=notebook.id, seq=i, side="single", crop=TEST_CROP, status="ready"))
    db_session.commit()
    return project_id, notebook.id


def _enable_transcription(client, headers):
    client.put("/admin/settings", json={"transcription_enabled": True}, headers=headers)


def test_submit_is_blocked_while_transcription_is_disabled(client, db_session, tmp_path, monkeypatch):
    _patch_engine(monkeypatch, tmp_path)
    headers = auth_headers("root", "journal-admins")
    project_id, _ = _make_project_with_ready_pages(client, headers, tmp_path, db_session, count=25)

    resp = client.post(f"/projects/{project_id}/batches/submit", headers=headers)
    assert resp.status_code == 403
    assert "disabled" in resp.json()["detail"].lower()

    # Confirms it really didn't submit anything.
    assert db_session.query(Page).filter_by(status="submitted").count() == 0


def test_submit_holds_a_batch_below_the_minimum_page_threshold(client, db_session, tmp_path, monkeypatch):
    _patch_engine(monkeypatch, tmp_path)
    headers = auth_headers("root", "journal-admins")
    _enable_transcription(client, headers)
    project_id, _ = _make_project_with_ready_pages(client, headers, tmp_path, db_session, count=3)

    resp = client.post(f"/projects/{project_id}/batches/submit", headers=headers)
    assert resp.status_code == 200
    body = resp.json()
    assert body["held"] is True
    assert body["pages"] == 3
    assert body["min_pages"] == 20
    assert db_session.query(Page).filter_by(status="submitted").count() == 0


def test_submit_routes_to_cli_engine_when_thats_the_configured_default(client, db_session, tmp_path, monkeypatch):
    # The actual bug: this route used to always use the Batch API
    # regardless of journal_default_engine, so an admin who'd chosen
    # "claude -p" still got real Batch API spend via this button.
    _patch_engine(monkeypatch, tmp_path)
    headers = auth_headers("root", "journal-admins")
    _enable_transcription(client, headers)
    client.put("/admin/settings", json={"journal_default_engine": "cli", "batch_min_pages": 1}, headers=headers)
    project_id, _ = _make_project_with_ready_pages(client, headers, tmp_path, db_session, count=3)

    resp = client.post(f"/projects/{project_id}/batches/submit", headers=headers)
    assert resp.status_code == 200
    body = resp.json()
    assert body["sending"] == 3  # answered at once, sent after (audit #39)
    assert "batches" not in body
    db_session.expire_all()
    assert db_session.query(Page).filter_by(status="transcribed").count() == 3
    from app.models import Batch

    assert db_session.query(Batch).count() == 0


def test_submit_force_overrides_the_holding_threshold(client, db_session, tmp_path, monkeypatch):
    _patch_engine(monkeypatch, tmp_path)
    headers = auth_headers("root", "journal-admins")
    _enable_transcription(client, headers)
    project_id, _ = _make_project_with_ready_pages(client, headers, tmp_path, db_session, count=3)

    resp = client.post(f"/projects/{project_id}/batches/submit?force=true", headers=headers)
    assert resp.status_code == 200
    body = resp.json()
    assert body.get("held") is not True
    assert len(body["batches"]) == 1
    assert db_session.query(Page).filter_by(status="submitted").count() == 3


def test_submit_proceeds_once_enabled_and_above_the_threshold(client, db_session, tmp_path, monkeypatch):
    _patch_engine(monkeypatch, tmp_path)
    headers = auth_headers("root", "journal-admins")
    _enable_transcription(client, headers)
    project_id, _ = _make_project_with_ready_pages(client, headers, tmp_path, db_session, count=25)

    resp = client.post(f"/projects/{project_id}/batches/submit", headers=headers)
    assert resp.status_code == 200
    body = resp.json()
    assert body.get("held") is not True
    assert body["pages"] == 25
    assert db_session.query(Page).filter_by(status="submitted").count() == 25


def test_ready_count_reports_before_a_submit_is_attempted(client, db_session, tmp_path, monkeypatch):
    headers = auth_headers("root", "journal-admins")
    project_id, _ = _make_project_with_ready_pages(client, headers, tmp_path, db_session, count=5)

    resp = client.get(f"/projects/{project_id}/batches/ready-count", headers=headers)
    assert resp.status_code == 200
    body = resp.json()
    assert body == {"ready": 5, "deferred": 0, "reviewed_ready": 5, "min_pages": 20, "transcription_enabled": False}


def test_ready_count_distinguishes_ready_from_reviewed(client, db_session, tmp_path, monkeypatch):
    headers = auth_headers("root", "journal-admins")
    project_id, _ = _make_project_with_ready_pages(client, headers, tmp_path, db_session, count=5, human_reviewed=False)

    resp = client.get(f"/projects/{project_id}/batches/ready-count", headers=headers)
    body = resp.json()
    assert body["ready"] == 5
    assert body["reviewed_ready"] == 0


def test_ready_count_excludes_deferred_pages(client, db_session, tmp_path, monkeypatch):
    # The actual bug: this count used to include deferred pages (covers/
    # doodles a human marked as not worth transcribing), which will
    # never actually be submitted -- see _gather_submittable_pages's own
    # Page.deferred.is_(False) filter -- so the dashboard said "N
    # reviewed & ready" for pages stuck at that count forever.
    headers = auth_headers("root", "journal-admins")
    project_id, _ = _make_project_with_ready_pages(client, headers, tmp_path, db_session, count=5)
    for page in db_session.query(Page).filter_by(status="ready").limit(2).all():
        page.deferred = True
    db_session.commit()

    resp = client.get(f"/projects/{project_id}/batches/ready-count", headers=headers)
    body = resp.json()
    assert body["ready"] == 3
    assert body["reviewed_ready"] == 3


def test_submit_does_not_touch_pages_whose_scan_is_unreviewed_even_when_forced(client, db_session, tmp_path, monkeypatch):
    _patch_engine(monkeypatch, tmp_path)
    headers = auth_headers("root", "journal-admins")
    _enable_transcription(client, headers)
    project_id, _ = _make_project_with_ready_pages(client, headers, tmp_path, db_session, count=3, human_reviewed=False)

    resp = client.post(f"/projects/{project_id}/batches/submit?force=true", headers=headers)
    assert resp.status_code == 200
    assert db_session.query(Page).filter_by(status="submitted").count() == 0
    assert db_session.query(Page).filter_by(status="ready").count() == 3


def test_a_page_waiting_past_24h_submits_even_below_the_threshold(client, db_session, tmp_path, monkeypatch):
    """The time-based override: a small, slow-growing project shouldn't
    hold its pages forever just because it never reaches batch_min_pages
    on its own.
    """
    from datetime import datetime, timedelta

    _patch_engine(monkeypatch, tmp_path)
    headers = auth_headers("root", "journal-admins")
    _enable_transcription(client, headers)
    project_id, _ = _make_project_with_ready_pages(client, headers, tmp_path, db_session, count=3)

    old = utcnow() - timedelta(hours=25)
    db_session.query(Page).update({"created_at": old})
    db_session.commit()

    resp = client.post(f"/projects/{project_id}/batches/submit", headers=headers)
    assert resp.status_code == 200
    body = resp.json()
    assert body.get("held") is not True
    assert body["auto_aged"] is True
    assert db_session.query(Page).filter_by(status="submitted").count() == 3


def test_submit_with_claude_p_is_refused_at_once_while_another_submission_runs(client, db_session, tmp_path, monkeypatch):
    from datetime import datetime, timedelta

    from app.models import Project

    _patch_engine(monkeypatch, tmp_path)
    headers = auth_headers("root", "journal-admins")
    _enable_transcription(client, headers)
    client.put("/admin/settings", json={"journal_default_engine": "cli", "batch_min_pages": 1}, headers=headers)
    project_id, _ = _make_project_with_ready_pages(client, headers, tmp_path, db_session, count=2)
    project = db_session.get(Project, project_id)
    project.submit_lease_token, project.submit_lease_until = "the worker's", utcnow() + timedelta(minutes=5)
    db_session.commit()

    resp = client.post(f"/projects/{project_id}/batches/submit", headers=headers)

    assert resp.status_code == 409
    db_session.expire_all()
    assert db_session.query(Page).filter_by(status="ready").count() == 2


def test_submit_with_claude_p_and_nothing_ready_sends_nothing(client, db_session, tmp_path, monkeypatch):
    _patch_engine(monkeypatch, tmp_path)
    headers = auth_headers("root", "journal-admins")
    _enable_transcription(client, headers)
    client.put("/admin/settings", json={"journal_default_engine": "cli", "batch_min_pages": 1}, headers=headers)
    project_id, _ = _make_project_with_ready_pages(client, headers, tmp_path, db_session, count=2, human_reviewed=False)
    sent = []
    monkeypatch.setattr("app.routers.batches.send_via_cli_in_background", lambda *a: sent.append(a))

    resp = client.post(f"/projects/{project_id}/batches/submit", headers=headers)

    assert (resp.status_code, resp.json()["pages"], "sending" in resp.json(), sent) == (200, 0, False, [])
