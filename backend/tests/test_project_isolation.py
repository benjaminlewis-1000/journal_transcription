from app.models import Notebook, Page, Project, ProjectMember, Scan, User
from tests.conftest import auth_headers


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
    page = Page(scan_id=scan.id, notebook_id=notebook.id, seq=0, image_path="/x/p.jpg", status="ready")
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
