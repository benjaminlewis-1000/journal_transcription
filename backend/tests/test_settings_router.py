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


def test_enabling_transcription_records_an_arm_timestamp(client, db_session, monkeypatch, tmp_path):
    """Drives the Batch API's one-minute arm delay (see
    BATCH_AUTO_SUBMIT_ARM_DELAY_SECONDS) -- an accidental checkbox click
    that's quickly undone should never let an auto-submit tick slip
    through.
    """
    from app.config import Settings

    monkeypatch.setattr("app.config._base_settings", lambda: Settings(journal_data_dir=str(tmp_path)))
    headers = auth_headers("root", "journal-admins")

    resp = client.put("/admin/settings", json={"transcription_enabled": True}, headers=headers)
    assert resp.status_code == 200

    armed_at = None
    import json as _json

    settings_dir = tmp_path / "settings"
    for f in settings_dir.glob("*.json"):
        data = _json.loads(f.read_text())
        if data.get("transcription_enabled"):
            armed_at = data.get("batch_auto_submit_armed_at")
    assert armed_at is not None


def test_disabling_transcription_cancels_in_flight_batches(client, db_session, monkeypatch, tmp_path):
    from app.config import Settings
    from app.models import Batch, Project

    monkeypatch.setattr("app.config._base_settings", lambda: Settings(journal_data_dir=str(tmp_path)))
    headers = auth_headers("root", "journal-admins")
    client.put("/admin/settings", json={"transcription_enabled": True}, headers=headers)

    # Resolve "root"'s actual user id, needed to scope the fake Batch
    # row to the right admin (Project.credential_owner_id).
    me = client.get("/me", headers=headers).json()
    owner_id = me["id"]

    project = Project(name="p", source_type="local", source_path_or_folder_id=str(tmp_path), credential_owner_id=owner_id)
    db_session.add(project)
    db_session.flush()
    batch = Batch(project_id=project.id, api_batch_id="msgbatch_abc", model="claude-sonnet-5-5", status="submitted")
    db_session.add(batch)
    db_session.commit()

    canceled_ids = []
    monkeypatch.setattr(
        "app.services.transcribe.BatchEngine.cancel",
        lambda self, api_batch_id: canceled_ids.append(api_batch_id),
    )

    resp = client.put("/admin/settings", json={"transcription_enabled": False}, headers=headers)
    assert resp.status_code == 200
    assert canceled_ids == ["msgbatch_abc"]
    assert resp.json()["canceled_batches"] == [batch.id]

    # Only asked Anthropic to stop it -- doesn't mark it locally
    # terminal, so the normal poll/collect loop still finishes the job.
    db_session.refresh(batch)
    assert batch.status == "submitted"


def test_cli_heartbeat_interval_round_trips_through_settings(client, db_session, monkeypatch, tmp_path):
    from app.config import Settings

    monkeypatch.setattr("app.config._base_settings", lambda: Settings(journal_data_dir=str(tmp_path)))
    headers = auth_headers("root", "journal-admins")

    resp = client.put("/admin/settings", json={"cli_heartbeat_interval_hours": 12}, headers=headers)
    assert resp.status_code == 200
    assert resp.json()["cli_heartbeat_interval_hours"] == 12

    reread = client.get("/admin/settings", headers=headers).json()
    assert reread["cli_heartbeat_interval_hours"] == 12
    # Internal, worker-written fields are exposed for the Settings page
    # to show, but never settable through this route.
    assert "cli_last_heartbeat_at" in reread
    assert "cli_credential_error" in reread


def test_cli_usage_endpoint_reports_live_counts_and_resets(client, db_session, monkeypatch, tmp_path):
    from app.config import Settings

    monkeypatch.setattr("app.config._base_settings", lambda: Settings(journal_data_dir=str(tmp_path)))
    headers = auth_headers("root", "journal-admins")
    client.put("/admin/settings", json={"cli_max_calls_per_5h": 5, "cli_max_calls_per_day": 20}, headers=headers)

    resp = client.get("/admin/settings/cli-usage", headers=headers)
    assert resp.status_code == 200
    windows = {w["window"]: w for w in resp.json()["windows"]}
    assert windows["5h"]["max"] == 5
    assert windows["5h"]["used"] == 0
    assert windows["day"]["max"] == 20
    assert windows["week"]["max"] is None
    for w in windows.values():
        assert w["resets_at"]


