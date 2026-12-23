"""Covers the cross-project page-sharing mechanism built on top of
NotebookPage (see app/services/notebook_pages.py and ingest.py's
cross-project dedup match): a page pointed into a second project must
show up in that project's own review/failed/deferred queues and be
reachable through its own page routes, exactly as if it were primary,
while never being duplicated or destroyed.
"""
from datetime import date, datetime, timedelta

import pytest
from sqlalchemy import event, text

from app.models import Batch, DateMarker, Notebook, NotebookPage, OcrRun, Page, PageText, Project, ProjectMember, Run, Scan, User
from app.services.project_delete import delete_project
from app.services.stitch import stitch_notebook
from tests.conftest import TEST_CROP, auth_headers, write_test_original

AUTH_SUBJECT = "editor-a"


@pytest.fixture()
def db_session(db_session):
    """Foreign keys enforced, as on every live connection (app/db.py)."""
    engine = db_session.get_bind()
    event.listen(engine, "connect", lambda dbapi_connection, _: dbapi_connection.execute("PRAGMA foreign_keys=ON"))
    engine.dispose()
    assert db_session.execute(text("PRAGMA foreign_keys")).scalar() == 1
    return db_session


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
    write_test_original(img_path)
    scan = Scan(notebook_id=notebook.id, filename="p0.jpg", source_ref=str(img_path), file_hash="h0")
    db.add(scan)
    db.flush()
    page = Page(scan_id=scan.id, notebook_id=notebook.id, seq=0, side="single", crop=TEST_CROP, status=status)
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
    db_session.add_all([
        User(id="admin-a", auth_subject="admin-a", display_name="A", is_admin=True),
        User(id="admin-b", auth_subject="admin-b", display_name="B", is_admin=True),
    ])
    db_session.flush()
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


def _sent_in_a_batch(db, project, page, answered, at=None):
    """The page went out in one of `project`'s batches: answered (the run
    has its result and is the accepted text), or still waiting on it."""
    batch = Batch(project_id=project.id, model="claude-sonnet-5-5", status="collected" if answered else "submitted")
    db.add(batch)
    db.flush()
    run = Run(
        page_id=page.id, batch_id=batch.id, engine="batch", model="claude-sonnet-5-5",
        raw_json={"lines": [{"n": 1, "text": "hi", "new_paragraph": True}]} if answered else {},
        created_at=at or datetime.utcnow(),
    )
    db.add(run)
    db.flush()
    if answered:
        db.add(PageText(page_id=page.id, run_id=run.id, text="hi"))
        page.status = "transcribed"
    else:
        page.status = "submitted"
    db.commit()
    return batch.id, run.id


def _no_broken_links(db):
    return db.execute(text("PRAGMA foreign_key_check")).fetchall() == []


def test_a_kept_page_keeps_its_answer_from_the_deleted_projects_batch(db_session, tmp_path):
    owner, _, page = _make_owning_project_with_page(db_session, tmp_path)
    _, pointer_notebook = _make_pointing_project(db_session, tmp_path, page, seq=3)
    batch_id, run_id = _sent_in_a_batch(db_session, owner, page, answered=True)
    db_session.add(DateMarker(page_id=page.id, line_n=1, date=date(2010, 3, 1)))
    db_session.commit()

    delete_project(db_session, owner)
    db_session.commit()
    db_session.expire_all()

    survivor = db_session.get(Page, page.id)
    assert survivor.notebook_id == pointer_notebook.id
    assert survivor.status == "transcribed"
    run = db_session.get(Run, run_id)
    assert run is not None and run.batch_id is None  # the batch went with its project
    assert db_session.get(PageText, page.id).run_id == run_id
    assert db_session.query(DateMarker).filter_by(page_id=page.id).count() == 1  # the page's, so kept
    assert db_session.get(Batch, batch_id) is None
    assert _no_broken_links(db_session)


