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
