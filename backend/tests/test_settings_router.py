import io

from tests.conftest import auth_headers


def _stub_key_check(monkeypatch, valid=True):
    monkeypatch.setattr("app.services.anthropic_key.check_anthropic_key", lambda key: {"valid": valid, "detail": None if valid else "bad key"})


def test_non_admin_cannot_read_settings(client, db_session):
    resp = client.get("/admin/settings", headers=auth_headers("mom"))
    assert resp.status_code == 403


def test_get_settings_never_exposes_the_full_api_key(client, db_session, monkeypatch, tmp_path):
    from app.config import Settings

    monkeypatch.setattr("app.config._base_settings", lambda: Settings(journal_data_dir=str(tmp_path)))
    _stub_key_check(monkeypatch)
    headers = auth_headers("root", "journal-admins")
    client.put("/admin/settings", json={"anthropic_api_key": "sk-supersecret1234"}, headers=headers)

    resp = client.get("/admin/settings", headers=headers)
    assert resp.status_code == 200
    body = resp.json()
    assert body["anthropic_api_key_set"] is True
    assert body["anthropic_api_key_last4"] == "1234"
    assert "supersecret" not in str(body)


def test_update_settings_persists_and_is_read_back(client, db_session, monkeypatch, tmp_path):
    from app.config import Settings

    monkeypatch.setattr("app.config._base_settings", lambda: Settings(journal_data_dir=str(tmp_path)))
    headers = auth_headers("root", "journal-admins")

    resp = client.put("/admin/settings", json={"journal_default_model": "claude-opus-5-5"}, headers=headers)
    assert resp.status_code == 200
    assert resp.json()["journal_default_model"] == "claude-opus-5-5"

    reread = client.get("/admin/settings", headers=headers)
    assert reread.json()["journal_default_model"] == "claude-opus-5-5"


def test_update_settings_omitted_fields_are_left_alone(client, db_session, monkeypatch, tmp_path):
    from app.config import Settings

    monkeypatch.setattr("app.config._base_settings", lambda: Settings(journal_data_dir=str(tmp_path)))
    _stub_key_check(monkeypatch)
    headers = auth_headers("root", "journal-admins")

    client.put("/admin/settings", json={"anthropic_api_key": "sk-keep-me"}, headers=headers)
    client.put("/admin/settings", json={"journal_default_model": "claude-opus-5-5"}, headers=headers)

    body = client.get("/admin/settings", headers=headers).json()
    assert body["anthropic_api_key_set"] is True
    assert body["journal_default_model"] == "claude-opus-5-5"


def test_settings_are_isolated_between_admins(client, db_session, monkeypatch, tmp_path):
    from app.config import Settings

    monkeypatch.setattr("app.config._base_settings", lambda: Settings(journal_data_dir=str(tmp_path)))
    _stub_key_check(monkeypatch)

    root_headers = auth_headers("root", "journal-admins")
    sibling_headers = auth_headers("sibling-admin", "journal-admins")

    client.put("/admin/settings", json={"anthropic_api_key": "sk-roots-key"}, headers=root_headers)
    client.put("/admin/settings", json={"anthropic_api_key": "sk-siblings-key"}, headers=sibling_headers)

    root_view = client.get("/admin/settings", headers=root_headers).json()
    sibling_view = client.get("/admin/settings", headers=sibling_headers).json()
    assert root_view["anthropic_api_key_set"] is True
    assert sibling_view["anthropic_api_key_set"] is True
    # Different file paths (namespaced by user id) is the real isolation guarantee.
    assert root_view["google_service_account_file"] != sibling_view["google_service_account_file"]


def test_upload_google_credential_requires_acknowledging_it_is_shared(client, db_session, monkeypatch, tmp_path):
    from app.config import Settings

    monkeypatch.setattr("app.config._base_settings", lambda: Settings(journal_data_dir=str(tmp_path)))
    headers = auth_headers("root", "journal-admins")

    resp = client.post(
        "/admin/settings/google-credential?kind=service_account",
        files={"file": ("sa.json", io.BytesIO(b'{"type": "service_account"}'), "application/json")},
        headers=headers,
    )
    assert resp.status_code == 400
    assert "acknowledge" in resp.json()["detail"].lower()