def test_the_run_a_kept_pages_text_hangs_off_is_never_removed(db_session, tmp_path):
    """Even with no answer of its own: removing it would take the page's
    accepted text with it."""
    owner, _, page = _make_owning_project_with_page(db_session, tmp_path)
    _make_pointing_project(db_session, tmp_path, page)
    _, run_id = _sent_in_a_batch(db_session, owner, page, answered=True)
    db_session.get(Run, run_id).raw_json = {}
    db_session.commit()

    delete_project(db_session, owner)
    db_session.commit()
    db_session.expire_all()

    assert db_session.get(Run, run_id).batch_id is None
    assert db_session.get(PageText, page.id).text == "hi"
    assert _no_broken_links(db_session)


def test_a_kept_pages_earlier_answer_is_kept_too(db_session, tmp_path):
    """Transcribed again since, from the project that keeps it: the earlier
    answer, paid for in the deleted project's batch, stays as history."""
    owner, _, page = _make_owning_project_with_page(db_session, tmp_path)
    _make_pointing_project(db_session, tmp_path, page)
    _, earlier_run_id = _sent_in_a_batch(db_session, owner, page, answered=True, at=datetime.utcnow() - timedelta(days=1))
    later = Run(page_id=page.id, engine="cli", model="claude-sonnet-5-5", raw_json={"lines": []})
    db_session.add(later)
    db_session.flush()
    db_session.get(PageText, page.id).run_id = later.id
    db_session.commit()

    delete_project(db_session, owner)
    db_session.commit()
    db_session.expire_all()

    assert db_session.get(Run, earlier_run_id).batch_id is None
    assert db_session.get(PageText, page.id).run_id == later.id
    assert _no_broken_links(db_session)


def test_a_kept_page_that_is_done_waiting_keeps_its_status(db_session, tmp_path):
    """The deleted project's batch never returned it (an empty run left
    behind, as 805 live pages have), but the page has its text from an
    earlier run: the empty run goes, the page stays as it is."""
    owner, _, page = _make_owning_project_with_page(db_session, tmp_path)
    _make_pointing_project(db_session, tmp_path, page)
    _, answered_run_id = _sent_in_a_batch(db_session, owner, page, answered=True, at=datetime.utcnow() - timedelta(days=1))
    _, empty_run_id = _sent_in_a_batch(db_session, owner, page, answered=False)
    db_session.get(Page, page.id).status = "transcribed"
    db_session.commit()

    delete_project(db_session, owner)
    db_session.commit()
    db_session.expire_all()

    assert db_session.get(Page, page.id).status == "transcribed"
    assert db_session.get(Run, empty_run_id) is None
    assert db_session.get(PageText, page.id).run_id == answered_run_id
    assert _no_broken_links(db_session)


def test_a_kept_page_waiting_on_the_deleted_projects_batch_goes_back_to_ready(db_session, tmp_path):
    """Its answer will never be collected now, so it's sent again from the
    project that keeps it."""
    owner, _, page = _make_owning_project_with_page(db_session, tmp_path)
    _make_pointing_project(db_session, tmp_path, page)
    batch_id, run_id = _sent_in_a_batch(db_session, owner, page, answered=False)

    delete_project(db_session, owner)
    db_session.commit()
    db_session.expire_all()

    assert db_session.get(Page, page.id).status == "ready"
    assert db_session.get(Run, run_id) is None
    assert db_session.get(Batch, batch_id) is None
    assert _no_broken_links(db_session)


def test_the_owners_page_sent_in_the_pointing_projects_batch_keeps_its_answer(db_session, tmp_path):
    owner, owner_notebook, page = _make_owning_project_with_page(db_session, tmp_path)
    pointer_project, _ = _make_pointing_project(db_session, tmp_path, page)
    batch_id, run_id = _sent_in_a_batch(db_session, pointer_project, page, answered=True)

    delete_project(db_session, pointer_project)
    db_session.commit()
    db_session.expire_all()

    survivor = db_session.get(Page, page.id)
    assert survivor.notebook_id == owner_notebook.id and survivor.status == "transcribed"
    assert db_session.get(Run, run_id).batch_id is None
    assert db_session.get(PageText, page.id).run_id == run_id
    assert db_session.get(Batch, batch_id) is None
    assert _no_broken_links(db_session)


