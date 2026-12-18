from pathlib import Path

from app.config import Settings
from app.models import Notebook, NotebookPage, Page, Project, Scan
from app.services.ingest import ingest_drive_folder
from tests.conftest import TEST_CROP


class _FakeDriveFile:
    def __init__(self, id, name, modified_time="t1"):
        self.id = id
        self.name = name
        self.modified_time = modified_time


class _FakeDriveFolder:
    def __init__(self, id, name):
        self.id = id
        self.name = name


class _FakeDriveClient:
    """`tree` maps folder_id -> {"files": [...], "folders": [...]} --
    enough to simulate Drive's hierarchy without a real API call.
    """

    def __init__(self, tree):
        self.tree = tree
        self.downloaded: list[str] = []

    def list_files(self, folder_id):
        return self.tree.get(folder_id, {}).get("files", [])

    def list_folders(self, folder_id):
        return self.tree.get(folder_id, {}).get("folders", [])

    def download(self, file_id, dest_path):
        # Unique content per file id so hash-based dedup can't collide
        # two genuinely different scans with each other.
        Path(dest_path).write_bytes(file_id.encode())
        self.downloaded.append(file_id)


def _patch_drive(monkeypatch, tree, tmp_path):
    monkeypatch.setattr("app.services.drive_client.DriveClient", lambda user_id=None: _FakeDriveClient(tree))
    monkeypatch.setattr("app.config._base_settings", lambda: Settings(journal_data_dir=str(tmp_path)))


def _make_project(db, grouping_rule="prefix"):
    project = Project(name="Mission", source_type="drive", source_path_or_folder_id="root", grouping_rule=grouping_rule)
    db.add(project)
    db.flush()
    return project


def test_files_directly_in_the_root_folder_still_work(db_session, monkeypatch, tmp_path):
    tree = {
        "root": {
            "files": [_FakeDriveFile("f1", "page_0001.jpg"), _FakeDriveFile("f2", "page_0002.jpg")],
            "folders": [],
        }
    }
    _patch_drive(monkeypatch, tree, tmp_path)
    project = _make_project(db_session)

    outcome = ingest_drive_folder(db_session, project)
    scans = outcome.new_scans

    assert len(scans) == 2
    assert db_session.query(Notebook).filter_by(project_id=project.id).count() == 1


def test_recurses_into_subfolders_instead_of_finding_nothing(db_session, monkeypatch, tmp_path):
    """The actual bug: a Drive folder organized as one subfolder per
    journal, with no files directly in the configured root, used to
    silently ingest 0 scans -- list_files only ever listed the root's
    immediate children (the subfolders themselves, which have no image
    extension and so were always filtered out), never descending into
    them.
    """
    tree = {
        "root": {"files": [], "folders": [_FakeDriveFolder("j1", "Journal 1"), _FakeDriveFolder("j2", "Journal 2")]},
        "j1": {"files": [_FakeDriveFile("a1", "first0001.jpg"), _FakeDriveFile("a2", "first0002.jpg")], "folders": []},
        "j2": {"files": [_FakeDriveFile("b1", "second0001.jpg")], "folders": []},
    }
    _patch_drive(monkeypatch, tree, tmp_path)
    project = _make_project(db_session, grouping_rule="subfolder")

    outcome = ingest_drive_folder(db_session, project)
    scans = outcome.new_scans

    assert len(scans) == 3
    notebooks = {n.label: n for n in db_session.query(Notebook).filter_by(project_id=project.id).all()}
    assert set(notebooks) == {"Journal 1", "Journal 2"}
    assert notebooks["Journal 1"].id in {s.notebook_id for s in scans if s.filename.startswith("first")}
    assert notebooks["Journal 2"].id in {s.notebook_id for s in scans if s.filename.startswith("second")}


