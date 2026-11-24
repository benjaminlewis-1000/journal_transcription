from app.models import ActivitySession, Project, ProjectMember, User
from tests.conftest import auth_headers


def _make_project(db):
    project = Project(name="Mine", source_type="local", source_path_or_folder_id="/a")
    db.add(project)
    db.commit()
    return project


def test_non_admin_cannot_reach_admin_routes(client, db_session):
    resp = client.get("/admin/users", headers=auth_headers("mom"))
    assert resp.status_code == 403


def test_preassign_user_creates_a_row_before_first_login(client, db_session):
    resp = client.post(
        "/admin/users/preassign?auth_subject=mom&display_name=Mom",
        headers=auth_headers("root", "journal-admins"),
    )
    assert resp.status_code == 200
    assert resp.json()["already_existed"] is False

    user = db_session.query(User).filter_by(auth_subject="mom").one()
    assert user.display_name == "Mom"


def test_preassign_user_is_idempotent(client, db_session):
    headers = auth_headers("root", "journal-admins")
    first = client.post("/admin/users/preassign?auth_subject=mom", headers=headers)
    second = client.post("/admin/users/preassign?auth_subject=mom", headers=headers)
    assert first.json()["already_existed"] is False
    assert second.json()["already_existed"] is True
    assert db_session.query(User).filter_by(auth_subject="mom").count() == 1


def test_add_member_creates_user_if_they_have_never_logged_in(client, db_session):
    project = _make_project(db_session)
    resp = client.post(
        f"/admin/projects/{project.id}/members",
        json={"auth_subject": "mom", "role": "viewer"},
        headers=auth_headers("root", "journal-admins"),
    )
    assert resp.status_code == 200

    user = db_session.query(User).filter_by(auth_subject="mom").one()
    membership = db_session.query(ProjectMember).filter_by(project_id=project.id, user_id=user.id).one()
    assert membership.role == "viewer"


def test_add_member_updates_role_for_an_existing_member(client, db_session):
    project = _make_project(db_session)
    headers = auth_headers("root", "journal-admins")
    client.post(f"/admin/projects/{project.id}/members", json={"auth_subject": "mom", "role": "viewer"}, headers=headers)
    client.post(f"/admin/projects/{project.id}/members", json={"auth_subject": "mom", "role": "editor"}, headers=headers)

    user = db_session.query(User).filter_by(auth_subject="mom").one()
    membership = db_session.query(ProjectMember).filter_by(project_id=project.id, user_id=user.id).one()
    assert membership.role == "editor"
    assert db_session.query(ProjectMember).filter_by(project_id=project.id, user_id=user.id).count() == 1


def test_remove_member_revokes_access(client, db_session):
    project = _make_project(db_session)
    headers = auth_headers("root", "journal-admins")
    client.post(f"/admin/projects/{project.id}/members", json={"auth_subject": "mom", "role": "viewer"}, headers=headers)
    user = db_session.query(User).filter_by(auth_subject="mom").one()

    resp = client.delete(f"/admin/projects/{project.id}/members/{user.id}", headers=headers)
    assert resp.status_code == 200
    assert db_session.query(ProjectMember).filter_by(project_id=project.id, user_id=user.id).one_or_none() is None


def test_remove_member_404s_if_not_a_member(client, db_session):
    project = _make_project(db_session)
    headers = auth_headers("root", "journal-admins")
    resp = client.delete(f"/admin/projects/{project.id}/members/not-a-real-user-id", headers=headers)
    assert resp.status_code == 404


def test_member_changes_are_audited(client, db_session):
    project = _make_project(db_session)
    headers = auth_headers("root", "journal-admins")
    client.post(f"/admin/projects/{project.id}/members", json={"auth_subject": "mom", "role": "viewer"}, headers=headers)

    resp = client.get("/admin/audit-log", headers=headers)
    actions = [row["action"] for row in resp.json()]
    assert "set_member_role" in actions


def test_audit_log_shows_authelia_usernames_and_project_names_not_raw_ids(client, db_session):
    """The whole point of an audit log is a human reading it -- a raw
    UUID for the actor or the affected user/project defeats that.
    """
    project = Project(name="Brazil Mission", source_type="local", source_path_or_folder_id="/a")
    db_session.add(project)
    db_session.commit()
    headers = auth_headers("root", "journal-admins")

    client.post(f"/admin/projects/{project.id}/members", json={"auth_subject": "mom", "role": "viewer"}, headers=headers)
    mom = db_session.query(User).filter_by(auth_subject="mom").one()
    client.delete(f"/admin/projects/{project.id}/members/{mom.id}", headers=headers)
    client.post("/admin/users/preassign?auth_subject=dad", headers=headers)

    rows = client.get("/admin/audit-log", headers=headers).json()
    by_action = {r["action"]: r for r in rows}

    assert by_action["set_member_role"]["actor_auth_subject"] == "root"
    assert by_action["set_member_role"]["target"] == "Brazil Mission:mom"
    assert by_action["remove_member"]["target"] == "Brazil Mission:mom"
    assert by_action["preassign_user"]["target"] == "dad"

    for row in rows:
        assert "actor_user_id" not in row


def _make_owned_project(db, owner_id):
    project = Project(name="Mine", source_type="local", source_path_or_folder_id="/a", credential_owner_id=owner_id)
    db.add(project)
    db.commit()
    return project


def test_a_different_admin_cannot_add_members_to_a_project_they_do_not_own(client, db_session):
    owner = db_session.query(User).filter_by(auth_subject="root").one_or_none()
    if owner is None:
        owner = User(auth_subject="root", display_name="root", is_admin=True)
        db_session.add(owner)
        db_session.commit()
    project = _make_owned_project(db_session, owner.id)

    resp = client.post(
        f"/admin/projects/{project.id}/members",
        json={"auth_subject": "mom", "role": "viewer"},
        headers=auth_headers("someone-else", "journal-admins"),
    )
    assert resp.status_code == 403


