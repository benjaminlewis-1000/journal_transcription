"""Reproductions for open findings in docs/AUDIT_2026-12-15.md.

Each test asserts the CORRECT behavior and is marked strict-xfail while the
bug is open, so the suite stays green. Fixing a bug makes its test pass,
which strict xfail turns into a failure -- the cue to delete that test's
marker (keeping it as a normal regression test) and tick the item off in
the audit doc.
"""
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from app.config import Settings
from app.models import Batch, Notebook, Page, Project, Run, Scan, Span
from app.routers.scans import score_pending_scans
from app.services.page_image import page_picture
from tests.conftest import TEST_CROP, add_user, auth_headers, write_test_original, local_scans_folder


def audit(item: str):
    return pytest.mark.xfail(strict=True, raises=AssertionError, reason=f"open audit finding {item} -- see docs/AUDIT_2026-12-15.md")


def _local_project(client, headers, tmp_path, monkeypatch, name="Mission"):
    monkeypatch.setattr("app.config._base_settings", lambda: Settings(journal_data_dir=str(tmp_path)))
    resp = client.post(
        "/projects",
        json={"name": name, "source_type": "local", "source_path_or_folder_id": str(local_scans_folder(tmp_path)), "languages": ["en"]},
        headers=headers,
    )
    return resp.json()["id"]


def _spread_jpeg(path):
    arr = np.full((800, 1200), 230, dtype=np.uint8)
    arr[:, 590:610] = 30
    Image.fromarray(arr, mode="L").convert("RGB").save(path, "JPEG")


def test_recollecting_a_batch_does_not_clobber_human_review(db_session, monkeypatch):
    project = Project(name="p", source_type="local", source_path_or_folder_id="/x")
    db_session.add(project)
    db_session.flush()
    nb = Notebook(project_id=project.id, label="nb", sort_key="nb")
    db_session.add(nb)
    db_session.flush()
    scan = Scan(notebook_id=nb.id, filename="a.jpg", source_ref="/x/a.jpg", file_hash="h")
    db_session.add(scan)
    db_session.flush()
    page = Page(scan_id=scan.id, notebook_id=nb.id, seq=0, crop=TEST_CROP, status="submitted")
    db_session.add(page)
    batch = Batch(project_id=project.id, api_batch_id="api-1", model="m", status="submitted")
    db_session.add(batch)
    db_session.flush()
    db_session.add(Run(page_id=page.id, batch_id=batch.id, engine="batch", model="m", raw_json={}))
    db_session.commit()

    from app.services import batch_collect

    class FakeEngine:
        def __init__(self, owner_id=None):
            pass

        def poll(self, _):
            return "ended"

        def collect(self, _):
            return [{
                "custom_id": page.id, "status": "succeeded",
                "transcription": {"lines": [{"n": 1, "text": "machine text"}],
                                  "uncertain": [{"line": 1, "text": "machine", "alts": ["marine"]}]},
                "error": None, "tokens_in": 1, "tokens_out": 1, "tokens_cache_write": 0, "tokens_cache_read": 0,
            }]

    monkeypatch.setattr(batch_collect, "BatchEngine", FakeEngine)
    batch_collect.collect_batch_results(db_session, batch)
    assert page.status == "transcribed"

    page.text.text = "HUMAN EDIT"
    page.text.edited_by_human = True
    page.status = "reviewed"
    db_session.commit()

    batch_collect.collect_batch_results(db_session, batch)
    db_session.refresh(page)
    assert (page.text.text, page.status, db_session.query(Span).count()) == ("HUMAN EDIT", "reviewed", 1)