def test_upload_google_credential_writes_to_this_admins_own_namespaced_path(client, db_session, monkeypatch, tmp_path):
    from app.config import Settings

    monkeypatch.setattr("app.config._base_settings", lambda: Settings(journal_data_dir=str(tmp_path)))
    # per_admin_secrets_dir() is hardcoded to the real /secrets mount
    # point in production (matches the flat default every other
    # credential path already used) -- redirect it into tmp_path here
    # since this test isn't running as root with a real /secrets to write to.
    monkeypatch.setattr("app.config.per_admin_secrets_dir", lambda user_id: tmp_path / "secrets" / user_id)
    headers = auth_headers("root", "journal-admins")

    fake_key = b'{"type": "service_account", "project_id": "test"}'
    resp = client.post(
        "/admin/settings/google-credential?kind=service_account&acknowledged_shared_credential=true",
        files={"file": ("sa.json", io.BytesIO(fake_key), "application/json")},
        headers=headers,
    )
    assert resp.status_code == 200
    written_path = resp.json()["path"]
    assert written_path.endswith("google_service_account.json")

    status = client.get("/admin/settings", headers=headers).json()
    assert status["google_service_account_present"] is True


def test_upload_google_credential_rejects_invalid_json(client, db_session, monkeypatch, tmp_path):
    from app.config import Settings

    monkeypatch.setattr("app.config._base_settings", lambda: Settings(journal_data_dir=str(tmp_path)))
    headers = auth_headers("root", "journal-admins")

    resp = client.post(
        "/admin/settings/google-credential?kind=service_account&acknowledged_shared_credential=true",
        files={"file": ("sa.json", io.BytesIO(b"not json"), "application/json")},
        headers=headers,
    )
    assert resp.status_code == 400


def test_upload_google_credential_rejects_unknown_kind(client, db_session, monkeypatch, tmp_path):
    from app.config import Settings

    monkeypatch.setattr("app.config._base_settings", lambda: Settings(journal_data_dir=str(tmp_path)))
    headers = auth_headers("root", "journal-admins")

    resp = client.post(
        "/admin/settings/google-credential?kind=not-a-real-kind&acknowledged_shared_credential=true",
        files={"file": ("x.json", io.BytesIO(b"{}"), "application/json")},
        headers=headers,
    )
    assert resp.status_code == 400


def test_update_settings_rejects_an_invalid_anthropic_key(client, db_session, monkeypatch, tmp_path):
    from app.config import Settings

    monkeypatch.setattr("app.config._base_settings", lambda: Settings(journal_data_dir=str(tmp_path)))
    _stub_key_check(monkeypatch, valid=False)
    headers = auth_headers("root", "journal-admins")

    resp = client.put("/admin/settings", json={"anthropic_api_key": "sk-bad"}, headers=headers)
    assert resp.status_code == 400
    assert "doesn't look valid" in resp.json()["detail"]

    # Rejected key must not have been saved.
    body = client.get("/admin/settings", headers=headers).json()
    assert body["anthropic_api_key_set"] is False


def test_anthropic_api_status_reports_current_key_validity(client, db_session, monkeypatch, tmp_path):
    from app.config import Settings

    monkeypatch.setattr("app.config._base_settings", lambda: Settings(journal_data_dir=str(tmp_path)))
    _stub_key_check(monkeypatch)
    headers = auth_headers("root", "journal-admins")
    client.put("/admin/settings", json={"anthropic_api_key": "sk-good"}, headers=headers)

    resp = client.get("/admin/settings/anthropic-api-status", headers=headers)
    assert resp.status_code == 200
    assert resp.json()["valid"] is True


def test_anthropic_api_status_with_no_key_set(client, db_session, monkeypatch, tmp_path):
    from app.config import Settings

    monkeypatch.setattr("app.config._base_settings", lambda: Settings(journal_data_dir=str(tmp_path)))
    headers = auth_headers("root", "journal-admins")

    resp = client.get("/admin/settings/anthropic-api-status", headers=headers)
    assert resp.status_code == 200
    assert resp.json()["valid"] is False