def test_uploading_a_fresh_claude_credential_clears_a_previously_recorded_error(client, db_session, monkeypatch, tmp_path):
    """The setup banner's cli_credential_error shouldn't linger until the
    next heartbeat (up to cli_heartbeat_interval_hours away) once an
    admin has already fixed it by re-uploading -- see the worker's
    run_cli_credential_heartbeat for the other place this gets cleared.
    """
    from app.config import Settings, write_overrides

    monkeypatch.setattr("app.config._base_settings", lambda: Settings(journal_data_dir=str(tmp_path)))
    monkeypatch.setattr("app.config.per_admin_secrets_dir", lambda user_id: tmp_path / "secrets" / user_id)
    headers = auth_headers("root", "journal-admins")
    owner_id = client.get("/me", headers=headers).json()["id"]
    write_overrides({"cli_credential_error": "Not logged in · Please run /login"}, owner_id)
    assert client.get("/admin/settings", headers=headers).json()["cli_credential_error"] is not None

    fake_cred = b'{"claudeAiOauth": {"accessToken": "x"}}'
    resp = client.post(
        "/admin/settings/claude-credential",
        files={"file": ("creds.json", io.BytesIO(fake_cred), "application/json")},
        headers=headers,
    )
    assert resp.status_code == 200

    assert client.get("/admin/settings", headers=headers).json()["cli_credential_error"] is None


def test_claude_cli_check_clears_credential_error_on_success(client, db_session, monkeypatch, tmp_path):
    from app.config import Settings, write_overrides

    monkeypatch.setattr("app.config._base_settings", lambda: Settings(journal_data_dir=str(tmp_path)))
    headers = auth_headers("root", "journal-admins")
    owner_id = client.get("/me", headers=headers).json()["id"]
    cred_file = tmp_path / "claude_creds.json"
    cred_file.write_text("{}")
    write_overrides(
        {"cli_credential_error": "Not logged in · Please run /login", "claude_credentials_file": str(cred_file)}, owner_id
    )

    class _FakeResponse:
        def raise_for_status(self):
            pass

        def json(self):  # claude_cli's /verify: claude -p's raw result
            return {"stdout": '{"is_error": false, "result": "ok"}', "stderr": "", "returncode": 0}

    monkeypatch.setattr("httpx.post", lambda *a, **k: _FakeResponse())

    resp = client.post("/admin/settings/claude-cli/check", headers=headers)
    assert resp.status_code == 200
    assert resp.json()["ok"] is True
    assert client.get("/admin/settings", headers=headers).json()["cli_credential_error"] is None


def test_claude_cli_check_records_credential_error_on_failure(client, db_session, monkeypatch, tmp_path):
    from app.config import Settings, write_overrides

    monkeypatch.setattr("app.config._base_settings", lambda: Settings(journal_data_dir=str(tmp_path)))
    headers = auth_headers("root", "journal-admins")
    owner_id = client.get("/me", headers=headers).json()["id"]
    cred_file = tmp_path / "claude_creds.json"
    cred_file.write_text("{}")
    write_overrides({"claude_credentials_file": str(cred_file)}, owner_id)

    class _FakeResponse:
        def raise_for_status(self):
            pass

        def json(self):  # claude -p reports its errors in stdout, stderr empty
            return {"stdout": '{"is_error": true, "result": "Not logged in · Please run /login"}', "stderr": "", "returncode": 1}

    monkeypatch.setattr("httpx.post", lambda *a, **k: _FakeResponse())

    resp = client.post("/admin/settings/claude-cli/check", headers=headers)
    assert resp.status_code == 200
    assert resp.json()["ok"] is False
    assert client.get("/admin/settings", headers=headers).json()["cli_credential_error"] == "Not logged in · Please run /login"


def test_claude_cli_check_during_a_usage_limit_records_the_limit_not_a_credential_error(client, db_session, monkeypatch, tmp_path):
    """Audit #8: clicking "Check it works" during a plan limit used to
    store the limit as a credential error, pausing cli auto-submit."""
    import json

    from app.config import Settings, get_settings, write_overrides

    monkeypatch.setattr("app.config._base_settings", lambda: Settings(journal_data_dir=str(tmp_path)))
    headers = auth_headers("root", "journal-admins")
    owner_id = client.get("/me", headers=headers).json()["id"]
    cred_file = tmp_path / "claude_creds.json"
    cred_file.write_text("{}")
    write_overrides({"claude_credentials_file": str(cred_file), "cli_credential_error": "heartbeat check failed"}, owner_id)
    limit = json.dumps({"is_error": True, "result": "You've hit your session limit · resets 3pm"})

    class _FakeResponse:
        def raise_for_status(self):
            pass

        def json(self):
            return {"stdout": limit, "stderr": "", "returncode": 1}

    monkeypatch.setattr("httpx.post", lambda *a, **k: _FakeResponse())

    resp = client.post("/admin/settings/claude-cli/check", headers=headers)
    assert resp.status_code == 200
    assert resp.json() == {"ok": False, "detail": "You've hit your session limit · resets 3pm", "usage_limit": True}
    settings = get_settings(owner_id)
    assert settings.cli_credential_error is None
    assert settings.cli_usage_limit_hit_at is not None


