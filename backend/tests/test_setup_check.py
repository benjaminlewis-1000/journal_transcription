from app.config import Settings
from app.models import Project
from app.services.setup_check import check_setup
from tests.conftest import TEST_CROP, add_user

ADMIN_ID = "admin-1"


def _settings(**overrides):
    base = dict(
        anthropic_api_key="sk-present",
        google_auth_mode="service_account",
        google_service_account_file="/does/not/exist.json",
        google_oauth_token_cache="/does/not/exist.json",
    )
    base.update(overrides)
    return Settings(**base)


def _mock_settings(monkeypatch, **overrides):
    monkeypatch.setattr("app.services.setup_check.get_settings", lambda user_id=None: _settings(**overrides))


def test_no_projects_is_flagged(db_session, monkeypatch):
    _mock_settings(monkeypatch)
    issues = check_setup(db_session, ADMIN_ID)
    assert any(i.id == "no_projects" for i in issues)


def test_someone_elses_projects_dont_count_toward_no_projects(db_session, monkeypatch):
    db_session.add(Project(name="p", source_type="local", source_path_or_folder_id="/x", credential_owner_id=add_user(db_session, "a-different-admin").id))
    db_session.commit()
    _mock_settings(monkeypatch)

    issues = check_setup(db_session, ADMIN_ID)
    assert any(i.id == "no_projects" for i in issues)


def test_local_only_project_never_triggers_a_drive_credential_check(db_session, monkeypatch):
    db_session.add(Project(name="p", source_type="local", source_path_or_folder_id="/x", credential_owner_id=add_user(db_session, ADMIN_ID).id))
    db_session.commit()
    _mock_settings(monkeypatch)

    issues = check_setup(db_session, ADMIN_ID)
    assert not any("google" in i.id for i in issues)
    assert not any(i.id == "no_projects" for i in issues)


def test_drive_project_with_missing_service_account_file_is_an_error(db_session, monkeypatch):
    db_session.add(Project(name="p", source_type="drive", source_path_or_folder_id="folder123", credential_owner_id=add_user(db_session, ADMIN_ID).id))
    db_session.commit()
    _mock_settings(monkeypatch, google_auth_mode="service_account")

    issues = check_setup(db_session, ADMIN_ID)
    drive_issues = [i for i in issues if i.id == "google_service_account_missing"]
    assert len(drive_issues) == 1
    assert drive_issues[0].severity == "error"


def test_drive_project_with_service_account_file_present_is_fine(db_session, monkeypatch, tmp_path):
    key_file = tmp_path / "key.json"
    key_file.write_text("{}")
    db_session.add(Project(name="p", source_type="drive", source_path_or_folder_id="folder123", credential_owner_id=add_user(db_session, ADMIN_ID).id))
    db_session.commit()
    _mock_settings(monkeypatch, google_auth_mode="service_account", google_service_account_file=str(key_file))

    issues = check_setup(db_session, ADMIN_ID)
    assert not any("google" in i.id for i in issues)


def test_drive_project_with_oauth_mode_and_no_cached_token_is_an_error(db_session, monkeypatch):
    db_session.add(Project(name="p", source_type="drive", source_path_or_folder_id="folder123", credential_owner_id=add_user(db_session, ADMIN_ID).id))
    db_session.commit()
    _mock_settings(monkeypatch, google_auth_mode="oauth")

    issues = check_setup(db_session, ADMIN_ID)
    assert any(i.id == "google_oauth_not_authorized" and i.severity == "error" for i in issues)


def test_missing_anthropic_key_is_a_warning_not_an_error(db_session, monkeypatch):
    db_session.add(Project(name="p", source_type="local", source_path_or_folder_id="/x", credential_owner_id=add_user(db_session, ADMIN_ID).id))
    db_session.commit()
    _mock_settings(monkeypatch, anthropic_api_key="")

    issues = check_setup(db_session, ADMIN_ID)
    anthropic_issues = [i for i in issues if i.id == "anthropic_api_key"]
    assert len(anthropic_issues) == 1
    assert anthropic_issues[0].severity == "warning"


