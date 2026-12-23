from app.models import Notebook, Project, ProjectMember, User
from tests.conftest import add_user, auth_headers


def _make_project(db):
    project = Project(name="Mine", source_type="local", source_path_or_folder_id="/a")
    db.add(project)
    db.flush()
    notebook = Notebook(project_id=project.id, label="nb", sort_key="nb")
    db.add(notebook)
    db.commit()
    return project, notebook


def _add_member(db, auth_subject, project_id, role):
    user = User(auth_subject=auth_subject, display_name=auth_subject)
    db.add(user)
    db.flush()
    db.add(ProjectMember(project_id=project_id, user_id=user.id, role=role))
    db.commit()
    return user


def test_viewer_is_blocked_from_an_editor_only_route(client, db_session):
    project, notebook = _make_project(db_session)
    _add_member(db_session, "mom", project.id, "viewer")

    resp = client.patch(
        f"/projects/{project.id}/notebooks/{notebook.id}/layout",
        json={"layout": "spread"},
        headers=auth_headers("mom"),
    )
    assert resp.status_code == 403


def test_editor_is_blocked_from_an_owner_only_route(client, db_session):
    project, notebook = _make_project(db_session)
    _add_member(db_session, "mom", project.id, "editor")

    resp = client.patch(
        f"/projects/{project.id}/notebooks/{notebook.id}/layout",
        json={"layout": "spread"},
        headers=auth_headers("mom"),
    )
    assert resp.status_code == 403


def test_owner_can_reach_an_editor_route(client, db_session):
    project, notebook = _make_project(db_session)
    _add_member(db_session, "ben", project.id, "owner")

    resp = client.get(f"/projects/{project.id}/scans/split-queue", headers=auth_headers("ben"))
    assert resp.status_code == 200


def test_non_member_is_blocked_entirely(client, db_session):
    project, notebook = _make_project(db_session)

    resp = client.get(f"/projects/{project.id}/notebooks", headers=auth_headers("stranger"))
    assert resp.status_code == 403


def test_role_change_takes_effect_on_the_next_request(client, db_session):
    project, notebook = _make_project(db_session)
    membership = _add_member(db_session, "mom", project.id, "viewer")

    blocked = client.patch(
        f"/projects/{project.id}/notebooks/{notebook.id}/layout", json={"layout": "spread"}, headers=auth_headers("mom")
    )
    assert blocked.status_code == 403

    pm = db_session.query(ProjectMember).filter_by(project_id=project.id, user_id=membership.id).one()
    pm.role = "owner"
    db_session.commit()

    allowed = client.patch(
        f"/projects/{project.id}/notebooks/{notebook.id}/layout", json={"layout": "spread"}, headers=auth_headers("mom")
    )
    assert allowed.status_code == 200


def test_missing_identity_header_is_rejected(client, db_session):
    project, notebook = _make_project(db_session)
    resp = client.get(f"/projects/{project.id}/notebooks")  # no Remote-User header at all
    assert resp.status_code == 401


def test_a_different_admin_without_membership_is_blocked_from_a_project_they_do_not_own(client, db_session):
    """The owning-admin bypass in require_project_role must not extend to
    every admin -- an unrelated admin with no membership on this specific
    project is just a stranger here, same as a non-admin would be.
    """
    project = Project(name="Mine", source_type="local", source_path_or_folder_id="/a", credential_owner_id=add_user(db_session, "the-owner").id)
    db_session.add(project)
    db_session.flush()
    notebook = Notebook(project_id=project.id, label="nb", sort_key="nb")
    db_session.add(notebook)
    db_session.commit()

    resp = client.get(f"/projects/{project.id}/notebooks", headers=auth_headers("a-different-admin", "journal-admins"))
    assert resp.status_code == 403


def test_the_owning_admin_bypasses_project_role_checks_on_their_own_project(client, db_session):
    owner = User(id="owner-id", auth_subject="owner", display_name="owner", is_admin=True)
    db_session.add(owner)
    db_session.flush()
    project = Project(name="Mine", source_type="local", source_path_or_folder_id="/a", credential_owner_id=owner.id)
    db_session.add(project)
    db_session.flush()
    notebook = Notebook(project_id=project.id, label="nb", sort_key="nb")
    db_session.add(notebook)
    db_session.commit()

    resp = client.get(f"/projects/{project.id}/notebooks", headers=auth_headers("owner", "journal-admins"))
    assert resp.status_code == 200


def test_a_different_admin_with_an_explicit_membership_uses_that_role_instead(client, db_session):
    """Being invited onto someone else's project as a plain viewer still
    only grants viewer rights, even though the invitee also happens to be
    an admin elsewhere.
    """
    project = Project(name="Mine", source_type="local", source_path_or_folder_id="/a", credential_owner_id=add_user(db_session, "the-owner").id)
    db_session.add(project)
    db_session.flush()
    notebook = Notebook(project_id=project.id, label="nb", sort_key="nb")
    db_session.add(notebook)
    db_session.commit()
    _add_member(db_session, "invited-admin", project.id, "viewer")

    blocked = client.patch(
        f"/projects/{project.id}/notebooks/{notebook.id}/layout",
        json={"layout": "spread"},
        headers=auth_headers("invited-admin", "journal-admins"),
    )
    assert blocked.status_code == 403
