"""Ingest and split scoring do their slow work (downloads, hashing,
scoring) without holding the database's write lock, and write in short
batches (audit 2026-12-15 #11; measured before the fix: saves made during
a 30-file Drive ingest waited the full 5 s busy_timeout, half of them
then failing with "database is locked").

Each test checks from a second connection that never waits
(timeout=0), standing in for a review-screen save."""
import sqlite3
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from app.config import Settings
from app.models import Notebook, Page, Project, Scan
from app.routers import scans as scans_router
from app.services import ingest
from tests.conftest import TEST_CROP


class _File:
    def __init__(self, id, name, modified_time="t1"):
        self.id, self.name, self.modified_time = id, name, modified_time


def _can_write_now(db) -> bool:
    """Whether another connection could write this instant, without waiting."""
    other = sqlite3.connect(db.get_bind().url.database, timeout=0)
    try:
        other.execute("CREATE TABLE IF NOT EXISTS _probe (x)")
        other.execute("INSERT INTO _probe VALUES (1)")
        other.commit()
        return True
    except sqlite3.OperationalError as exc:
        assert "locked" in str(exc)
        return False
    finally:
        other.close()


def _scans_seen_by_another_connection(db) -> int:
    other = sqlite3.connect(db.get_bind().url.database, timeout=0)
    try:
        return other.execute("SELECT count(*) FROM scans").fetchone()[0]
    finally:
        other.close()


class _Drive:
    def __init__(self, files, on_download=None):
        self.files = files
        self.on_download = on_download or (lambda file_id: None)

    def list_files(self, folder_id):
        return self.files if folder_id == "root" else []

    def list_folders(self, folder_id):
        return []

    def download(self, file_id, dest):
        self.on_download(file_id)
        Path(dest).write_bytes(file_id.encode())


def _drive_project(db, monkeypatch, tmp_path, drive):
    monkeypatch.setattr("app.services.drive_client.DriveClient", lambda user_id=None: drive)
    monkeypatch.setattr("app.config._base_settings", lambda: Settings(journal_data_dir=str(tmp_path)))
    project = Project(name="P", source_type="drive", source_path_or_folder_id="root", grouping_rule="prefix")
    db.add(project)
    db.commit()  # the test's own setup mustn't be what holds the lock
    return project


def test_nothing_is_locked_while_files_download(db_session, monkeypatch, tmp_path):
    writable = []
    drive = _Drive([_File(f"f{i}", f"page_{i:04d}.jpg") for i in range(5)], on_download=lambda _: writable.append(_can_write_now(db_session)))
    project = _drive_project(db_session, monkeypatch, tmp_path, drive)

    outcome = ingest.ingest_drive_folder(db_session, project)

    assert len(outcome.new_scans) == 5
    assert writable == [True] * 5  # before the fix: all False -- the new notebook was written before the first download


def test_scans_are_written_in_batches_as_they_come(db_session, monkeypatch, tmp_path):
    monkeypatch.setattr(ingest, "WRITE_BATCH", 2)
    seen = []
    drive = _Drive([_File(f"f{i}", f"page_{i:04d}.jpg") for i in range(5)], on_download=lambda _: seen.append(_scans_seen_by_another_connection(db_session)))
    project = _drive_project(db_session, monkeypatch, tmp_path, drive)

    ingest.ingest_drive_folder(db_session, project)

    assert seen == [0, 0, 2, 2, 4]
    assert _scans_seen_by_another_connection(db_session) == 5


def test_a_file_another_ingest_recorded_meanwhile_is_not_recorded_twice(db_session, monkeypatch, tmp_path):
    def other_ingest_gets_it_first(file_id):
        other = sqlite3.connect(db_session.get_bind().url.database)
        notebook_id = other.execute("SELECT id FROM notebooks").fetchone()
        if notebook_id is None:
            other.execute("INSERT INTO notebooks (id, project_id, label, sort_key, layout) VALUES ('nb', ?, 'page', 'page', 'single')", (project.id,))
            notebook_id = ("nb",)
        other.execute(
            "INSERT INTO scans (id, notebook_id, filename, source_ref, file_hash, drive_file_id, is_spread, split_status, human_reviewed, rotation, discovered_at)"
            " VALUES ('other', ?, 'page_0001.jpg', '/x', 'other-hash', ?, 0, 'pending', 0, 0, '2026-12-21 00:00:00')",
            (notebook_id[0], file_id),
        )
        other.commit()
        other.close()

    drive = _Drive([_File("f1", "page_0001.jpg")], on_download=other_ingest_gets_it_first)
    project = _drive_project(db_session, monkeypatch, tmp_path, drive)

    outcome = ingest.ingest_drive_folder(db_session, project)

    assert outcome.new_scans == []
    assert db_session.query(Scan).filter_by(drive_file_id="f1").count() == 1