def test_a_different_admin_cannot_remove_members_from_a_project_they_do_not_own(client, db_session):
    owner_headers = auth_headers("root", "journal-admins")
    create = client.post(
        "/projects",
        json={"name": "Mine", "source_type": "local", "source_path_or_folder_id": "/a", "languages": []},
        headers=owner_headers,
    ).json()
    client.post(f"/admin/projects/{create['id']}/members", json={"auth_subject": "mom", "role": "viewer"}, headers=owner_headers)
    mom = db_session.query(User).filter_by(auth_subject="mom").one()

    resp = client.delete(
        f"/admin/projects/{create['id']}/members/{mom.id}",
        headers=auth_headers("someone-else", "journal-admins"),
    )
    assert resp.status_code == 403
    assert db_session.query(ProjectMember).filter_by(project_id=create["id"], user_id=mom.id).one_or_none() is not None


def test_a_different_admin_cannot_archive_a_project_they_do_not_own(client, db_session):
    owner_headers = auth_headers("root", "journal-admins")
    create = client.post(
        "/projects",
        json={"name": "Mine", "source_type": "local", "source_path_or_folder_id": "/a", "languages": []},
        headers=owner_headers,
    ).json()

    resp = client.post(f"/projects/{create['id']}/archive", headers=auth_headers("someone-else", "journal-admins"))
    assert resp.status_code == 403
    assert db_session.get(Project, create["id"]).archived is False


def test_the_owning_admin_can_still_add_and_remove_members_on_their_own_project(client, db_session):
    owner_headers = auth_headers("root", "journal-admins")
    create = client.post(
        "/projects",
        json={"name": "Mine", "source_type": "local", "source_path_or_folder_id": "/a", "languages": []},
        headers=owner_headers,
    ).json()

    add = client.post(f"/admin/projects/{create['id']}/members", json={"auth_subject": "mom", "role": "viewer"}, headers=owner_headers)
    assert add.status_code == 200
    mom = db_session.query(User).filter_by(auth_subject="mom").one()

    remove = client.delete(f"/admin/projects/{create['id']}/members/{mom.id}", headers=owner_headers)
    assert remove.status_code == 200


def test_an_unowned_legacy_project_can_still_be_managed_by_any_admin(client, db_session):
    """Pre-migration projects have no credential_owner_id -- they stay
    manageable by any admin rather than becoming un-manageable by anyone.
    """
    project = _make_project(db_session)  # credential_owner_id defaults to None
    resp = client.post(
        f"/admin/projects/{project.id}/members",
        json={"auth_subject": "mom", "role": "viewer"},
        headers=auth_headers("root", "journal-admins"),
    )
    assert resp.status_code == 200


def test_setup_status_requires_admin(client, db_session):
    resp = client.get("/admin/setup-status", headers=auth_headers("mom"))
    assert resp.status_code == 403


def test_setup_status_flags_no_projects(client, db_session):
    resp = client.get("/admin/setup-status", headers=auth_headers("root", "journal-admins"))
    assert resp.status_code == 200
    assert any(issue["id"] == "no_projects" for issue in resp.json())


def test_usage_report_returns_real_timestamps_and_computed_seconds(client, db_session):
    from datetime import datetime

    root = User(auth_subject="root", display_name="root", is_admin=True)
    db_session.add(root)
    db_session.flush()
    project = _make_owned_project(db_session, root.id)
    user = User(auth_subject="mom", display_name="mom")
    db_session.add(user)
    db_session.flush()
    db_session.add(
        ActivitySession(
            user_id=user.id,
            project_id=project.id,
            started_at=datetime(2026, 1, 1, 10, 0, 0),
            last_seen_at=datetime(2026, 1, 1, 10, 2, 0),  # 120 seconds
        )
    )
    db_session.commit()

    resp = client.get("/admin/usage", headers=auth_headers("root", "journal-admins"))
    assert resp.status_code == 200
    rows = [r for r in resp.json() if r["user_id"] == user.id]
    assert len(rows) == 1
    assert rows[0]["started_at"] == "2026-01-01T10:00:00Z"
    assert rows[0]["last_seen_at"] == "2026-01-01T10:02:00Z"
    assert rows[0]["seconds_active"] == 120


def test_usage_report_shows_every_admins_usage_to_any_admin(client, db_session):
    """Unlike projects/credentials, usage/activity time is household-
    oversight data -- any admin can see everyone's, including another
    admin's own project usage and their admin-task time.
    """
    other_admin = User(auth_subject="other-admin", display_name="other-admin", is_admin=True)
    db_session.add(other_admin)
    db_session.flush()
    other_project = _make_owned_project(db_session, other_admin.id)

    from datetime import datetime

    db_session.add(
        ActivitySession(
            user_id=other_admin.id,
            project_id=other_project.id,
            started_at=datetime(2026, 1, 1, 10, 0, 0),
            last_seen_at=datetime(2026, 1, 1, 10, 2, 0),
        )
    )
    db_session.add(
        ActivitySession(
            user_id=other_admin.id,
            project_id=None,
            started_at=datetime(2026, 1, 1, 11, 0, 0),
            last_seen_at=datetime(2026, 1, 1, 11, 5, 0),
        )
    )
    db_session.commit()

    resp = client.get("/admin/usage", headers=auth_headers("root", "journal-admins"))
    assert resp.status_code == 200
    rows = [r for r in resp.json() if r["user_id"] == other_admin.id]
    assert len(rows) == 2
    assert {r["project_id"] for r in rows} == {other_project.id, None}
