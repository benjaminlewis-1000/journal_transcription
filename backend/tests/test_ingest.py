import os
import shutil
import time
from pathlib import Path

import pytest
from PIL import Image

from app.models import Notebook, Project, Scan
from app.services import ingest, originals_check
from app.services.ingest import ingest_local_folder


def _make_image(path, color=200):
    Image.new("L", (100, 140), color=color).save(path)
    old = time.time() - 60  # older than STABLE_SECONDS, so it's not skipped as half-written
    os.utime(path, (old, old))


def test_ingest_local_folder_groups_by_prefix_and_sets_seq(tmp_path, db_session):
    # Distinct pixel content per file: identical bytes would hash the same
    # and get deduped as if they were the same rescanned page.
    _make_image(tmp_path / "journal03_0002.jpg", color=100)
    _make_image(tmp_path / "journal03_0001.jpg", color=200)  # out of filesystem order; natural sort should fix it

    project = Project(name="Mission", source_type="local", source_path_or_folder_id=str(tmp_path), grouping_rule="prefix")
    db_session.add(project)
    db_session.flush()

    scans = ingest_local_folder(db_session, project).new_scans

    assert [s.filename for s in scans] == ["journal03_0001.jpg", "journal03_0002.jpg"]
    notebook = db_session.query(Notebook).filter_by(project_id=project.id).one()
    assert notebook.label == "journal03"
    assert all(s.notebook_id == notebook.id for s in scans)


def test_ingest_skips_half_written_scans(tmp_path, db_session):
    fresh = tmp_path / "journal03_0001.jpg"
    Image.new("L", (100, 140)).save(fresh)  # mtime is "now" -- not stable yet

    project = Project(name="Mission", source_type="local", source_path_or_folder_id=str(tmp_path), grouping_rule="prefix")
    db_session.add(project)
    db_session.flush()

    scans = ingest_local_folder(db_session, project).new_scans
    assert scans == []


def test_ingest_dedupes_identical_rescans_by_hash(tmp_path, db_session):
    _make_image(tmp_path / "journal03_0001.jpg", color=180)

    project = Project(name="Mission", source_type="local", source_path_or_folder_id=str(tmp_path), grouping_rule="prefix")
    db_session.add(project)
    db_session.flush()

    first = ingest_local_folder(db_session, project).new_scans
    assert len(first) == 1

    # Re-saving the identical bytes under the same name should not create a second scan row.
    second = ingest_local_folder(db_session, project).new_scans
    assert second == []
    assert db_session.query(Scan).count() == 1


# --- reading a file again only when its size or time changed (audit #16) ----


@pytest.fixture
def reads(monkeypatch):
    """The files ingest reads in full (hashes), by name."""
    names = []
    real = ingest.sha256_file
    monkeypatch.setattr(ingest, "sha256_file", lambda path: names.append(Path(path).name) or real(path))
    monkeypatch.setattr(ingest, "_KNOWN_DUPLICATES", {})  # as a fresh process has it
    return names


def _local_project(db, folder):
    project = Project(name="Mission", source_type="local", source_path_or_folder_id=str(folder), grouping_rule="prefix")
    db.add(project)
    db.flush()
    return project


def _keep_time(path, stat):
    os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns))


def test_a_file_that_hasnt_changed_isnt_read_again(tmp_path, db_session, reads):
    _make_image(tmp_path / "journal03_0001.jpg", color=100)
    _make_image(tmp_path / "journal03_0002.jpg", color=150)
    project = _local_project(db_session, tmp_path)
    assert len(ingest_local_folder(db_session, project).new_scans) == 2
    assert sorted(reads) == ["journal03_0001.jpg", "journal03_0002.jpg"]

    reads.clear()
    outcome = ingest_local_folder(db_session, project)

    assert reads == [] and outcome.new_scans == [] and outcome.changed_files == []


def test_a_file_changed_in_place_is_read_again_and_flagged_once(tmp_path, db_session, reads):
    path = tmp_path / "journal03_0001.jpg"
    _make_image(path, color=100)
    project = _local_project(db_session, tmp_path)
    [scan] = ingest_local_folder(db_session, project).new_scans
    before = scan.file_hash

    _make_image(path, color=30)
    reads.clear()
    outcome = ingest_local_folder(db_session, project)

    assert reads == ["journal03_0001.jpg"] and outcome.changed_files == ["journal03_0001.jpg"]
    db_session.refresh(scan)
    assert scan.file_hash != before and scan.content_changed_at is not None
    reads.clear()
    assert ingest_local_folder(db_session, project).changed_files == [] and reads == []


