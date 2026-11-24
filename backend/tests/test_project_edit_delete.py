from app.models import (
    ActivitySession,
    Batch,
    Entry,
    EntryPage,
    Mention,
    Notebook,
    OcrRun,
    OcrWord,
    Page,
    PageText,
    Person,
    Project,
    ProjectMember,
    Run,
    Scan,
    Span,
)
from tests.conftest import auth_headers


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

    page = Page(scan_id=scan.id, notebook_id=notebook.id, seq=0, image_path="/x/p.jpg", status="transcribed")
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
    db_session.add(OcrWord(ocr_run_id=ocr_run.id, line=0, text="hello", confidence=0.9, bbox={}))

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
    assert db_session.query(OcrWord).filter_by(ocr_run_id=ocr_run_id).count() == 0
    assert db_session.query(Entry).filter_by(id=entry_id).count() == 0
    assert db_session.query(EntryPage).filter_by(entry_id=entry_id).count() == 0
    assert db_session.query(Person).filter_by(id=person_id).count() == 0
    assert db_session.query(Mention).filter_by(person_id=person_id).count() == 0
    assert db_session.query(ProjectMember).filter_by(project_id=project_id).count() == 0
    assert db_session.query(ActivitySession).filter_by(project_id=project_id).count() == 0
