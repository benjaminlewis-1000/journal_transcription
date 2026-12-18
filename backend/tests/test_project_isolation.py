import numpy as np
from PIL import Image

from app.config import Settings
from app.models import Batch, Notebook, Page, Project, ProjectMember, Scan, User
from app.routers.scans import score_pending_scans
from tests.conftest import TEST_CROP, auth_headers


def _make_project_with_page(db, name, source_path):
    project = Project(name=name, source_type="local", source_path_or_folder_id=source_path)
    db.add(project)
    db.flush()
    notebook = Notebook(project_id=project.id, label="nb", sort_key="nb")
    db.add(notebook)
    db.flush()
    scan = Scan(notebook_id=notebook.id, filename="s.jpg", source_ref="/x/s.jpg", file_hash="h1")
    db.add(scan)
    db.flush()
    page = Page(scan_id=scan.id, notebook_id=notebook.id, seq=0, crop=TEST_CROP, status="ready")
    db.add(page)
    db.commit()
    return project, page


def _make_member(db, auth_subject, project_id, role):
    user = db.query(User).filter_by(auth_subject=auth_subject).one_or_none()
    if user is None:
        user = User(auth_subject=auth_subject, display_name=auth_subject)
        db.add(user)
        db.flush()
    db.add(ProjectMember(project_id=project_id, user_id=user.id, role=role))
    db.commit()
    return user


def test_member_cannot_fetch_a_page_from_a_project_they_are_not_in(client, db_session):
    project_a, page_a = _make_project_with_page(db_session, "Mine", "/a")
    project_b, _ = _make_project_with_page(db_session, "Grandpas", "/b")
    _make_member(db_session, "ben", project_a.id, "viewer")
    _make_member(db_session, "mom", project_b.id, "viewer")

    # Mom is a real member of project_b, just not project_a -- she must not
    # be able to reach project_a's page even by its real ID.
    resp = client.get(f"/projects/{project_a.id}/pages/{page_a.id}", headers=auth_headers("mom"))
    assert resp.status_code == 403


def test_member_cannot_fetch_another_projects_page_via_their_own_project_id(client, db_session):
    """Guards the specific case called out in CLAUDE.md: a page that
    belongs to a DIFFERENT project than the one named in the URL must 404,
    even for someone who legitimately belongs to the URL's project.
    """
    project_a, page_a = _make_project_with_page(db_session, "Mine", "/a")
    project_b, _ = _make_project_with_page(db_session, "Grandpas", "/b")
    _make_member(db_session, "mom", project_a.id, "viewer")
    _make_member(db_session, "mom", project_b.id, "viewer")

    resp = client.get(f"/projects/{project_b.id}/pages/{page_a.id}", headers=auth_headers("mom"))
    assert resp.status_code == 404


def test_project_member_can_fetch_their_own_page(client, db_session):
    project_a, page_a = _make_project_with_page(db_session, "Mine", "/a")
    _make_member(db_session, "ben", project_a.id, "viewer")

    resp = client.get(f"/projects/{project_a.id}/pages/{page_a.id}", headers=auth_headers("ben"))
    assert resp.status_code == 200
    assert resp.json()["page_id"] == page_a.id


def test_admin_bypasses_project_membership(client, db_session):
    project_a, page_a = _make_project_with_page(db_session, "Mine", "/a")
    resp = client.get(f"/projects/{project_a.id}/pages/{page_a.id}", headers=auth_headers("root", "journal-admins"))
    assert resp.status_code == 200


def test_member_cannot_create_a_date_marker_on_another_projects_page(client, db_session):
    project_a, page_a = _make_project_with_page(db_session, "Mine", "/a")
    project_b, _ = _make_project_with_page(db_session, "Grandpas", "/b")
    _make_member(db_session, "mom", project_a.id, "editor")
    _make_member(db_session, "mom", project_b.id, "editor")

    resp = client.post(
        f"/projects/{project_b.id}/pages/{page_a.id}/date-markers",
        json={"line_n": 1, "date": "2010-03-25"},
        headers=auth_headers("mom"),
    )
    assert resp.status_code == 404


# --- Scan/notebook/batch routes that take a second ID (audit 2026-12-15 #6).
# require_project_role only vouches for membership of the URL's project;
# each of these used to load the scan/notebook/batch by ID alone, so an
# editor (or owner) of project B could act on project A's rows by sending
# their IDs through B's URL.


def _spread_jpeg(path):
    arr = np.full((800, 1200), 230, dtype=np.uint8)
    arr[:, 590:610] = 30
    Image.fromarray(arr, mode="L").convert("RGB").save(path, "JPEG")