def test_a_page_waiting_on_a_newer_run_is_left_waiting(db_session, tmp_path):
    """Only the run a page is waiting on sends it back to ready: here it was
    sent again, in the other project's batch, after the deleted one's."""
    owner, _, page = _make_owning_project_with_page(db_session, tmp_path)
    pointer_project, _ = _make_pointing_project(db_session, tmp_path, page)
    earlier = datetime.utcnow() - timedelta(hours=1)
    _, old_run_id = _sent_in_a_batch(db_session, owner, page, answered=False, at=earlier)
    other_batch_id, new_run_id = _sent_in_a_batch(db_session, pointer_project, page, answered=False)

    delete_project(db_session, owner)
    db_session.commit()
    db_session.expire_all()

    assert db_session.get(Page, page.id).status == "submitted"
    assert db_session.get(Run, old_run_id) is None
    assert db_session.get(Run, new_run_id).batch_id == other_batch_id
    assert _no_broken_links(db_session)


def test_stitching_a_pointer_only_notebook_still_produces_entries(db_session, tmp_path):
    """The actual bug: a notebook made entirely of pages pointed in from
    another project (see ingest.py's cross-project match) had zero
    PRIMARY pages of its own, so stitch_notebook's old
    `Page.filter_by(notebook_id=...)` query found nothing -- clicking
    "Read" showed an empty notebook no matter how much reviewed text the
    pointed-to pages actually had.
    """
    owner = Project(name="Owner", source_type="local", source_path_or_folder_id=str(tmp_path / "owner"))
    db_session.add(owner)
    db_session.flush()
    owner_notebook = Notebook(project_id=owner.id, label="nb", sort_key="nb")
    db_session.add(owner_notebook)
    db_session.flush()

    pages = []
    for seq in (0, 1):
        scan = Scan(notebook_id=owner_notebook.id, filename=f"s{seq}.jpg", source_ref=f"/x/s{seq}.jpg", file_hash=f"h{seq}")
        db_session.add(scan)
        db_session.flush()
        page = Page(scan_id=scan.id, notebook_id=owner_notebook.id, seq=seq, crop=TEST_CROP, status="reviewed")
        db_session.add(page)
        db_session.flush()
        run = Run(page_id=page.id, engine="batch", model="test", raw_json={"lines": [{"n": 1, "text": f"page {seq} text", "new_paragraph": True}]})
        db_session.add(run)
        db_session.flush()
        db_session.add(PageText(page_id=page.id, run_id=run.id, text=f"page {seq} text"))
        pages.append(page)
    db_session.add(DateMarker(page_id=pages[0].id, line_n=1, date=__import__("datetime").date(2010, 3, 25)))
    db_session.commit()

    pointer_project = Project(name="Pointer", source_type="local", source_path_or_folder_id=str(tmp_path / "pointer"))
    db_session.add(pointer_project)
    db_session.flush()
    pointer_notebook = Notebook(project_id=pointer_project.id, label="nb2", sort_key="nb2")
    db_session.add(pointer_notebook)
    db_session.flush()
    db_session.add(NotebookPage(notebook_id=pointer_notebook.id, page_id=pages[0].id, seq=0))
    db_session.add(NotebookPage(notebook_id=pointer_notebook.id, page_id=pages[1].id, seq=1))
    db_session.commit()

    entries = stitch_notebook(db_session, pointer_notebook)

    assert len(entries) == 1
    assert entries[0].date.isoformat() == "2010-03-25"
    assert "page 0 text" in entries[0].text
    assert "page 1 text" in entries[0].text
    # The owning notebook's own stitch is completely unaffected -- same
    # pages, same primary seq, independent of the pointer notebook's run.
    owner_entries = stitch_notebook(db_session, owner_notebook)
    assert len(owner_entries) == 1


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