def test_rotating_a_single_regenerates_its_page_image(client, db_session, tmp_path, monkeypatch):
    headers = auth_headers("root", "journal-admins")
    project_id = _local_project(client, headers, tmp_path, monkeypatch)
    nb = Notebook(project_id=project_id, label="nb", sort_key="nb")
    db_session.add(nb)
    db_session.flush()
    arr = np.full((1000, 700), 230, dtype=np.uint8)
    arr[:200, :] = 10  # dark band at the top of the upside-down photo
    img_path = tmp_path / "upside.jpg"
    Image.fromarray(arr, mode="L").convert("RGB").save(img_path, "JPEG")
    scan = Scan(notebook_id=nb.id, filename="upside.jpg", source_ref=str(img_path), file_hash="h1")
    db_session.add(scan)
    db_session.commit()
    score_pending_scans(db_session, nb.id)

    client.post(f"/projects/{project_id}/scans/fix-rotation", json={"scan_id": scan.id, "rotation": 180}, headers=headers)
    client.post(f"/projects/{project_id}/scans/{scan.id}/approve-single", headers=headers)

    page = db_session.query(Page).filter_by(scan_id=scan.id).one()
    page_img = np.asarray(page_picture(page).convert("L"))
    assert page_img[-150:].mean() < page_img[:150].mean(), "page image still in the pre-rotation orientation"


def test_rotating_a_sideways_single_out_of_spread_then_approving_creates_a_page(client, db_session, tmp_path, monkeypatch):
    headers = auth_headers("root", "journal-admins")
    project_id = _local_project(client, headers, tmp_path, monkeypatch)
    nb = Notebook(project_id=project_id, label="nb", sort_key="nb")
    db_session.add(nb)
    db_session.flush()
    img_path = tmp_path / "sideways.jpg"
    Image.fromarray(np.full((700, 1000), 230, dtype=np.uint8), mode="L").convert("RGB").save(img_path, "JPEG")
    scan = Scan(notebook_id=nb.id, filename="sideways.jpg", source_ref=str(img_path), file_hash="h2")
    db_session.add(scan)
    db_session.commit()
    score_pending_scans(db_session, nb.id)
    db_session.refresh(scan)
    assert scan.is_spread  # landscape -> auto-guessed as a spread, so no page exists yet

    client.post(f"/projects/{project_id}/scans/fix-rotation", json={"scan_id": scan.id, "rotation": 90}, headers=headers)
    client.post(f"/projects/{project_id}/scans/{scan.id}/approve-single", headers=headers)
    assert db_session.query(Page).filter_by(scan_id=scan.id).count() == 1


def test_undo_then_reapprove_keeps_seq_dense(client, db_session, tmp_path, monkeypatch):
    headers = auth_headers("root", "journal-admins")
    project_id = _local_project(client, headers, tmp_path, monkeypatch)
    nb = Notebook(project_id=project_id, label="nb", sort_key="nb")
    db_session.add(nb)
    db_session.flush()
    scans = []
    for i in range(3):
        img_path = tmp_path / f"s{i}.jpg"
        _spread_jpeg(img_path)
        scan = Scan(notebook_id=nb.id, filename=f"s{i}.jpg", source_ref=str(img_path), file_hash=f"hh{i}")
        db_session.add(scan)
        scans.append(scan)
    db_session.commit()
    score_pending_scans(db_session, nb.id)
    for s in scans:
        client.post(f"/projects/{project_id}/scans/{s.id}/approve-split", headers=headers)
    client.post(f"/projects/{project_id}/scans/{scans[1].id}/unapprove-split", headers=headers)
    client.post(f"/projects/{project_id}/scans/{scans[1].id}/approve-split", headers=headers)

    db_session.expire_all()
    seqs = sorted(p.seq for p in db_session.query(Page).filter_by(notebook_id=nb.id))
    assert seqs == list(range(6)), seqs


