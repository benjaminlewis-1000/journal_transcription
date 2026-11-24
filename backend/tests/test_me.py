from tests.conftest import auth_headers


def test_me_reports_identity_and_admin_flag(client, db_session):
    resp = client.get("/me", headers=auth_headers("mom"))
    assert resp.status_code == 200
    body = resp.json()
    assert body["auth_subject"] == "mom"
    assert body["is_admin"] is False


def test_me_reflects_admin_group_membership(client, db_session):
    resp = client.get("/me", headers=auth_headers("root", "journal-admins"))
    assert resp.json()["is_admin"] is True


def test_me_requires_identity_header(client, db_session):
    resp = client.get("/me")
    assert resp.status_code == 401


def test_me_defaults_to_utc_timezone(client, db_session):
    resp = client.get("/me", headers=auth_headers("mom"))
    assert resp.json()["timezone"] == "UTC"


def test_any_user_can_set_their_own_timezone_not_just_admins(client, db_session):
    resp = client.patch("/me", json={"timezone": "America/New_York"}, headers=auth_headers("mom"))
    assert resp.status_code == 200
    assert resp.json()["timezone"] == "America/New_York"

    # Persisted, not just echoed back.
    reread = client.get("/me", headers=auth_headers("mom"))
    assert reread.json()["timezone"] == "America/New_York"


def test_setting_timezone_does_not_affect_other_users(client, db_session):
    client.patch("/me", json={"timezone": "America/New_York"}, headers=auth_headers("mom"))

    other = client.get("/me", headers=auth_headers("dad"))
    assert other.json()["timezone"] == "UTC"


def test_my_usage_returns_only_the_caller_s_own_sessions(client, db_session):
    from datetime import datetime

    from app.models import ActivitySession, Project, User

    me = db_session.query(User).filter_by(auth_subject="mom").one_or_none()
    if me is None:
        me = User(auth_subject="mom", display_name="mom")
        db_session.add(me)
        db_session.flush()
    other = User(auth_subject="dad", display_name="dad")
    db_session.add(other)
    db_session.flush()
    project = Project(name="p", source_type="local", source_path_or_folder_id="/x")
    db_session.add(project)
    db_session.flush()

    db_session.add(ActivitySession(user_id=me.id, project_id=project.id, started_at=datetime(2026, 1, 1, 10, 0, 0), last_seen_at=datetime(2026, 1, 1, 10, 2, 0)))
    db_session.add(ActivitySession(user_id=other.id, project_id=project.id, started_at=datetime(2026, 1, 1, 11, 0, 0), last_seen_at=datetime(2026, 1, 1, 11, 5, 0)))
    db_session.commit()

    resp = client.get("/me/usage", headers=auth_headers("mom"))
    assert resp.status_code == 200
    rows = resp.json()
    assert len(rows) == 1
    assert rows[0]["user_id"] == me.id
    assert rows[0]["started_at"] == "2026-01-01T10:00:00Z"
    assert rows[0]["seconds_active"] == 120


def test_my_usage_does_not_require_admin(client, db_session):
    resp = client.get("/me/usage", headers=auth_headers("mom"))
    assert resp.status_code == 200