def _two_projects_with_outsider(client, db_session, tmp_path, monkeypatch):
    """Projects A and B, both created by the admin "root"; "mallory" is
    owner of B only (owner >= editor, so every role check passes for her
    in B's URLs). A has one scored, not-yet-approved spread scan."""
    monkeypatch.setattr("app.config._base_settings", lambda: Settings(journal_data_dir=str(tmp_path)))
    root = auth_headers("root", "journal-admins")
    ids = []
    for name in ("A", "B"):
        resp = client.post(
            "/projects",
            json={"name": name, "source_type": "local", "source_path_or_folder_id": str(tmp_path), "languages": ["en"]},
            headers=root,
        )
        ids.append(resp.json()["id"])
    a, b = ids
    client.post(f"/admin/projects/{b}/members", json={"auth_subject": "mallory", "role": "owner"}, headers=root)
    nb = Notebook(project_id=a, label="nbA", sort_key="nbA")
    db_session.add(nb)
    db_session.flush()
    img_path = tmp_path / "spreadA.jpg"
    _spread_jpeg(img_path)
    scan = Scan(notebook_id=nb.id, filename="spreadA.jpg", source_ref=str(img_path), file_hash="hA")
    db_session.add(scan)
    db_session.commit()
    score_pending_scans(db_session, nb.id)
    db_session.refresh(scan)
    assert scan.split_x is not None
    return a, b, nb, scan


def test_outsider_cannot_fix_split_in_another_project(client, db_session, tmp_path, monkeypatch):
    a, b, nb, scan = _two_projects_with_outsider(client, db_session, tmp_path, monkeypatch)
    original = scan.split_x
    r = client.post(f"/projects/{b}/scans/fix-split", json={"scan_id": scan.id, "split_x": 5}, headers=auth_headers("mallory"))
    assert r.status_code == 404
    db_session.refresh(scan)
    assert scan.split_x == original


def test_outsider_cannot_approve_split_in_another_project(client, db_session, tmp_path, monkeypatch):
    a, b, nb, scan = _two_projects_with_outsider(client, db_session, tmp_path, monkeypatch)
    r = client.post(f"/projects/{b}/scans/{scan.id}/approve-split", headers=auth_headers("mallory"))
    assert r.status_code == 404
    db_session.refresh(scan)
    assert not scan.human_reviewed
    assert db_session.query(Page).filter_by(scan_id=scan.id).count() == 0


def test_outsider_cannot_approve_row_in_another_project(client, db_session, tmp_path, monkeypatch):
    a, b, nb, scan = _two_projects_with_outsider(client, db_session, tmp_path, monkeypatch)
    r = client.post(f"/projects/{b}/scans/approve-row", json=[scan.id], headers=auth_headers("mallory"))
    assert r.status_code == 200 and r.json() == {"approved": 0}
    db_session.refresh(scan)
    assert not scan.human_reviewed
    assert db_session.query(Page).filter_by(scan_id=scan.id).count() == 0


def test_outsider_cannot_reorder_another_projects_notebook(client, db_session, tmp_path, monkeypatch):
    a, b, nb, scan = _two_projects_with_outsider(client, db_session, tmp_path, monkeypatch)
    r = client.post(f"/projects/{a}/scans/{scan.id}/approve-split", headers=auth_headers("root", "journal-admins"))
    assert r.status_code == 200
    pages = db_session.query(Page).filter_by(notebook_id=nb.id).order_by(Page.seq).all()
    before = {p.id: p.seq for p in pages}
    r = client.post(
        f"/projects/{b}/notebooks/{nb.id}/reorder", json=[p.id for p in reversed(pages)], headers=auth_headers("mallory")
    )
    assert r.status_code == 404
    for p in pages:
        db_session.refresh(p)
    assert {p.id: p.seq for p in pages} == before


def test_outsider_cannot_collect_another_projects_batch(client, db_session, tmp_path, monkeypatch):
    a, b, nb, scan = _two_projects_with_outsider(client, db_session, tmp_path, monkeypatch)
    batch = Batch(project_id=a, api_batch_id="msgbatch_a", model="claude-test", status="submitted")
    db_session.add(batch)
    db_session.commit()
    calls = []
    monkeypatch.setattr("app.routers.batches.collect_batch_results", lambda db, batch: calls.append(batch.id))
    r = client.post(f"/projects/{b}/batches/{batch.id}/collect", headers=auth_headers("mallory"))
    assert r.status_code == 404
    assert calls == []
