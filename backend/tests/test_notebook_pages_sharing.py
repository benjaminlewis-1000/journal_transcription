"""Covers the cross-project page-sharing mechanism built on top of
NotebookPage (see app/services/notebook_pages.py and ingest.py's
cross-project dedup match): a page pointed into a second project must
show up in that project's own review/failed/deferred queues and be
reachable through its own page routes, exactly as if it were primary,
while never being duplicated or destroyed.
"""
from app.models import Notebook, NotebookPage, OcrRun, Page, Project, ProjectMember, Run, Scan, User
from app.services.project_delete import delete_project
from tests.conftest import auth_headers

AUTH_SUBJECT = "editor-a"


def _add_member(db, auth_subject, project_id, role):
    user = db.query(User).filter_by(auth_subject=auth_subject).one_or_none()
    if user is None:
        user = User(auth_subject=auth_subject, display_name=auth_subject)
        db.add(user)
        db.flush()
    db.add(ProjectMember(project_id=project_id, user_id=user.id, role=role))
    db.commit()
    return user


def _make_owning_project_with_page(db, tmp_path, status="transcribed"):
    project = Project(name="Owner", source_type="local", source_path_or_folder_id=str(tmp_path / "owner"))
    db.add(project)
    db.flush()
    notebook = Notebook(project_id=project.id, label="nb", sort_key="nb")
    db.add(notebook)
    db.flush()
    img_path = tmp_path / "p0.jpg"
    img_path.write_bytes(b"fake-jpeg-bytes")
    scan = Scan(notebook_id=notebook.id, filename="p0.jpg", source_ref=str(img_path), file_hash="h0")
    db.add(scan)
    db.flush()
    page = Page(scan_id=scan.id, notebook_id=notebook.id, seq=0, side="single", image_path=str(img_path), status=status)
    db.add(page)
    if status == "errored":
        page.transcription_attempts = 3
        page.last_transcription_error = "boom"
    db.commit()
    return project, notebook, page


def _make_pointing_project(db, tmp_path, page, seq=0):
    project = Project(name="Pointer", source_type="local", source_path_or_folder_id=str(tmp_path / "pointer"))
    db.add(project)
    db.flush()
    notebook = Notebook(project_id=project.id, label="nb2", sort_key="nb2")
    db.add(notebook)
    db.flush()
    db.add(NotebookPage(notebook_id=notebook.id, page_id=page.id, seq=seq))
    db.commit()
    return project, notebook


def test_a_pointed_in_page_is_fetchable_through_the_pointing_projects_own_route(client, db_session, tmp_path):
    owner, _, page = _make_owning_project_with_page(db_session, tmp_path)
    pointer_project, _ = _make_pointing_project(db_session, tmp_path, page)
    _add_member(db_session, AUTH_SUBJECT, pointer_project.id, "viewer")

    resp = client.get(f"/projects/{pointer_project.id}/pages/{page.id}", headers=auth_headers(AUTH_SUBJECT))

    assert resp.status_code == 200
    assert resp.json()["page_id"] == page.id


def test_an_unrelated_project_still_cannot_reach_the_page(client, db_session, tmp_path):
    """Sharing into ONE pointer project must not accidentally widen
    access to every other project -- the security check still has to
    refuse anyone not actually pointed at it.
    """
    owner, _, page = _make_owning_project_with_page(db_session, tmp_path)
    _make_pointing_project(db_session, tmp_path, page)
    stranger = Project(name="Stranger", source_type="local", source_path_or_folder_id=str(tmp_path / "stranger"))
    db_session.add(stranger)
    db_session.commit()
    _add_member(db_session, AUTH_SUBJECT, stranger.id, "viewer")

    resp = client.get(f"/projects/{stranger.id}/pages/{page.id}", headers=auth_headers(AUTH_SUBJECT))
    assert resp.status_code == 404


def test_review_queue_surfaces_a_pointed_in_page(client, db_session, tmp_path):
    owner, _, page = _make_owning_project_with_page(db_session, tmp_path, status="transcribed")
    pointer_project, _ = _make_pointing_project(db_session, tmp_path, page)
    _add_member(db_session, AUTH_SUBJECT, pointer_project.id, "editor")

    resp = client.get(f"/projects/{pointer_project.id}/pages/review-queue", headers=auth_headers(AUTH_SUBJECT))

    assert resp.status_code == 200
    assert [item["page_id"] for item in resp.json()] == [page.id]


def test_failed_pages_surfaces_a_pointed_in_page_with_the_pointing_notebooks_own_seq(client, db_session, tmp_path):
    owner, _, page = _make_owning_project_with_page(db_session, tmp_path, status="errored")
    pointer_project, pointer_notebook = _make_pointing_project(db_session, tmp_path, page, seq=7)
    _add_member(db_session, AUTH_SUBJECT, pointer_project.id, "viewer")

    resp = client.get(f"/projects/{pointer_project.id}/pages/failed", headers=auth_headers(AUTH_SUBJECT))

    assert resp.status_code == 200
    body = resp.json()
    assert len(body) == 1
    assert body[0]["page_id"] == page.id
    assert body[0]["notebook_id"] == pointer_notebook.id  # the POINTING notebook, not the owner's
    assert body[0]["seq"] == 7