def test_a_touched_file_with_the_same_bytes_is_read_once_and_not_flagged(tmp_path, db_session, reads):
    path = tmp_path / "journal03_0001.jpg"
    _make_image(path, color=100)
    project = _local_project(db_session, tmp_path)
    [scan] = ingest_local_folder(db_session, project).new_scans

    earlier = time.time() - 3600
    os.utime(path, (earlier, earlier))  # same size, same bytes, another time
    reads.clear()
    outcome = ingest_local_folder(db_session, project)

    assert reads == ["journal03_0001.jpg"] and outcome.changed_files == []
    db_session.refresh(scan)
    assert scan.content_changed_at is None and scan.source_mtime_ns == path.stat().st_mtime_ns
    reads.clear()
    ingest_local_folder(db_session, project)
    assert reads == []


def test_a_change_that_keeps_the_time_but_not_the_size_is_read(tmp_path, db_session, reads):
    path = tmp_path / "journal03_0001.jpg"
    _make_image(path, color=100)
    project = _local_project(db_session, tmp_path)
    ingest_local_folder(db_session, project)
    stat = path.stat()

    Image.new("L", (300, 400), color=100).save(path)  # bigger
    _keep_time(path, stat)
    reads.clear()
    outcome = ingest_local_folder(db_session, project)

    assert reads == ["journal03_0001.jpg"] and outcome.changed_files == ["journal03_0001.jpg"]


def test_scans_ingested_before_sizes_and_times_were_noted_are_read_once(tmp_path, db_session, reads):
    _make_image(tmp_path / "journal03_0001.jpg", color=100)
    project = _local_project(db_session, tmp_path)
    [scan] = ingest_local_folder(db_session, project).new_scans
    scan.source_size = scan.source_mtime_ns = None  # as the migration leaves them
    db_session.commit()

    reads.clear()
    outcome = ingest_local_folder(db_session, project)

    assert reads == ["journal03_0001.jpg"] and outcome.changed_files == []  # checked against its hash, not flagged
    db_session.refresh(scan)
    assert scan.source_size == (tmp_path / "journal03_0001.jpg").stat().st_size
    reads.clear()
    ingest_local_folder(db_session, project)
    assert reads == []


def test_a_copy_of_another_scan_isnt_read_every_time(tmp_path, db_session, reads):
    original, copy = tmp_path / "journal03_0001.jpg", tmp_path / "journal03_0002.jpg"
    _make_image(original, color=100)
    shutil.copy2(original, copy)  # the same bytes under another name
    project = _local_project(db_session, tmp_path)
    ingest_local_folder(db_session, project)
    ingest_local_folder(db_session, project)
    assert db_session.query(Scan).count() == 1

    reads.clear()
    ingest_local_folder(db_session, project)
    assert reads == []

    _make_image(copy, color=60)  # no longer a copy
    outcome = ingest_local_folder(db_session, project)
    assert reads == ["journal03_0002.jpg"] and [s.filename for s in outcome.new_scans] == ["journal03_0002.jpg"]


def test_a_copy_is_ingested_once_the_scan_it_copies_is_gone(tmp_path, db_session, reads):
    original, copy = tmp_path / "journal03_0001.jpg", tmp_path / "journal03_0002.jpg"
    _make_image(original, color=100)
    shutil.copy2(original, copy)
    project = _local_project(db_session, tmp_path)
    ingest_local_folder(db_session, project)
    ingest_local_folder(db_session, project)  # the copy is known now
    db_session.delete(db_session.query(Scan).filter_by(filename="journal03_0001.jpg").one())
    db_session.commit()
    original.unlink()

    reads.clear()
    outcome = ingest_local_folder(db_session, project)

    assert [s.filename for s in outcome.new_scans] == ["journal03_0002.jpg"]
    assert reads == []  # its hash was already known


def test_a_change_that_keeps_size_and_time_is_caught_by_the_originals_check(tmp_path, db_session, reads):
    path = tmp_path / "journal03_0001.jpg"
    _make_image(path, color=100)
    project = _local_project(db_session, tmp_path)
    [scan] = ingest_local_folder(db_session, project).new_scans
    stat = path.stat()

    data = bytearray(path.read_bytes())
    data[len(data) // 2] ^= 0xFF  # one byte different, same size
    path.write_bytes(bytes(data))
    _keep_time(path, stat)
    reads.clear()
    outcome = ingest_local_folder(db_session, project)
    assert reads == [] and outcome.changed_files == []  # ingest can't tell: the size and time are the same

    originals_check.check_originals(db_session, full=True, hash_budget_seconds=None, repair=False)
    db_session.refresh(scan)
    assert scan.original_problem == "changed"  # the daily re-hash still finds it


def test_a_size_and_time_arent_noted_for_bytes_that_changed_meanwhile(tmp_path, db_session):
    _make_image(tmp_path / "journal03_0001.jpg", color=100)
    project = _local_project(db_session, tmp_path)
    [scan] = ingest_local_folder(db_session, project).new_scans
    noted = (scan.source_size, scan.source_mtime_ns)

    writer = ingest._Writer(db_session, project)
    writer.add(ingest._SeenScan(scan.id, "what-it-hashed-to-before-it-changed", 1, 2))
    writer.write()

    db_session.refresh(scan)
    assert (scan.source_size, scan.source_mtime_ns) == noted
