from datetime import date

import pytest
from sqlalchemy import event, text

from app.db import Base
from app.services.ocr_align import pack_word
from app.models import (
    ActivitySession,
    Batch,
    DateMarker,
    Entry,
    EntryPage,
    IngestRun,
    Mention,
    Notebook,
    NotebookPage,
    OcrRun,
    Page,
    PagePicture,
    PageText,
    Person,
    Project,
    ProjectMember,
    Run,
    Scan,
    Span,
)
from tests.conftest import TEST_CROP, auth_headers


@pytest.fixture()
def db_session(db_session):
    """Foreign keys enforced, as on every live connection (app/db.py)."""
    engine = db_session.get_bind()
    event.listen(engine, "connect", lambda dbapi_connection, _: dbapi_connection.execute("PRAGMA foreign_keys=ON"))
    engine.dispose()
    assert db_session.execute(text("PRAGMA foreign_keys")).scalar() == 1
    return db_session


def _create_project(client, headers, **overrides):
    body = {"name": "Mine", "source_type": "local", "source_path_or_folder_id": "/a", "languages": ["en"]}
    body.update(overrides)
    return client.post("/projects", json=body, headers=headers).json()


def test_owning_admin_can_edit_a_project(client, db_session):
    headers = auth_headers("root", "journal-admins")
    project = _create_project(client, headers)

    resp = client.patch(
        f"/projects/{project['id']}",
        json={"name": "Renamed", "source_path_or_folder_id": "folder-xyz"},
        headers=headers,
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["name"] == "Renamed"
    assert body["source_path_or_folder_id"] == "folder-xyz"
    assert body["source_type"] == "local"  # untouched field stays as-is


def test_a_different_admin_cannot_edit_a_project_they_do_not_own(client, db_session):
    headers = auth_headers("root", "journal-admins")
    project = _create_project(client, headers)

    resp = client.patch(
        f"/projects/{project['id']}",
        json={"name": "Hijacked"},
        headers=auth_headers("someone-else", "journal-admins"),
    )
    assert resp.status_code == 403


def test_edit_404s_for_an_unknown_project(client, db_session):
    resp = client.patch("/projects/not-a-real-id", json={"name": "x"}, headers=auth_headers("root", "journal-admins"))
    assert resp.status_code == 404


def test_delete_requires_confirm_name_to_match_exactly(client, db_session):
    headers = auth_headers("root", "journal-admins")
    project = _create_project(client, headers, name="Brazil Mission")

    wrong = client.delete(f"/projects/{project['id']}?confirm_name=wrong", headers=headers)
    assert wrong.status_code == 400

    right = client.delete(f"/projects/{project['id']}?confirm_name=Brazil+Mission", headers=headers)
    assert right.status_code == 200
    assert db_session.get(Project, project["id"]) is None


def test_a_different_admin_cannot_delete_a_project_they_do_not_own(client, db_session):
    headers = auth_headers("root", "journal-admins")
    project = _create_project(client, headers, name="Mine")

    resp = client.delete(
        f"/projects/{project['id']}?confirm_name=Mine",
        headers=auth_headers("someone-else", "journal-admins"),
    )
    assert resp.status_code == 403
    assert db_session.get(Project, project["id"]) is not None


def _tables_under_a_project() -> set[str]:
    """Every table whose rows belong to some project: it points at
    projects, or at a table that does, and so on. A new one fails the test
    below until the test puts a row in it and delete_project deletes it."""
    under = {"projects"}
    grew = True
    while grew:
        grew = False
        for table in Base.metadata.sorted_tables:
            if table.name not in under and any(fk.column.table.name in under for fk in table.foreign_keys):
                under.add(table.name)
                grew = True
    return under


def _counts(db, tables):
    return {t: db.execute(text(f'SELECT count(*) FROM "{t}"')).scalar() for t in sorted(tables)}


def _one_of_everything(db, project_id, label):
    """A notebook, scan and page in the project, and a row in every table
    under them."""
    notebook = Notebook(project_id=project_id, label=label, sort_key=label)
    db.add(notebook)
    db.flush()
    scan = Scan(notebook_id=notebook.id, filename=f"{label}.jpg", source_ref=f"/x/{label}.jpg", file_hash=label)
    db.add(scan)
    db.flush()
    page = Page(scan_id=scan.id, notebook_id=notebook.id, seq=0, crop=TEST_CROP, status="reviewed")
    db.add(page)
    db.flush()
    batch = Batch(project_id=project_id, model="claude-sonnet-5-5", status="collected")
    db.add(batch)
    db.flush()
    run = Run(page_id=page.id, batch_id=batch.id, engine="batch", model="claude-sonnet-5-5", raw_json={"lines": []})
    ocr_run = OcrRun(page_id=page.id, engine="google_vision", raw_json={})
    entry = Entry(notebook_id=notebook.id, date=None, date_source="inferred", text="hello")
    person = Person(project_id=project_id, canonical_name="Grandpa")
    db.add_all([run, ocr_run, entry, person])
    db.flush()
    ocr_run.words = [pack_word("hello", {}, 0.9)]
    member_user_id = db.query(ProjectMember).filter_by(project_id=project_id).first().user_id
    db.add_all([
        Span(run_id=run.id, line=1, text="x", alts=[], reason="unclear", source="model"),
        PageText(page_id=page.id, run_id=run.id, text="hello"),
        PagePicture(page_id=page.id, x0=1, y0=1, x1=5, y1=5),
        DateMarker(page_id=page.id, line_n=1, date=date(2010, 3, 1)),
        EntryPage(entry_id=entry.id, page_id=page.id, order=0),
        Mention(person_id=person.id, entry_id=entry.id, page_id=page.id, surface_form="Grandpa"),
        ActivitySession(user_id=member_user_id, project_id=project_id),
        IngestRun(project_id=project_id),
    ])
    db.commit()
    return notebook, page


def test_deleting_a_project_deletes_its_rows_in_every_table_and_nothing_else(client, db_session):
    """With foreign keys on, as live. Before 2026-12-23 this failed live:
    date markers were never deleted, and the scans were still there when
    their notebooks went (an ORM delete waiting for a flush)."""
    headers = auth_headers("root", "journal-admins")
    kept = _create_project(client, headers, name="Kept")
    _, kept_page = _one_of_everything(db_session, kept["id"], "kept")
    tables = _tables_under_a_project()
    before = _counts(db_session, tables)

    doomed = _create_project(client, headers, name="Everything")
    doomed_notebook, _ = _one_of_everything(db_session, doomed["id"], "doomed")
    # It also shows a page the other project owns.
    db_session.add(NotebookPage(notebook_id=doomed_notebook.id, page_id=kept_page.id, seq=1))
    db_session.commit()
    filled = _counts(db_session, tables)
    assert [t for t in sorted(tables) if filled[t] <= before[t]] == []  # a row in every table

    resp = client.delete(f"/projects/{doomed['id']}?confirm_name=Everything", headers=headers)

    assert resp.status_code == 200, resp.text
    db_session.expire_all()
    assert _counts(db_session, tables) == before
    assert db_session.execute(text("PRAGMA foreign_key_check")).fetchall() == []
    assert db_session.get(Project, kept["id"]) is not None


def test_every_table_under_a_project_is_found():
    """The search above isn't missing the tables it was written for."""
    assert _tables_under_a_project() >= {
        "projects", "notebooks", "scans", "pages", "runs", "spans", "page_text", "ocr_runs", "entries",
        "entry_pages", "people", "mentions", "batches", "project_members", "activity_sessions",
        "ingest_runs", "notebook_pages", "page_pictures", "date_markers",
    }


def _drive_project_with_originals(client, db_session, tmp_path, monkeypatch, headers, name, files):
    """A project whose scans' originals sit in its own originals folder, as
    Drive ingest leaves them."""
    from app.config import Settings
    from app.services.ingest import originals_folder

    monkeypatch.setattr("app.config._base_settings", lambda: Settings(journal_data_dir=str(tmp_path)))
    project = _create_project(client, headers, name=name)
    notebook = Notebook(project_id=project["id"], label="nb", sort_key="nb")
    db_session.add(notebook)
    db_session.flush()
    folder = originals_folder(project["id"])
    folder.mkdir(parents=True)
    scans = []
    for i, filename in enumerate(files):
        (folder / filename).write_bytes(b"original")
        scan = Scan(notebook_id=notebook.id, filename=filename, source_ref=str(folder / filename), file_hash=f"{name}{i}")
        db_session.add(scan)
        scans.append(scan)
    db_session.commit()
    return project, notebook, folder, scans


def test_deleting_a_project_removes_its_downloaded_originals(client, db_session, tmp_path, monkeypatch):
    headers = auth_headers("root", "journal-admins")
    project, _, folder, _ = _drive_project_with_originals(client, db_session, tmp_path, monkeypatch, headers, "Gone", ["a.jpg", "b.jpg"])
    (folder / "b.jpg.pending").write_bytes(b"staged edit")
    survivor, _, survivor_folder, _ = _drive_project_with_originals(client, db_session, tmp_path, monkeypatch, headers, "Kept", ["a.jpg"])

    resp = client.delete(f"/projects/{project['id']}?confirm_name=Gone", headers=headers)
    assert resp.status_code == 200

    assert not folder.exists()
    assert (survivor_folder / "a.jpg").exists()  # another project's folder is never touched


def test_an_original_a_remaining_project_still_uses_is_kept(client, db_session, tmp_path, monkeypatch):
    """The later project pointed at one of this project's pages, so the
    deletion handed that page and its scan over -- and the scan still
    points at its original in the deleted project's folder."""
    from app.models import NotebookPage

    headers = auth_headers("root", "journal-admins")
    project, notebook, folder, scans = _drive_project_with_originals(client, db_session, tmp_path, monkeypatch, headers, "First", ["shared.jpg", "own.jpg"])
    shared_page = Page(scan_id=scans[0].id, notebook_id=notebook.id, seq=0, crop=TEST_CROP, status="reviewed")
    own_page = Page(scan_id=scans[1].id, notebook_id=notebook.id, seq=1, crop=TEST_CROP, status="reviewed")
    db_session.add_all([shared_page, own_page])
    later = _create_project(client, headers, name="Later")
    later_notebook = Notebook(project_id=later["id"], label="nb", sort_key="nb")
    db_session.add(later_notebook)
    db_session.flush()
    db_session.add(NotebookPage(notebook_id=later_notebook.id, page_id=shared_page.id, seq=0))
    db_session.commit()
    (folder / "shared.jpg.pending").write_bytes(b"a staged Drive edit of the shared original")

    resp = client.delete(f"/projects/{project['id']}?confirm_name=First", headers=headers)
    assert resp.status_code == 200

    assert (folder / "shared.jpg").exists()
    assert (folder / "shared.jpg.pending").exists()  # stays with its original
    assert not (folder / "own.jpg").exists()
    db_session.expire_all()
    assert db_session.get(Scan, scans[0].id).source_ref == str(folder / "shared.jpg")


def test_a_local_folder_projects_own_files_are_never_deleted(client, db_session, tmp_path, monkeypatch):
    from app.config import Settings

    monkeypatch.setattr("app.config._base_settings", lambda: Settings(journal_data_dir=str(tmp_path / "data")))
    headers = auth_headers("root", "journal-admins")
    source = tmp_path / "my_scans"
    source.mkdir()
    (source / "p1.jpg").write_bytes(b"mine")
    project = _create_project(client, headers, name="Local", source_path_or_folder_id=str(source))
    notebook = Notebook(project_id=project["id"], label="nb", sort_key="nb")
    db_session.add(notebook)
    db_session.flush()
    db_session.add(Scan(notebook_id=notebook.id, filename="p1.jpg", source_ref=str(source / "p1.jpg"), file_hash="loc"))
    db_session.commit()

    assert client.delete(f"/projects/{project['id']}?confirm_name=Local", headers=headers).status_code == 200
    assert (source / "p1.jpg").read_bytes() == b"mine"


def test_prune_clears_folders_of_projects_already_gone(client, db_session, tmp_path, monkeypatch):
    from app.services.ingest import originals_folder
    from app.services.project_delete import prune_originals

    headers = auth_headers("root", "journal-admins")
    live, _, live_folder, _ = _drive_project_with_originals(client, db_session, tmp_path, monkeypatch, headers, "Live", ["a.jpg"])
    (live_folder / "duplicate.jpg").write_bytes(b"skipped by ingest's dedupe -- no scan points at it")
    stale = originals_folder("deleted-long-ago")
    (stale / "sub").mkdir(parents=True)
    (stale / "sub" / "x.jpg").write_bytes(b"old")
    empty = originals_folder("deleted-empty")
    empty.mkdir()

    preview = prune_originals(db_session, dry_run=True)
    assert {k: len(v) for k, v in preview.items()} == {"deleted-empty": 0, "deleted-long-ago": 1}
    assert (stale / "sub" / "x.jpg").exists()

    prune_originals(db_session)
    assert not stale.exists() and not empty.exists()
    assert (live_folder / "a.jpg").exists()
    assert (live_folder / "duplicate.jpg").exists()  # a live project's folder is never swept


def test_a_shared_original_is_kept_however_its_path_is_written(client, db_session, tmp_path, monkeypatch):
    """"In use" means the same file on disk, not the same text: a remaining
    scan that reaches the original by another route (here, through a
    symlinked folder) still keeps it."""
    headers = auth_headers("root", "journal-admins")
    project, notebook, folder, scans = _drive_project_with_originals(client, db_session, tmp_path, monkeypatch, headers, "First", ["shared.jpg"])
    later = _create_project(client, headers, name="Later")
    later_notebook = Notebook(project_id=later["id"], label="nb", sort_key="nb")
    db_session.add(later_notebook)
    db_session.flush()
    (tmp_path / "alias").symlink_to(tmp_path)
    db_session.add(Scan(
        notebook_id=later_notebook.id, filename="shared.jpg", file_hash="other",
        source_ref=str(tmp_path / "alias" / "originals" / project["id"] / "shared.jpg"),
    ))
    db_session.commit()

    assert client.delete(f"/projects/{project['id']}?confirm_name=First", headers=headers).status_code == 200
    assert (folder / "shared.jpg").exists()


def test_a_spread_with_only_one_half_shared_keeps_its_original(client, db_session, tmp_path, monkeypatch):
    from app.models import NotebookPage

    headers = auth_headers("root", "journal-admins")
    project, notebook, folder, scans = _drive_project_with_originals(client, db_session, tmp_path, monkeypatch, headers, "First", ["spread.jpg"])
    left = Page(scan_id=scans[0].id, notebook_id=notebook.id, seq=0, side="L", crop=TEST_CROP, status="reviewed")
    right = Page(scan_id=scans[0].id, notebook_id=notebook.id, seq=1, side="R", crop=TEST_CROP, status="reviewed")
    db_session.add_all([left, right])
    later = _create_project(client, headers, name="Later")
    later_notebook = Notebook(project_id=later["id"], label="nb", sort_key="nb")
    db_session.add(later_notebook)
    db_session.flush()
    db_session.add(NotebookPage(notebook_id=later_notebook.id, page_id=left.id, seq=0))
    db_session.commit()
    left_id, right_id = left.id, right.id

    assert client.delete(f"/projects/{project['id']}?confirm_name=First", headers=headers).status_code == 200

    db_session.expire_all()
    assert db_session.get(Page, left_id).notebook_id == later_notebook.id
    assert db_session.get(Page, right_id) is None
    assert db_session.get(Scan, scans[0].id).notebook_id == later_notebook.id
    assert (folder / "spread.jpg").exists()
