from tests.conftest import auth_headers


def test_non_admin_cannot_check_api_status(client, db_session):
    resp = client.get("/admin/settings/google-api-status", headers=auth_headers("mom"))
    assert resp.status_code == 403


def test_reports_not_configured_instead_of_crashing_when_no_credentials_exist(client, db_session):
    headers = auth_headers("root", "journal-admins")
    resp = client.get("/admin/settings/google-api-status", headers=headers)
    assert resp.status_code == 200
    body = resp.json()
    assert body["drive"]["enabled"] is False
    assert body["vision"]["enabled"] is False


def test_reports_both_apis_enabled_when_trial_calls_succeed(client, db_session, monkeypatch):
    monkeypatch.setattr(
        "app.services.drive_client.check_api_status",
        lambda user_id=None: {"drive": {"enabled": True, "detail": None}, "vision": {"enabled": True, "detail": None}},
    )
    headers = auth_headers("root", "journal-admins")
    resp = client.get("/admin/settings/google-api-status", headers=headers)
    assert resp.status_code == 200
    assert resp.json() == {"drive": {"enabled": True, "detail": None}, "vision": {"enabled": True, "detail": None}}


def test_reports_one_api_disabled_independently_of_the_other(client, db_session, monkeypatch):
    monkeypatch.setattr(
        "app.services.drive_client.check_api_status",
        lambda user_id=None: {
            "drive": {"enabled": True, "detail": None},
            "vision": {"enabled": False, "detail": "API is not enabled for this Google Cloud project."},
        },
    )
    headers = auth_headers("root", "journal-admins")
    body = client.get("/admin/settings/google-api-status", headers=headers).json()
    assert body["drive"]["enabled"] is True
    assert body["vision"]["enabled"] is False
    assert "not enabled" in body["vision"]["detail"]
