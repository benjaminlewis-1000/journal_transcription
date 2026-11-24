import os
import time

from PIL import Image

from app.models import Notebook, Project, Scan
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
