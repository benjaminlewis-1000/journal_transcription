from app.models import Notebook, Page, ProjectMember, Scan, User
from tests.conftest import auth_headers


def test_create_project_requires_admin(client, db_session):
    resp = client.post(
        "/projects",
        json={"name": "Mine", "source_type": "local", "source_path_or_folder_id": "/a", "languages": ["en"]},
        headers=auth_headers("mom"),  # not an admin
    )
    assert resp.status_code == 403


def test_create_project_makes_the_creator_its_owner(client, db_session):
    resp = client.post(
        "/projects",
        json={"name": "Mine", "source_type": "local", "source_path_or_folder_id": "/a", "languages": ["en"]},
        headers=auth_headers("root", "journal-admins"),
    )
    assert resp.status_code == 200
    project_id = resp.json()["id"]

    creator = db_session.query(User).filter_by(auth_subject="root").one()
    membership = db_session.query(ProjectMember).filter_by(project_id=project_id, user_id=creator.id).one()
    assert membership.role == "owner"


def test_list_my_projects_only_shows_projects_the_user_belongs_to(client, db_session):
    admin_headers = auth_headers("root", "journal-admins")
    mine = client.post(
        "/projects",
        json={"name": "Mine", "source_type": "local", "source_path_or_folder_id": "/a", "languages": []},
        headers=admin_headers,
    ).json()
    client.post(
        "/projects",
        json={"name": "Grandpas", "source_type": "local", "source_path_or_folder_id": "/b", "languages": []},
        headers=admin_headers,
    )
    client.post(f"/admin/projects/{mine['id']}/members", json={"auth_subject": "mom", "role": "viewer"}, headers=admin_headers)

    resp = client.get("/projects", headers=auth_headers("mom"))
    names = [p["name"] for p in resp.json()]
    assert names == ["Mine"]


def test_a_different_admin_does_not_see_projects_they_do_not_own_or_belong_to(client, db_session):
    """Each admin is its own domain with its own credentials (see
    app/config.py's per-admin settings) -- a second admin shouldn't have
    blanket visibility into the first admin's private projects just by
    virtue of also being an admin.
    """
    admin_headers = auth_headers("root", "journal-admins")
    client.post(
        "/projects",
        json={"name": "Mine", "source_type": "local", "source_path_or_folder_id": "/a", "languages": []},
        headers=admin_headers,
    )

    resp = client.get("/projects", headers=auth_headers("someone-else", "journal-admins"))
    assert resp.json() == []


def test_admin_sees_their_own_project_and_ones_they_are_a_member_of(client, db_session):
    admin_headers = auth_headers("root", "journal-admins")
    owned = client.post(
        "/projects",
        json={"name": "Mine", "source_type": "local", "source_path_or_folder_id": "/a", "languages": []},
        headers=admin_headers,
    ).json()

    other_admin_headers = auth_headers("sibling-admin", "journal-admins")
    other = client.post(
        "/projects",
        json={"name": "Siblings", "source_type": "local", "source_path_or_folder_id": "/b", "languages": []},
        headers=other_admin_headers,
    ).json()
    client.post(
        f"/admin/projects/{other['id']}/members",
        json={"auth_subject": "root", "role": "viewer"},
        headers=other_admin_headers,
    )

    resp = client.get("/projects", headers=admin_headers)
    names = sorted(p["name"] for p in resp.json())
    assert names == ["Mine", "Siblings"]
    assert owned["name"] == "Mine"


def test_list_my_projects_orders_oldest_first(client, db_session):
    admin_headers = auth_headers("root", "journal-admins")
    first = client.post(
        "/projects",
        json={"name": "First", "source_type": "local", "source_path_or_folder_id": "/a", "languages": []},
        headers=admin_headers,
    ).json()
    second = client.post(
        "/projects",
        json={"name": "Second", "source_type": "local", "source_path_or_folder_id": "/b", "languages": []},
        headers=admin_headers,
    ).json()
    third = client.post(
        "/projects",
        json={"name": "Third", "source_type": "local", "source_path_or_folder_id": "/c", "languages": []},
        headers=admin_headers,
    ).json()

    resp = client.get("/projects", headers=admin_headers)
    assert [p["id"] for p in resp.json()] == [first["id"], second["id"], third["id"]]