def test_same_filename_in_two_drive_subfolders_gets_two_distinct_images(db_session, monkeypatch, tmp_path):
    from app.services.ingest import ingest_drive_folder

    class F:
        def __init__(self, id, name):
            self.id, self.name, self.modified_time = id, name, "t"

    tree = {
        "root": {"files": [], "folders": [F("fa", "Journal A"), F("fb", "Journal B")]},
        "fa": {"files": [F("a1", "IMG_0001.jpg")], "folders": []},
        "fb": {"files": [F("b1", "IMG_0001.jpg")], "folders": []},
    }

    class Client:
        def list_files(self, fid):
            return tree.get(fid, {}).get("files", [])

        def list_folders(self, fid):
            return tree.get(fid, {}).get("folders", [])

        def download(self, file_id, dest):
            Path(dest).write_bytes(file_id.encode())

    monkeypatch.setattr("app.services.drive_client.DriveClient", lambda user_id=None: Client())
    monkeypatch.setattr("app.config._base_settings", lambda: Settings(journal_data_dir=str(tmp_path)))
    project = Project(name="P", source_type="drive", source_path_or_folder_id="root", grouping_rule="subfolder")
    db_session.add(project)
    db_session.flush()
    ingest_drive_folder(db_session, project)

    contents = sorted(Path(s.source_ref).read_bytes() for s in db_session.query(Scan).all())
    assert contents == [b"a1", b"b1"], contents


def test_partial_multi_chunk_submit_still_records_submitted_batches(db_session, monkeypatch, tmp_path):
    from app.services import batch_submit

    monkeypatch.setattr(batch_submit, "get_settings", lambda user_id=None: Settings(transcription_enabled=True, batch_min_pages=1))
    monkeypatch.setattr(batch_submit, "require_transcription_enabled", lambda owner: None)
    project = Project(name="p", source_type="local", source_path_or_folder_id="/x", languages=[])
    db_session.add(project)
    db_session.flush()
    nb = Notebook(project_id=project.id, label="nb", sort_key="nb")
    db_session.add(nb)
    db_session.flush()
    for i in range(2):
        img = tmp_path / f"p{i}.jpg"
        write_test_original(img)
        scan = Scan(notebook_id=nb.id, filename=f"s{i}.jpg", source_ref=str(img), file_hash=f"h{i}", human_reviewed=True)
        db_session.add(scan)
        db_session.flush()
        db_session.add(Page(scan_id=scan.id, notebook_id=nb.id, seq=i, crop=TEST_CROP, status="ready"))
    db_session.commit()

    monkeypatch.setattr(batch_submit, "split_into_batches", lambda pages, model: [[p] for p in pages])
    submitted = []

    class Engine:
        def __init__(self, owner):
            pass

        def submit(self, chunk, model):
            if submitted:
                raise RuntimeError("network blip on chunk 2")
            submitted.append("api-batch-1")
            return "api-batch-1"

    monkeypatch.setattr(batch_submit, "BatchEngine", Engine)
    with pytest.raises(RuntimeError):
        batch_submit.submit_ready_pages(db_session, project, force=True)
    db_session.rollback()  # what the worker's session effectively does when the tick ends
    assert db_session.query(Batch).filter_by(api_batch_id="api-batch-1").count() == 1


def test_vision_ocr_failures_are_bounded_per_tick(db_session, monkeypatch):
    from app.worker import worker

    monkeypatch.setattr(worker, "get_settings", lambda user_id=None: Settings(google_vision_enabled=True))
    project = Project(name="p", source_type="local", source_path_or_folder_id="/x", credential_owner_id=add_user(db_session, "o").id)
    db_session.add(project)
    db_session.flush()
    nb = Notebook(project_id=project.id, label="nb", sort_key="nb")
    db_session.add(nb)
    db_session.flush()
    for i in range(60):
        scan = Scan(notebook_id=nb.id, filename=f"s{i}.jpg", source_ref="/x", file_hash=f"h{i}")
        db_session.add(scan)
        db_session.flush()
        db_session.add(Page(scan_id=scan.id, notebook_id=nb.id, seq=i, crop=TEST_CROP, status="ready"))
    db_session.commit()

    calls = []

    def boom(db, page, owner_id):
        calls.append(page.id)
        raise RuntimeError("credential revoked")

    monkeypatch.setattr("app.services.vision_ocr.run_vision_ocr", boom)
    worker.run_vision_ocr_pending(db_session)
    assert len(calls) <= worker.VISION_OCR_BATCH_SIZE, f"{len(calls)} Vision calls in one tick"