def test_vision_disabled_never_triggers_a_credentials_check_without_a_drive_project(db_session, monkeypatch):
    db_session.add(Project(name="p", source_type="local", source_path_or_folder_id="/x", credential_owner_id=add_user(db_session, ADMIN_ID).id))
    db_session.commit()
    _mock_settings(monkeypatch, google_vision_enabled=False, google_service_account_file="/does/not/exist.json")

    issues = check_setup(db_session, ADMIN_ID)
    assert not any("google_service_account" in i.id for i in issues)


def test_vision_enabled_with_no_drive_project_still_checks_the_shared_credential(db_session, monkeypatch):
    db_session.add(Project(name="p", source_type="local", source_path_or_folder_id="/x", credential_owner_id=add_user(db_session, ADMIN_ID).id))
    db_session.commit()
    _mock_settings(monkeypatch, google_vision_enabled=True, google_service_account_file="/does/not/exist.json")

    issues = check_setup(db_session, ADMIN_ID)
    credential_issues = [i for i in issues if i.id == "google_service_account_missing"]
    assert len(credential_issues) == 1
    assert credential_issues[0].severity == "error"


def test_vision_enabled_with_shared_credential_present_is_fine(db_session, monkeypatch, tmp_path):
    key_file = tmp_path / "service_account.json"
    key_file.write_text("{}")
    db_session.add(Project(name="p", source_type="local", source_path_or_folder_id="/x", credential_owner_id=add_user(db_session, ADMIN_ID).id))
    db_session.commit()
    _mock_settings(monkeypatch, google_vision_enabled=True, google_service_account_file=str(key_file))

    issues = check_setup(db_session, ADMIN_ID)
    assert not any("google_service_account" in i.id or "google_oauth" in i.id for i in issues)


def test_inactive_cli_credential_is_flagged_as_an_error(db_session, monkeypatch):
    db_session.add(Project(name="p", source_type="local", source_path_or_folder_id="/x", credential_owner_id=add_user(db_session, ADMIN_ID).id))
    db_session.commit()
    _mock_settings(monkeypatch, cli_credential_error="Not logged in · Please run /login")

    issues = check_setup(db_session, ADMIN_ID)
    cred_issues = [i for i in issues if i.id == "claude_cli_credential_inactive"]
    assert len(cred_issues) == 1
    assert cred_issues[0].severity == "error"
    assert "Not logged in" in cred_issues[0].detail


def test_no_cli_credential_error_recorded_is_fine(db_session, monkeypatch):
    db_session.add(Project(name="p", source_type="local", source_path_or_folder_id="/x", credential_owner_id=add_user(db_session, ADMIN_ID).id))
    db_session.commit()
    _mock_settings(monkeypatch, cli_credential_error=None)

    issues = check_setup(db_session, ADMIN_ID)
    assert not any(i.id == "claude_cli_credential_inactive" for i in issues)


def test_errored_pages_are_flagged_per_project_for_their_own_admin_only(db_session, monkeypatch):
    from app.models import Notebook, Page, Scan

    project_a = Project(name="Mission", source_type="local", source_path_or_folder_id="/a", credential_owner_id=add_user(db_session, ADMIN_ID).id)
    project_b = Project(name="Someone else's", source_type="local", source_path_or_folder_id="/b", credential_owner_id=add_user(db_session, "a-different-admin").id)
    db_session.add_all([project_a, project_b])
    db_session.flush()
    nb_a = Notebook(project_id=project_a.id, label="nb-a", sort_key="nb-a")
    nb_b = Notebook(project_id=project_b.id, label="nb-b", sort_key="nb-b")
    db_session.add_all([nb_a, nb_b])
    db_session.flush()
    for i, (nb, status) in enumerate([(nb_a, "errored"), (nb_a, "errored"), (nb_a, "ready"), (nb_b, "errored")]):
        scan = Scan(notebook_id=nb.id, filename=f"s{i}.jpg", source_ref=f"/x/s{i}.jpg", file_hash=f"h{i}")
        db_session.add(scan)
        db_session.flush()
        db_session.add(Page(scan_id=scan.id, notebook_id=nb.id, seq=i, crop=TEST_CROP, status=status))
    db_session.commit()
    _mock_settings(monkeypatch)

    issues = check_setup(db_session, ADMIN_ID)
    matching = [i for i in issues if i.id == f"transcription_failures_{project_a.id}"]
    assert len(matching) == 1
    assert "2 pages" in matching[0].title
    assert matching[0].action == {"label": "View failed pages", "to": f"/projects/{project_a.id}/failed"}
    # The other admin's own errored page isn't this admin's to see.
    assert not any(i.id == f"transcription_failures_{project_b.id}" for i in issues)