def test_grouping_rule_subfolder_uses_the_containing_folder_as_the_notebook_label(db_session, monkeypatch, tmp_path):
    tree = {
        "root": {"files": [], "folders": [_FakeDriveFolder("j1", "Journal 1")]},
        "j1": {"files": [_FakeDriveFile("a1", "fourth_0001.jpg")], "folders": []},
    }
    _patch_drive(monkeypatch, tree, tmp_path)
    project = _make_project(db_session, grouping_rule="subfolder")

    ingest_drive_folder(db_session, project)

    notebook = db_session.query(Notebook).filter_by(project_id=project.id).one()
    assert notebook.label == "Journal 1"  # not "fourth" (what prefix grouping would have produced)


def test_grouping_rule_prefix_still_groups_by_filename_even_inside_subfolders(db_session, monkeypatch, tmp_path):
    tree = {
        "root": {"files": [], "folders": [_FakeDriveFolder("j1", "Journal 1")]},
        "j1": {"files": [_FakeDriveFile("a1", "fourth_0001.jpg")], "folders": []},
    }
    _patch_drive(monkeypatch, tree, tmp_path)
    project = _make_project(db_session, grouping_rule="prefix")  # not "subfolder"

    ingest_drive_folder(db_session, project)

    notebook = db_session.query(Notebook).filter_by(project_id=project.id).one()
    assert notebook.label == "fourth"


def test_recursion_goes_more_than_one_level_deep(db_session, monkeypatch, tmp_path):
    tree = {
        "root": {"files": [], "folders": [_FakeDriveFolder("j1", "Journal 1")]},
        "j1": {"files": [], "folders": [_FakeDriveFolder("j1a", "Part A")]},
        "j1a": {"files": [_FakeDriveFile("a1", "page0001.jpg")], "folders": []},
    }
    _patch_drive(monkeypatch, tree, tmp_path)
    project = _make_project(db_session, grouping_rule="subfolder")

    outcome = ingest_drive_folder(db_session, project)
    scans = outcome.new_scans

    assert len(scans) == 1
    notebook = db_session.query(Notebook).filter_by(project_id=project.id).one()
    assert notebook.label == "Part A"  # the file's immediate containing folder, not the root-level "Journal 1"


def test_a_file_directly_in_the_root_falls_back_to_prefix_grouping_in_subfolder_mode(db_session, monkeypatch, tmp_path):
    """A file with no containing subfolder has nothing to group by in
    "subfolder" mode -- it should still land somewhere sensible (the
    filename-prefix rule) rather than erroring or being dropped.
    """
    tree = {
        "root": {"files": [_FakeDriveFile("a1", "loose_0001.jpg")], "folders": [_FakeDriveFolder("j1", "Journal 1")]},
        "j1": {"files": [_FakeDriveFile("b1", "first0001.jpg")], "folders": []},
    }
    _patch_drive(monkeypatch, tree, tmp_path)
    project = _make_project(db_session, grouping_rule="subfolder")

    ingest_drive_folder(db_session, project)

    notebooks = {n.label for n in db_session.query(Notebook).filter_by(project_id=project.id).all()}
    assert notebooks == {"Journal 1", "loose"}


def test_an_entirely_flat_drive_source_becomes_one_notebook_not_one_per_file(db_session, monkeypatch, tmp_path):
    """The actual bug: with "subfolder" grouping and files sitting
    directly in the root with no separator before their scan counter
    (e.g. "sixth0001.jpg", "sixth0002.jpg", ...), filename-prefix
    grouping (the loose-file fallback) put every single file in its own
    notebook. An entirely flat source has nothing to group by subfolder
    at all -- it should be one notebook for the whole project instead.
    """
    tree = {
        "root": {
            "files": [_FakeDriveFile("a1", "sixth0001.jpg"), _FakeDriveFile("a2", "sixth0002.jpg"), _FakeDriveFile("a3", "sixth0003.jpg")],
            "folders": [],
        }
    }
    _patch_drive(monkeypatch, tree, tmp_path)
    project = _make_project(db_session, grouping_rule="subfolder")

    outcome = ingest_drive_folder(db_session, project)

    assert len(outcome.new_scans) == 3
    notebooks = db_session.query(Notebook).filter_by(project_id=project.id).all()
    assert len(notebooks) == 1
    assert notebooks[0].label == project.name
    assert {s.notebook_id for s in outcome.new_scans} == {notebooks[0].id}