def test_deferred_pages_surfaces_a_pointed_in_deferred_page(client, db_session, tmp_path):
    owner, _, page = _make_owning_project_with_page(db_session, tmp_path, status="ready")
    page.deferred = True
    db_session.commit()
    pointer_project, _ = _make_pointing_project(db_session, tmp_path, page)
    _add_member(db_session, AUTH_SUBJECT, pointer_project.id, "viewer")

    resp = client.get(f"/projects/{pointer_project.id}/pages/deferred", headers=auth_headers(AUTH_SUBJECT))

    assert resp.status_code == 200
    assert [item["page_id"] for item in resp.json()] == [page.id]


def test_editing_the_shared_page_is_visible_from_both_projects(client, db_session, tmp_path):
    """There's only one Page/PageText row -- a correction made from
    either project's review screen is the same correction, by design
    (see NotebookPage's own docstring).
    """
    from app.models import PageText

    owner, _, page = _make_owning_project_with_page(db_session, tmp_path, status="transcribed")
    run = Run(page_id=page.id, engine="cli", model="claude-sonnet-5-5", raw_json={"lines": [{"n": 1, "text": "hi", "new_paragraph": True}]})
    db_session.add(run)
    db_session.flush()
    db_session.add(PageText(page_id=page.id, run_id=run.id, text="hi"))
    db_session.commit()
    pointer_project, _ = _make_pointing_project(db_session, tmp_path, page)
    _add_member(db_session, AUTH_SUBJECT, pointer_project.id, "editor")

    resp = client.put(
        f"/projects/{pointer_project.id}/pages/{page.id}/text",
        json={"lines": [{"n": 1, "text": "corrected", "new_paragraph": True}], "mark_reviewed": False},
        headers=auth_headers(AUTH_SUBJECT),
    )
    assert resp.status_code == 200

    resp = client.get(f"/projects/{owner.id}/pages/{page.id}", headers=auth_headers("root", "journal-admins"))
    assert resp.json()["lines"][0]["text"] == "corrected"


def test_vision_ocr_does_not_run_twice_for_a_page_visible_to_two_projects(db_session, tmp_path, monkeypatch):
    from app.config import Settings
    from app.worker import worker

    owner, owner_notebook, page = _make_owning_project_with_page(db_session, tmp_path, status="ready")
    owner.credential_owner_id = "admin-a"
    pointer_project, _ = _make_pointing_project(db_session, tmp_path, page)
    pointer_project.credential_owner_id = "admin-b"
    db_session.commit()

    monkeypatch.setattr("app.worker.worker.get_settings", lambda user_id=None: Settings(google_vision_enabled=True))
    calls = []
    monkeypatch.setattr("app.services.vision_ocr.run_vision_ocr", lambda db, page, owner_id: calls.append((page.id, owner_id)))

    worker.run_vision_ocr_pending(db_session)

    assert len(calls) == 1
    assert calls[0][0] == page.id


def test_deleting_the_owning_project_promotes_the_pointer_instead_of_destroying_the_page(db_session, tmp_path):
    owner, owner_notebook, page = _make_owning_project_with_page(db_session, tmp_path, status="transcribed")
    scan_id = page.scan_id
    pointer_project, pointer_notebook = _make_pointing_project(db_session, tmp_path, page, seq=3)

    delete_project(db_session, owner)
    db_session.commit()

    survivor = db_session.get(Page, page.id)
    assert survivor is not None
    assert survivor.notebook_id == pointer_notebook.id
    assert survivor.seq == 3
    assert db_session.query(NotebookPage).count() == 0  # promoted pointer row is gone, consumed by the promotion
    survivor_scan = db_session.get(Scan, scan_id)
    assert survivor_scan is not None
    assert survivor_scan.notebook_id == pointer_notebook.id


def test_deleting_the_pointing_project_leaves_the_owners_page_untouched(db_session, tmp_path):
    owner, owner_notebook, page = _make_owning_project_with_page(db_session, tmp_path, status="transcribed")
    pointer_project, _ = _make_pointing_project(db_session, tmp_path, page)

    delete_project(db_session, pointer_project)
    db_session.commit()

    survivor = db_session.get(Page, page.id)
    assert survivor is not None
    assert survivor.notebook_id == owner_notebook.id
    assert db_session.query(NotebookPage).count() == 0
    assert db_session.get(Project, owner.id) is not None


def test_cannot_undo_a_split_on_a_page_another_project_already_points_at(client, db_session, tmp_path):
    from app.routers.scans import _ensure_pages_untouched

    owner, _, page = _make_owning_project_with_page(db_session, tmp_path, status="ready")
    _make_pointing_project(db_session, tmp_path, page)
    scan = db_session.get(Scan, page.scan_id)

    try:
        _ensure_pages_untouched(db_session, scan)
        assert False, "expected an HTTPException"
    except Exception as exc:
        assert "another project" in str(getattr(exc, "detail", exc)).lower()