def test_archived_project_disappears_from_listings(client, db_session):
    admin_headers = auth_headers("root", "journal-admins")
    project = client.post(
        "/projects",
        json={"name": "Mine", "source_type": "local", "source_path_or_folder_id": "/a", "languages": []},
        headers=admin_headers,
    ).json()

    client.post(f"/projects/{project['id']}/archive", headers=admin_headers)

    resp = client.get("/projects", headers=admin_headers)
    assert resp.json() == []


def test_get_project_404s_for_unknown_id(client, db_session):
    resp = client.get("/projects/not-a-real-id", headers=auth_headers("root", "journal-admins"))
    assert resp.status_code == 404


def test_reorder_pages_is_the_only_other_writer_of_seq(client, db_session):
    from app.models import Project

    project = Project(name="Mine", source_type="local", source_path_or_folder_id="/a")
    db_session.add(project)
    db_session.flush()
    notebook = Notebook(project_id=project.id, label="nb", sort_key="nb")
    db_session.add(notebook)
    db_session.flush()

    pages = []
    for seq in range(3):
        scan = Scan(notebook_id=notebook.id, filename=f"s{seq}.jpg", source_ref=f"/x/s{seq}.jpg", file_hash=f"h{seq}")
        db_session.add(scan)
        db_session.flush()
        page = Page(scan_id=scan.id, notebook_id=notebook.id, seq=seq, image_path=f"/x/p{seq}.jpg", status="ready")
        db_session.add(page)
        db_session.flush()
        pages.append(page)
    db_session.add(ProjectMember(project_id=project.id, user_id=_make_editor(db_session).id, role="editor"))
    db_session.commit()

    reversed_order = [p.id for p in reversed(pages)]
    resp = client.post(
        f"/projects/{project.id}/notebooks/{notebook.id}/reorder",
        json=reversed_order,
        headers=auth_headers("mom"),
    )
    assert resp.status_code == 200

    reloaded = {p.id: db_session.get(Page, p.id).seq for p in pages}
    assert reloaded[pages[0].id] == 2
    assert reloaded[pages[2].id] == 0


def test_list_notebooks_flags_whether_any_page_has_been_reviewed(client, db_session):
    # The reading screen only ever shows stitched entries, which are
    # built exclusively from "reviewed" pages (see stitch.py) -- a
    # notebook full of merely-transcribed-but-unreviewed pages has
    # nothing for it to show yet, same as a wholly untranscribed one.
    from app.models import Project

    project = Project(name="Mine", source_type="local", source_path_or_folder_id="/a")
    db_session.add(project)
    db_session.flush()
    untranscribed_nb = Notebook(project_id=project.id, label="untranscribed", sort_key="untranscribed")
    transcribed_only_nb = Notebook(project_id=project.id, label="transcribed_only", sort_key="transcribed_only")
    reviewed_nb = Notebook(project_id=project.id, label="reviewed", sort_key="reviewed")
    db_session.add_all([untranscribed_nb, transcribed_only_nb, reviewed_nb])
    db_session.flush()

    scan = Scan(notebook_id=untranscribed_nb.id, filename="s1.jpg", source_ref="/x/s1.jpg", file_hash="h1")
    db_session.add(scan)
    db_session.flush()
    db_session.add(Page(scan_id=scan.id, notebook_id=untranscribed_nb.id, seq=0, image_path="/x/p1.jpg", status="ready"))

    scan2 = Scan(notebook_id=transcribed_only_nb.id, filename="s2.jpg", source_ref="/x/s2.jpg", file_hash="h2")
    db_session.add(scan2)
    db_session.flush()
    db_session.add(Page(scan_id=scan2.id, notebook_id=transcribed_only_nb.id, seq=0, image_path="/x/p2.jpg", status="transcribed"))

    scan3 = Scan(notebook_id=reviewed_nb.id, filename="s3.jpg", source_ref="/x/s3.jpg", file_hash="h3")
    db_session.add(scan3)
    db_session.flush()
    db_session.add(Page(scan_id=scan3.id, notebook_id=reviewed_nb.id, seq=0, image_path="/x/p3.jpg", status="reviewed"))
    db_session.commit()

    resp = client.get(f"/projects/{project.id}/notebooks", headers=auth_headers("root", "journal-admins"))
    assert resp.status_code == 200
    by_label = {nb["label"]: nb["has_reviewed_pages"] for nb in resp.json()}
    assert by_label == {"untranscribed": False, "transcribed_only": False, "reviewed": True}