def test_a_stray_loose_file_among_subfoldered_content_still_falls_back_to_prefix(db_session, monkeypatch, tmp_path):
    """Not the flat-source case above -- real subfolders exist
    elsewhere in this source, so a loose file at the root is the
    exception, not the rule, and keeps grouping by filename prefix.
    """
    tree = {
        "root": {"files": [_FakeDriveFile("a1", "loose_0001.jpg")], "folders": [_FakeDriveFolder("j1", "Journal 1")]},
        "j1": {"files": [_FakeDriveFile("b1", "first0001.jpg")], "folders": []},
    }
    _patch_drive(monkeypatch, tree, tmp_path)
    project = _make_project(db_session, grouping_rule="subfolder")

    ingest_drive_folder(db_session, project)

    notebooks = {n.label for n in db_session.query(Notebook).filter_by(project_id=project.id).all()}
    assert notebooks == {"Journal 1", "loose"}


def test_folder_entries_themselves_are_never_mistaken_for_scans(db_session, monkeypatch, tmp_path):
    """list_files has no mimeType filter, so a folder could in principle
    show up in its own listing too -- confirms that path still can't
    produce a bogus Scan row for it.
    """
    tree = {
        "root": {"files": [_FakeDriveFolder("j1", "Journal 1")], "folders": [_FakeDriveFolder("j1", "Journal 1")]},
        "j1": {"files": [_FakeDriveFile("a1", "page0001.jpg")], "folders": []},
    }
    _patch_drive(monkeypatch, tree, tmp_path)
    project = _make_project(db_session, grouping_rule="subfolder")

    outcome = ingest_drive_folder(db_session, project)
    scans = outcome.new_scans

    assert [s.filename for s in scans] == ["page0001.jpg"]
    assert db_session.query(Scan).count() == 1


def test_unchanged_drive_file_is_a_no_op_on_rescan(db_session, monkeypatch, tmp_path):
    tree = {"root": {"files": [_FakeDriveFile("a1", "page_0001.jpg", modified_time="t1")], "folders": []}}
    _patch_drive(monkeypatch, tree, tmp_path)
    project = _make_project(db_session)

    first = ingest_drive_folder(db_session, project)
    second = ingest_drive_folder(db_session, project)

    assert len(first.new_scans) == 1
    assert second.new_scans == []
    assert second.changed_files == []
    assert db_session.query(Scan).count() == 1


def test_drive_file_edited_since_last_ingest_is_flagged_not_duplicated(db_session, monkeypatch, tmp_path):
    """A later rescan sees a new modifiedTime for a file we've already
    ingested -- that's an edit in Drive since we last saw it. It must be
    surfaced as a warning, never silently re-ingested as a second scan
    and never overwriting the file the existing Page/transcription was
    built from.
    """
    tree = {"root": {"files": [_FakeDriveFile("a1", "page_0001.jpg", modified_time="t1")], "folders": []}}
    _patch_drive(monkeypatch, tree, tmp_path)
    project = _make_project(db_session)

    first = ingest_drive_folder(db_session, project)
    scan = first.new_scans[0]
    original_hash = scan.file_hash

    tree["root"]["files"][0].modified_time = "t2"  # edited in Drive
    second = ingest_drive_folder(db_session, project)

    assert second.new_scans == []  # not a new/duplicate scan
    assert second.changed_files == ["page_0001.jpg"]
    assert db_session.query(Scan).count() == 1  # still just the one scan row
    db_session.refresh(scan)
    assert scan.file_hash == original_hash  # existing scan/page untouched
    assert scan.content_changed_at is not None
    assert Path(str(scan.source_ref) + ".pending").exists()  # new bytes staged, not swapped in


def test_a_second_rescan_while_still_pending_does_not_re_flag(db_session, monkeypatch, tmp_path):
    tree = {"root": {"files": [_FakeDriveFile("a1", "page_0001.jpg", modified_time="t1")], "folders": []}}
    _patch_drive(monkeypatch, tree, tmp_path)
    project = _make_project(db_session)

    ingest_drive_folder(db_session, project)
    tree["root"]["files"][0].modified_time = "t2"
    ingest_drive_folder(db_session, project)

    third = ingest_drive_folder(db_session, project)
    assert third.changed_files == []  # already pending -- don't pile up duplicate warnings


