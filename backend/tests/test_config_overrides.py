from app.config import Settings, get_settings, per_admin_secrets_dir, write_overrides


def test_get_settings_returns_base_when_no_overrides_file(tmp_path, monkeypatch):
    monkeypatch.setattr("app.config._base_settings", lambda: Settings(journal_data_dir=str(tmp_path)))
    settings = get_settings("user-1")
    assert settings.anthropic_api_key == ""
    assert settings.journal_default_engine == "batch"


def test_write_overrides_takes_effect_on_the_very_next_call(tmp_path, monkeypatch):
    monkeypatch.setattr("app.config._base_settings", lambda: Settings(journal_data_dir=str(tmp_path)))

    before = get_settings("user-1")
    assert before.anthropic_api_key == ""

    write_overrides({"anthropic_api_key": "sk-test-1234"}, "user-1")

    after = get_settings("user-1")
    assert after.anthropic_api_key == "sk-test-1234"


def test_write_overrides_merges_rather_than_replacing(tmp_path, monkeypatch):
    monkeypatch.setattr("app.config._base_settings", lambda: Settings(journal_data_dir=str(tmp_path)))

    write_overrides({"anthropic_api_key": "sk-first"}, "user-1")
    write_overrides({"journal_default_model": "claude-opus-5-5"}, "user-1")

    settings = get_settings("user-1")
    assert settings.anthropic_api_key == "sk-first"
    assert settings.journal_default_model == "claude-opus-5-5"


def test_write_overrides_silently_drops_non_editable_fields(tmp_path, monkeypatch):
    monkeypatch.setattr("app.config._base_settings", lambda: Settings(journal_data_dir=str(tmp_path)))

    # journal_database_url is a bootstrap-only field, never admin-editable.
    write_overrides({"journal_database_url": "sqlite:////tmp/evil.db", "anthropic_api_key": "sk-ok"}, "user-1")

    settings = get_settings("user-1")
    assert settings.anthropic_api_key == "sk-ok"
    assert settings.journal_database_url == "sqlite:////data/journal.db"


def test_overrides_are_shared_across_processes_via_the_data_dir(tmp_path, monkeypatch):
    # Simulates api and worker as separate "processes" by resetting the
    # module-level mtime cache between the write and the read, the same
    # way a second process with its own cache would see it.
    import app.config as config_module

    monkeypatch.setattr("app.config._base_settings", lambda: Settings(journal_data_dir=str(tmp_path)))
    write_overrides({"anthropic_api_key": "sk-shared"}, "user-1")

    config_module._overrides_caches.clear()

    assert get_settings("user-1").anthropic_api_key == "sk-shared"


def test_global_fields_apply_with_no_user_id(tmp_path, monkeypatch):
    monkeypatch.setattr("app.config._base_settings", lambda: Settings(journal_data_dir=str(tmp_path)))

    write_overrides({"journal_admin_group": "household-admins"})

    assert get_settings().journal_admin_group == "household-admins"
    # And it's visible to any admin's own scoped call too, not just the global one.
    assert get_settings("user-1").journal_admin_group == "household-admins"


def test_per_admin_fields_are_isolated_between_admins(tmp_path, monkeypatch):
    monkeypatch.setattr("app.config._base_settings", lambda: Settings(journal_data_dir=str(tmp_path)))

    write_overrides({"anthropic_api_key": "sk-admin-a"}, "admin-a")
    write_overrides({"anthropic_api_key": "sk-admin-b"}, "admin-b")

    assert get_settings("admin-a").anthropic_api_key == "sk-admin-a"
    assert get_settings("admin-b").anthropic_api_key == "sk-admin-b"
    # No user_id at all means no per-admin scoping -- falls back to the
    # plain bootstrap default, not either admin's key.
    assert get_settings().anthropic_api_key == ""


def test_per_admin_credential_paths_are_namespaced_by_user_id(tmp_path, monkeypatch):
    monkeypatch.setattr("app.config._base_settings", lambda: Settings(journal_data_dir=str(tmp_path)))

    settings_a = get_settings("admin-a")
    settings_b = get_settings("admin-b")

    assert settings_a.google_service_account_file != settings_b.google_service_account_file
    assert str(per_admin_secrets_dir("admin-a")) in settings_a.google_service_account_file


def test_write_overrides_without_a_user_id_rejects_per_admin_fields(tmp_path, monkeypatch):
    monkeypatch.setattr("app.config._base_settings", lambda: Settings(journal_data_dir=str(tmp_path)))

    try:
        write_overrides({"anthropic_api_key": "sk-oops"})
        assert False, "expected ValueError"
    except ValueError:
        pass


def test_a_damaged_settings_file_is_set_aside_not_overwritten(tmp_path, monkeypatch):
    """Readers keep the last good copy rather than the defaults, and the
    next save keeps the damaged file for recovery by hand (audit #31)."""
    import json

    import app.config as config_module

    monkeypatch.setattr("app.config._base_settings", lambda: Settings(journal_data_dir=str(tmp_path)))
    write_overrides({"anthropic_api_key": "sk-kept", "journal_default_model": "model-x"}, "user-1")
    assert get_settings("user-1").journal_default_model == "model-x"
    path = config_module._per_admin_overrides_path("user-1")
    path.write_text("{not json")

    assert get_settings("user-1").journal_default_model == "model-x"
    write_overrides({"cli_failures_in_a_row": 1}, "user-1")
    assert [p.read_text() for p in path.parent.glob("user-1.json.unreadable-*")] == ["{not json"]
    assert json.loads(path.read_text()) == {"anthropic_api_key": "sk-kept", "journal_default_model": "model-x", "cli_failures_in_a_row": 1}


def test_saving_settings_keeps_the_files_permissions_and_leaves_no_temp_file(tmp_path, monkeypatch):
    import os
    import stat

    import app.config as config_module

    monkeypatch.setattr("app.config._base_settings", lambda: Settings(journal_data_dir=str(tmp_path)))
    write_overrides({"anthropic_api_key": "sk-1"}, "user-1")
    path = config_module._per_admin_overrides_path("user-1")
    assert stat.S_IMODE(path.stat().st_mode) == 0o644  # as Path.write_text made it
    os.chmod(path, 0o600)
    write_overrides({"anthropic_api_key": "sk-2"}, "user-1")
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert get_settings("user-1").anthropic_api_key == "sk-2"
    assert sorted(p.name for p in path.parent.iterdir()) == [".user-1.json.lock", "user-1.json"]
