from app.services.ocr_align import pack_word
from app.models import (
    ActivitySession,
    Batch,
    Entry,
    EntryPage,
    Mention,
    Notebook,
    OcrRun,
    Page,
    PageText,
    Person,
    Project,
    ProjectMember,
    Run,
    Scan,
    Span,
)
from tests.conftest import TEST_CROP, auth_headers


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


def test_delete_cascades_through_every_dependent_row(client, db_session):
    """Builds one of everything under a project -- notebook, scan, page,
    run (with a span and page_text), ocr_run (with a word), entry (with
    an entry_page), person (with a mention), batch, member, and an
    activity session -- then deletes the project and confirms none of
    it survives, with no FK violation along the way.
    """
    headers = auth_headers("root", "journal-admins")
    project_out = _create_project(client, headers, name="Everything")
    project_id = project_out["id"]

    notebook = Notebook(project_id=project_id, label="nb", sort_key="nb")
    db_session.add(notebook)
    db_session.flush()

    scan = Scan(notebook_id=notebook.id, filename="s.jpg", source_ref="/x/s.jpg", file_hash="h")
    db_session.add(scan)
    db_session.flush()

    page = Page(scan_id=scan.id, notebook_id=notebook.id, seq=0, crop=TEST_CROP, status="transcribed")
    db_session.add(page)
    db_session.flush()

    batch = Batch(project_id=project_id, model="claude-sonnet-5-5", status="submitted")
    db_session.add(batch)
    db_session.flush()

    run = Run(page_id=page.id, batch_id=batch.id, engine="batch", model="claude-sonnet-5-5", raw_json={})
    db_session.add(run)
    db_session.flush()

    db_session.add(Span(run_id=run.id, line=1, text="x", alts=[], reason="unclear", source="model"))
    db_session.add(PageText(page_id=page.id, run_id=run.id, text="hello"))

    ocr_run = OcrRun(page_id=page.id, engine="google_vision", raw_json={})
    db_session.add(ocr_run)
    db_session.flush()
    ocr_run.words = [pack_word("hello", {}, 0.9)]  # deleted along with its run

    entry = Entry(notebook_id=notebook.id, date=None, date_source="inferred", text="hello")
    db_session.add(entry)
    db_session.flush()
    db_session.add(EntryPage(entry_id=entry.id, page_id=page.id, order=0))

    person = Person(project_id=project_id, canonical_name="Grandpa")
    db_session.add(person)
    db_session.flush()
    db_session.add(Mention(person_id=person.id, entry_id=entry.id, page_id=page.id, surface_form="Grandpa"))

    member_user_id = db_session.query(ProjectMember).filter_by(project_id=project_id).first().user_id
    db_session.add(ActivitySession(user_id=member_user_id, project_id=project_id))
    db_session.commit()

    # Capture ids before the delete -- the ORM objects themselves become
    # stale once their rows are bulk-deleted (synchronize_session=False
    # deliberately doesn't keep in-memory objects in sync), and accessing
    # an attribute on a stale instance afterward triggers SQLAlchemy to
    # try refreshing it, which raises ObjectDeletedError instead of
    # telling us anything about whether the delete actually worked.
    notebook_id, scan_id, page_id = notebook.id, scan.id, page.id
    run_id, ocr_run_id, entry_id, person_id = run.id, ocr_run.id, entry.id, person.id

    resp = client.delete(f"/projects/{project_id}?confirm_name=Everything", headers=headers)
    assert resp.status_code == 200

    assert db_session.get(Project, project_id) is None
    assert db_session.query(Notebook).filter_by(id=notebook_id).count() == 0
    assert db_session.query(Scan).filter_by(id=scan_id).count() == 0
    assert db_session.query(Page).filter_by(id=page_id).count() == 0
    assert db_session.query(Batch).filter_by(project_id=project_id).count() == 0
    assert db_session.query(Run).filter_by(id=run_id).count() == 0
    assert db_session.query(Span).filter_by(run_id=run_id).count() == 0
    assert db_session.query(PageText).filter_by(page_id=page_id).count() == 0
    assert db_session.query(OcrRun).filter_by(id=ocr_run_id).count() == 0
    assert db_session.query(Entry).filter_by(id=entry_id).count() == 0
    assert db_session.query(EntryPage).filter_by(entry_id=entry_id).count() == 0
    assert db_session.query(Person).filter_by(id=person_id).count() == 0
    assert db_session.query(Mention).filter_by(person_id=person_id).count() == 0
    assert db_session.query(ProjectMember).filter_by(project_id=project_id).count() == 0
    assert db_session.query(ActivitySession).filter_by(project_id=project_id).count() == 0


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