def test_a_download_cut_short_leaves_nothing_that_looks_finished(db_session, monkeypatch, tmp_path):
    class Breaks(_Drive):
        def download(self, file_id, dest):
            Path(dest).write_bytes(b"half a jp")
            raise ConnectionError("dropped")

    project = _drive_project(db_session, monkeypatch, tmp_path, Breaks([_File("f1", "page_0001.jpg")]))
    with pytest.raises(ConnectionError):
        ingest.ingest_drive_folder(db_session, project)
    assert [p.name for p in ingest.originals_folder(project.id).iterdir()] == ["f1_page_0001.jpg.part"]

    monkeypatch.setattr("app.services.drive_client.DriveClient", lambda user_id=None: _Drive([_File("f1", "page_0001.jpg")]))
    (scan,) = ingest.ingest_drive_folder(db_session, project).new_scans
    assert Path(scan.source_ref).read_bytes() == b"f1"  # downloaded again, whole


def test_a_drive_name_with_a_slash_stays_inside_the_originals_folder(db_session, monkeypatch, tmp_path):
    project = _drive_project(db_session, monkeypatch, tmp_path, _Drive([_File("f1", "../../evil/page.jpg")]))

    (scan,) = ingest.ingest_drive_folder(db_session, project).new_scans

    assert Path(scan.source_ref).parent == ingest.originals_folder(project.id)
    assert Path(scan.source_ref).name == "f1_.._.._evil_page.jpg"
    assert scan.filename == "../../evil/page.jpg"  # the Drive name, still what page order uses


def _single_page_original(path):
    Image.fromarray(np.full((800, 600), 230, dtype=np.uint8), mode="L").convert("RGB").save(path, "JPEG")


def test_nothing_is_locked_while_scans_are_scored_even_when_pages_get_renumbered(db_session, monkeypatch, tmp_path):
    project = Project(name="P", source_type="local", source_path_or_folder_id=str(tmp_path))
    db_session.add(project)
    db_session.flush()
    nb = Notebook(project_id=project.id, label="nb", sort_key="nb")
    db_session.add(nb)
    db_session.flush()
    # An existing page at the end; the new scans sort before it, so each
    # new single page renumbers the ones after it -- the case that used to
    # take the lock while the rest were scored.
    last = tmp_path / "z.jpg"
    _single_page_original(last)
    existing = Scan(notebook_id=nb.id, filename="z.jpg", source_ref=str(last), file_hash="z", split_score=0.1, split_status="auto")
    db_session.add(existing)
    db_session.flush()
    db_session.add(Page(scan_id=existing.id, notebook_id=nb.id, seq=0, crop=TEST_CROP, status="ready"))
    for i in range(4):
        path = tmp_path / f"a{i}.jpg"
        _single_page_original(path)
        db_session.add(Scan(notebook_id=nb.id, filename=f"a{i}.jpg", source_ref=str(path), file_hash=f"h{i}"))
    db_session.commit()
    monkeypatch.setattr(scans_router, "SCORE_WRITE_BATCH", 2)
    real_score = scans_router.score_split
    writable = []

    def score(image, rotation=0):
        writable.append(_can_write_now(db_session))
        result = real_score(image, rotation=rotation)
        result.is_spread_candidate = False
        return result

    monkeypatch.setattr(scans_router, "score_split", score)
    assert scans_router.score_pending_scans(db_session, nb.id) == 4

    assert writable == [True] * 4  # before the fix: [True, False, False, False]
    order = [s.filename for s in db_session.query(Scan).join(Page, Page.scan_id == Scan.id).order_by(Page.seq)]
    assert order == ["a0.jpg", "a1.jpg", "a2.jpg", "a3.jpg", "z.jpg"]


def test_a_scan_a_human_changed_while_it_was_scored_is_left_alone(db_session, monkeypatch, tmp_path):
    project = Project(name="P", source_type="local", source_path_or_folder_id=str(tmp_path))
    db_session.add(project)
    db_session.flush()
    nb = Notebook(project_id=project.id, label="nb", sort_key="nb")
    db_session.add(nb)
    db_session.flush()
    path = tmp_path / "a.jpg"
    _single_page_original(path)
    scan = Scan(notebook_id=nb.id, filename="a.jpg", source_ref=str(path), file_hash="h")
    db_session.add(scan)
    db_session.commit()
    real_score = scans_router.score_split

    def score_while_a_human_turns_it(image, rotation=0):
        other = sqlite3.connect(db_session.get_bind().url.database)
        other.execute("UPDATE scans SET rotation = 90, human_reviewed = 1 WHERE id = ?", (scan.id,))
        other.commit()
        other.close()
        return real_score(image, rotation=rotation)

    monkeypatch.setattr(scans_router, "score_split", score_while_a_human_turns_it)
    assert scans_router.score_pending_scans(db_session, nb.id) == 0

    db_session.refresh(scan)
    assert (scan.rotation, scan.split_score) == (90, None)
    assert db_session.query(Page).count() == 0