# --- audit 2026-12-15 #7: credential paths and app-wide auth fields are
# not editable through PUT /admin/settings, and uploads never write
# outside the uploading admin's own secrets directory.


def test_settings_update_rejects_credential_path_fields(client, db_session, monkeypatch, tmp_path):
    from app.config import Settings

    monkeypatch.setattr("app.config._base_settings", lambda: Settings(journal_data_dir=str(tmp_path)))
    headers = auth_headers("root", "journal-admins")
    before = client.get("/admin/settings", headers=headers).json()
    for field in ("google_service_account_file", "google_oauth_client_secret_file", "google_oauth_token_cache", "claude_credentials_file"):
        resp = client.put("/admin/settings", json={field: str(tmp_path / "journal.db")}, headers=headers)
        assert resp.status_code == 422, field
    after = client.get("/admin/settings", headers=headers).json()
    for field in ("google_service_account_file", "google_oauth_client_secret_file", "google_oauth_token_cache"):
        assert after[field] == before[field]


def test_settings_update_rejects_app_wide_auth_fields(client, db_session, monkeypatch, tmp_path):
    from app.config import Settings, get_settings

    monkeypatch.setattr("app.config._base_settings", lambda: Settings(journal_data_dir=str(tmp_path)))
    headers = auth_headers("root", "journal-admins")
    for field in ("journal_admin_group", "authelia_user_header", "authelia_groups_header", "authelia_email_header"):
        resp = client.put("/admin/settings", json={field: "everyone"}, headers=headers)
        assert resp.status_code == 422, field
    assert get_settings().journal_admin_group == "journal-admins"
    assert not (tmp_path / "settings_overrides.json").exists()
    # Still shown (read-only) on the settings page.
    view = client.get("/admin/settings", headers=headers).json()
    assert view["journal_admin_group"] == "journal-admins"
    assert view["authelia_user_header"]


def test_upload_refuses_a_leftover_path_override_outside_own_secrets_dir(client, db_session, monkeypatch, tmp_path):
    """A per-admin overrides file can still carry a path field from before
    SettingsUpdate stopped accepting them (or from a hand edit) -- the
    upload must not follow it outside this admin's own directory."""
    from app.config import Settings, write_overrides

    monkeypatch.setattr("app.config._base_settings", lambda: Settings(journal_data_dir=str(tmp_path)))
    monkeypatch.setattr("app.config.per_admin_secrets_dir", lambda user_id: tmp_path / "secrets" / user_id)
    headers = auth_headers("root", "journal-admins")
    owner_id = client.get("/me", headers=headers).json()["id"]
    victim = tmp_path / "secrets" / "other-admin" / "google_service_account.json"
    victim.parent.mkdir(parents=True)
    victim.write_text('{"type": "service_account", "project_id": "theirs"}')
    escaping = tmp_path / "secrets" / owner_id / ".." / "other-admin" / "claude_credentials.json"
    write_overrides({"google_service_account_file": str(victim), "claude_credentials_file": str(escaping)}, owner_id)

    resp = client.post(
        "/admin/settings/google-credential?kind=service_account&acknowledged_shared_credential=true",
        files={"file": ("sa.json", io.BytesIO(b'{"type": "service_account", "project_id": "mine"}'), "application/json")},
        headers=headers,
    )
    assert resp.status_code == 400
    assert "theirs" in victim.read_text()

    resp = client.post(
        "/admin/settings/claude-credential",
        files={"file": ("creds.json", io.BytesIO(b'{"claudeAiOauth": {"accessToken": "x"}}'), "application/json")},
        headers=headers,
    )
    assert resp.status_code == 400
    assert not (tmp_path / "secrets" / "other-admin" / "claude_credentials.json").exists()