def test_auto_ingest_failure_is_flagged_for_its_own_admin_only(db_session, monkeypatch):
    project_a = Project(
        name="Mission",
        source_type="drive",
        source_path_or_folder_id="folder-a",
        credential_owner_id=add_user(db_session, ADMIN_ID).id,
        last_ingest_error="HttpError 500: Unknown Error",
    )
    project_b = Project(
        name="Someone else's",
        source_type="drive",
        source_path_or_folder_id="folder-b",
        credential_owner_id=add_user(db_session, "a-different-admin").id,
        last_ingest_error="also broken",
    )
    db_session.add_all([project_a, project_b])
    db_session.commit()
    _mock_settings(monkeypatch)

    issues = check_setup(db_session, ADMIN_ID)
    matching = [i for i in issues if i.id == f"auto_ingest_failing_{project_a.id}"]
    assert len(matching) == 1
    assert "500" in matching[0].detail
    assert not any(i.id == f"auto_ingest_failing_{project_b.id}" for i in issues)


def test_no_ingest_error_recorded_is_fine(db_session, monkeypatch):
    db_session.add(
        Project(name="p", source_type="drive", source_path_or_folder_id="folder", credential_owner_id=add_user(db_session, ADMIN_ID).id, last_ingest_error=None)
    )
    db_session.commit()
    _mock_settings(monkeypatch)

    assert not any(i.id.startswith("auto_ingest_failing_") for i in check_setup(db_session, ADMIN_ID))


def test_fully_configured_project_has_no_issues(db_session, monkeypatch, tmp_path):
    key_file = tmp_path / "key.json"
    key_file.write_text("{}")
    db_session.add(Project(name="p", source_type="drive", source_path_or_folder_id="folder123", credential_owner_id=add_user(db_session, ADMIN_ID).id))
    db_session.commit()
    _write_backup_status(tmp_path, ok=True, hours_ago=3)
    _write_worker_heartbeat(tmp_path, minutes_ago=1)
    _mock_settings(monkeypatch, google_service_account_file=str(key_file), journal_data_dir=str(tmp_path))

    assert check_setup(db_session, ADMIN_ID) == []


def _write_worker_heartbeat(data_dir, minutes_ago):
    import json
    from datetime import datetime, timedelta, timezone

    at = (datetime.now(timezone.utc) - timedelta(minutes=minutes_ago)).isoformat()
    (data_dir / "worker_heartbeat.json").write_text(json.dumps({"finished_at": at}))


def _write_backup_status(data_dir, ok, hours_ago, errors=None):
    import json
    from datetime import datetime, timedelta, timezone

    at = (datetime.now(timezone.utc) - timedelta(hours=hours_ago)).isoformat()
    (data_dir / "backup_status.json").write_text(
        json.dumps({"finished_at": at, "ok": ok, "errors": errors or [], "last_success_at": at if ok else None})
    )


def _backup_issues(db_session, monkeypatch, data_dir):
    _mock_settings(monkeypatch, journal_data_dir=str(data_dir))
    return [i for i in check_setup(db_session, ADMIN_ID) if i.id.startswith("backup_")]