def test_reorder_rejects_a_page_from_a_different_notebook(client, db_session):
    from app.models import Project

    project = Project(name="Mine", source_type="local", source_path_or_folder_id="/a")
    db_session.add(project)
    db_session.flush()
    notebook_a = Notebook(project_id=project.id, label="nb-a", sort_key="nb-a")
    notebook_b = Notebook(project_id=project.id, label="nb-b", sort_key="nb-b")
    db_session.add_all([notebook_a, notebook_b])
    db_session.flush()

    scan = Scan(notebook_id=notebook_b.id, filename="s.jpg", source_ref="/x/s.jpg", file_hash="h")
    db_session.add(scan)
    db_session.flush()
    foreign_page = Page(scan_id=scan.id, notebook_id=notebook_b.id, seq=0, image_path="/x/p.jpg", status="ready")
    db_session.add(foreign_page)
    db_session.add(ProjectMember(project_id=project.id, user_id=_make_editor(db_session).id, role="editor"))
    db_session.commit()

    resp = client.post(
        f"/projects/{project.id}/notebooks/{notebook_a.id}/reorder",
        json=[foreign_page.id],
        headers=auth_headers("mom"),
    )
    assert resp.status_code == 400


def _make_editor(db):
    existing = db.query(User).filter_by(auth_subject="mom").one_or_none()
    if existing:
        return existing
    user = User(auth_subject="mom", display_name="mom")
    db.add(user)
    db.flush()
    return user


def test_list_my_projects_reports_review_progress(client, db_session):
    # For the project tile: pages a person has decided (reviewed, or set
    # aside as not journal content) out of all pages.
    admin_headers = auth_headers("root", "journal-admins")
    project = client.post(
        "/projects",
        json={"name": "Mine", "source_type": "local", "source_path_or_folder_id": "/a", "languages": []},
        headers=admin_headers,
    ).json()
    empty = client.post(
        "/projects",
        json={"name": "Empty", "source_type": "local", "source_path_or_folder_id": "/b", "languages": []},
        headers=admin_headers,
    ).json()
    notebook = Notebook(project_id=project["id"], label="nb", sort_key="nb")
    db_session.add(notebook)
    db_session.flush()
    for seq, (status, deferred) in enumerate(
        [("reviewed", False), ("reviewed", False), ("ready", True), ("transcribed", False), ("ready", False)]
    ):
        scan = Scan(notebook_id=notebook.id, filename=f"s{seq}.jpg", source_ref=f"/x/s{seq}.jpg", file_hash=f"h{seq}")
        db_session.add(scan)
        db_session.flush()
        db_session.add(Page(scan_id=scan.id, notebook_id=notebook.id, seq=seq, image_path=f"/x/p{seq}.jpg", status=status, deferred=deferred))
    db_session.commit()

    listed = {p["name"]: p for p in client.get("/projects", headers=admin_headers).json()}

    assert (listed["Mine"]["pages_done"], listed["Mine"]["pages_total"]) == (3, 5)
    assert (listed["Empty"]["pages_done"], listed["Empty"]["pages_total"]) == (0, 0)
    assert empty["id"] in [p["id"] for p in listed.values()]