def test_a_second_project_pointed_at_an_already_ingested_file_gets_a_pointer_not_a_duplicate(db_session, monkeypatch, tmp_path):
    """The actual bug (confirmed live, 2026-12-14): a second project
    pointed at a Drive folder another project had already ingested saw
    every file as "already ingested" (via the global drive_file_id
    lookup) and silently skipped all of them, reporting "0 new scans"
    with no explanation and no way for the second project to ever see
    those pages. Fixed by pointing the second project's notebook at the
    first project's already-created Scan/Page via NotebookPage instead
    of creating a duplicate Scan (and, if already transcribed, a
    duplicate paid transcription call) -- see
    app/services/notebook_pages.py.
    """
    tree = {"root": {"files": [_FakeDriveFile("a1", "page_0001.jpg")], "folders": []}}
    _patch_drive(monkeypatch, tree, tmp_path)
    project_a = _make_project(db_session)
    project_b = _make_project(db_session)

    outcome_a = ingest_drive_folder(db_session, project_a)
    assert len(outcome_a.new_scans) == 1
    scan = outcome_a.new_scans[0]
    notebook_a = db_session.get(Notebook, scan.notebook_id)
    page = Page(scan_id=scan.id, notebook_id=notebook_a.id, seq=0, side="single", crop=TEST_CROP, status="transcribed")
    db_session.add(page)
    db_session.commit()

    outcome_b = ingest_drive_folder(db_session, project_b)

    assert outcome_b.new_scans == []  # no duplicate Scan created
    assert db_session.query(Scan).count() == 1  # still just the one scan, period
    notebook_b = db_session.query(Notebook).filter_by(project_id=project_b.id).one()
    pointer = db_session.query(NotebookPage).filter_by(notebook_id=notebook_b.id, page_id=page.id).one()
    assert pointer.seq == 0


def test_the_pointer_is_not_duplicated_on_a_later_rescan(db_session, monkeypatch, tmp_path):
    tree = {"root": {"files": [_FakeDriveFile("a1", "page_0001.jpg")], "folders": []}}
    _patch_drive(monkeypatch, tree, tmp_path)
    project_a = _make_project(db_session)
    project_b = _make_project(db_session)

    outcome_a = ingest_drive_folder(db_session, project_a)
    scan = outcome_a.new_scans[0]
    page = Page(scan_id=scan.id, notebook_id=scan.notebook_id, seq=0, side="single", crop=TEST_CROP, status="ready")
    db_session.add(page)
    db_session.commit()

    ingest_drive_folder(db_session, project_b)
    ingest_drive_folder(db_session, project_b)  # a second rescan

    notebook_b = db_session.query(Notebook).filter_by(project_id=project_b.id).one()
    assert db_session.query(NotebookPage).filter_by(notebook_id=notebook_b.id, page_id=page.id).count() == 1


def test_a_second_project_gets_nothing_to_point_at_yet_if_the_scan_has_no_pages(db_session, monkeypatch, tmp_path):
    """The source scan hasn't been through Split Review yet (no Page(s)
    exist for it) -- nothing to point at this tick; picked up on a
    later one once it has, same as any other in-progress ingest.
    """
    tree = {"root": {"files": [_FakeDriveFile("a1", "page_0001.jpg")], "folders": []}}
    _patch_drive(monkeypatch, tree, tmp_path)
    project_a = _make_project(db_session)
    project_b = _make_project(db_session)

    ingest_drive_folder(db_session, project_a)  # creates the Scan, no Page yet
    outcome_b = ingest_drive_folder(db_session, project_b)

    assert outcome_b.new_scans == []
    notebook_b = db_session.query(Notebook).filter_by(project_id=project_b.id).one()
    assert db_session.query(NotebookPage).filter_by(notebook_id=notebook_b.id).count() == 0
