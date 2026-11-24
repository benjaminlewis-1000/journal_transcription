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