def test_a_recent_good_backup_raises_nothing(db_session, monkeypatch, tmp_path):
    _write_backup_status(tmp_path, ok=True, hours_ago=20)
    assert _backup_issues(db_session, monkeypatch, tmp_path) == []


def test_no_backup_recorded_is_a_warning(db_session, monkeypatch, tmp_path):
    [issue] = _backup_issues(db_session, monkeypatch, tmp_path)
    assert (issue.id, issue.severity) == ("backup_never_recorded", "warning")


def test_a_failed_backup_is_an_error_with_its_reason(db_session, monkeypatch, tmp_path):
    import json
    from datetime import datetime, timedelta, timezone

    good = (datetime.now(timezone.utc) - timedelta(days=3)).isoformat()
    (tmp_path / "backup_status.json").write_text(
        json.dumps({"ok": False, "errors": ["db: integrity check failed"], "last_success_at": good})
    )

    [issue] = _backup_issues(db_session, monkeypatch, tmp_path)

    assert (issue.id, issue.severity) == ("backup_failed", "error")
    assert "db: integrity check failed" in issue.detail
    assert "3 days ago" in issue.detail


def test_a_backup_that_stopped_running_is_an_error(db_session, monkeypatch, tmp_path):
    _write_backup_status(tmp_path, ok=True, hours_ago=40)

    [issue] = _backup_issues(db_session, monkeypatch, tmp_path)

    assert (issue.id, issue.severity) == ("backup_stale", "error")
    assert "40 hours ago" in issue.detail


def _project_with_scans(db, count, owner=ADMIN_ID, name="Mission"):
    from app.models import Notebook, Scan

    project = Project(name=name, source_type="drive", source_path_or_folder_id="f", credential_owner_id=add_user(db, owner).id)
    db.add(project)
    db.flush()
    notebook = Notebook(project_id=project.id, label="nb", sort_key="nb")
    db.add(notebook)
    db.flush()
    scans = [
        Scan(notebook_id=notebook.id, filename=f"s{i:02d}.jpg", source_ref=f"/data/originals/{project.id}/s{i:02d}.jpg", file_hash=f"{name}{i}")
        for i in range(count)
    ]
    db.add_all(scans)
    db.commit()
    return project, scans


def test_missing_originals_are_an_error_naming_the_files(db_session, monkeypatch):
    _mock_settings(monkeypatch)
    project, scans = _project_with_scans(db_session, 10)
    scans[3].original_problem = "missing"
    scans[3].original_problem_note = "The file isn't there. Couldn't re-download it from Drive (404)."
    scans[7].original_problem = "changed"
    db_session.commit()

    [issue] = [i for i in check_setup(db_session, ADMIN_ID) if i.id.startswith("originals_")]

    assert issue.severity == "error"
    assert issue.title == "2 original scans in 'Mission' are missing or changed"
    assert "s03.jpg (missing): The file isn't there. Couldn't re-download it from Drive (404)." in issue.detail
    assert "s07.jpg (changed)" in issue.detail
    assert any(project.id in step for step in issue.steps)


def test_many_missing_originals_point_at_the_folder_setting(db_session, monkeypatch):
    _mock_settings(monkeypatch)
    _, scans = _project_with_scans(db_session, 30)
    for scan in scans[:25]:
        scan.original_problem = "missing"
    db_session.commit()

    [issue] = [i for i in check_setup(db_session, ADMIN_ID) if i.id.startswith("originals_")]

    assert issue.title == "25 of 30 original scans in 'Mission' are missing"
    assert any("JOURNAL_ORIGINALS_DIR" in step for step in issue.steps)


def test_only_the_admins_own_projects_originals_are_listed(db_session, monkeypatch):
    _mock_settings(monkeypatch)
    _, theirs = _project_with_scans(db_session, 2, owner="a-different-admin", name="Theirs")
    _project_with_scans(db_session, 2, name="Mine")
    theirs[0].original_problem = "missing"
    db_session.commit()

    assert not [i for i in check_setup(db_session, ADMIN_ID) if i.id.startswith("originals_")]
