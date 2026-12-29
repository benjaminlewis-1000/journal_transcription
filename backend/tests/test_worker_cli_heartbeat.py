import json
from datetime import datetime, timedelta

from app.timeutil import utcnow
from app.config import Settings
from app.models import Notebook, Project
from app.worker import worker
from tests.conftest import add_user

OWNER = "admin-a"


class _FakeResponse:
    def __init__(self, body):
        self._body = body

    def raise_for_status(self):
        pass

    def json(self):
        return self._body


def _verify(text, is_error):
    """What claude_cli's /verify returns: claude -p's raw result. Its own
    errors come in the stdout envelope with stderr empty."""
    envelope = json.dumps({"type": "result", "is_error": is_error, "result": text})
    return {"stdout": envelope, "stderr": "", "returncode": 1 if is_error else 0}


def _make_project(db, tmp_path):
    project = Project(name="p", source_type="local", source_path_or_folder_id=str(tmp_path), credential_owner_id=add_user(db, OWNER).id)
    db.add(project)
    db.flush()
    db.add(Notebook(project_id=project.id, label="nb", sort_key="nb"))
    db.commit()
    return project


def _mock_settings(monkeypatch, **overrides):
    monkeypatch.setattr("app.worker.worker.get_settings", lambda user_id=None: Settings(**overrides))
    monkeypatch.setattr("app.config.get_settings", lambda user_id=None: Settings(**overrides))
    monkeypatch.setattr("app.config.write_overrides", lambda *a, **k: None)


def test_heartbeat_skipped_when_no_interval_configured(db_session, tmp_path, monkeypatch):
    _make_project(db_session, tmp_path)
    _mock_settings(monkeypatch, cli_heartbeat_interval_hours=None)
    calls = []
    monkeypatch.setattr("httpx.post", lambda *a, **k: calls.append(1))

    worker.run_cli_credential_heartbeat(db_session)

    assert calls == []


def test_heartbeat_skipped_when_no_credential_file_uploaded(db_session, tmp_path, monkeypatch):
    _make_project(db_session, tmp_path)
    _mock_settings(monkeypatch, cli_heartbeat_interval_hours=24, claude_credentials_file=str(tmp_path / "missing.json"))
    calls = []
    monkeypatch.setattr("httpx.post", lambda *a, **k: calls.append(1))

    worker.run_cli_credential_heartbeat(db_session)

    assert calls == []


def test_heartbeat_skipped_when_not_due_yet(db_session, tmp_path, monkeypatch):
    cred_file = tmp_path / "cred.json"
    cred_file.write_text("{}")
    _make_project(db_session, tmp_path)
    recent = (utcnow() - timedelta(hours=1)).isoformat()
    _mock_settings(
        monkeypatch, cli_heartbeat_interval_hours=24, claude_credentials_file=str(cred_file), cli_last_heartbeat_at=recent
    )
    calls = []
    monkeypatch.setattr("httpx.post", lambda *a, **k: calls.append(1))

    worker.run_cli_credential_heartbeat(db_session)

    assert calls == []


def test_heartbeat_fires_and_clears_a_prior_error_on_ok(db_session, tmp_path, monkeypatch):
    cred_file = tmp_path / "cred.json"
    cred_file.write_text("{}")
    _make_project(db_session, tmp_path)
    old = (utcnow() - timedelta(hours=25)).isoformat()
    _mock_settings(
        monkeypatch,
        cli_heartbeat_interval_hours=24,
        claude_credentials_file=str(cred_file),
        cli_last_heartbeat_at=old,
        cli_credential_error="stale from before",
    )
    monkeypatch.setattr("httpx.post", lambda url, json, timeout: _FakeResponse(_verify("ok", is_error=False)))

    recorded = []
    monkeypatch.setattr("app.config.write_overrides", lambda updates, owner_id=None: recorded.append((updates, owner_id)))

    worker.run_cli_credential_heartbeat(db_session)

    assert any(u.get("cli_credential_error") is None for u, _ in recorded)
    assert any(u.get("cli_usage_limit_hit_at") is None for u, _ in recorded)
    assert all(owner_id == OWNER for _, owner_id in recorded)


def test_heartbeat_records_an_error_when_claude_cli_says_not_ok(db_session, tmp_path, monkeypatch):
    cred_file = tmp_path / "cred.json"
    cred_file.write_text("{}")
    _make_project(db_session, tmp_path)
    _mock_settings(monkeypatch, cli_heartbeat_interval_hours=24, claude_credentials_file=str(cred_file), cli_last_heartbeat_at=None)
    monkeypatch.setattr(
        "httpx.post", lambda url, json, timeout: _FakeResponse(_verify("Not logged in · Please run /login", is_error=True))
    )

    recorded = []
    monkeypatch.setattr("app.config.write_overrides", lambda updates, owner_id=None: recorded.append((updates, owner_id)))

    worker.run_cli_credential_heartbeat(db_session)

    errors = [u["cli_credential_error"] for u, _ in recorded if "cli_credential_error" in u]
    assert errors == ["Not logged in · Please run /login"]


def test_heartbeat_routes_a_usage_limit_response_to_the_cooldown_not_the_credential_error(db_session, tmp_path, monkeypatch):
    """A heartbeat that happens to land during claude -p's real Pro/Max
    5-hour usage window must not get filed as a broken credential --
    that would pause this owner's cli auto-submit on every project
    indefinitely (see run_batch_auto_submit), requiring a manual
    re-upload/"Check it works" even though nothing's actually wrong.
    Audit #8, live 2026-12-18: the limit text came only in stdout, and
    claude 2.1.197 words it "You've hit your session limit", which the old
    "usage limit" check didn't match.
    """
    cred_file = tmp_path / "cred.json"
    cred_file.write_text("{}")
    _make_project(db_session, tmp_path)
    _mock_settings(monkeypatch, cli_heartbeat_interval_hours=24, claude_credentials_file=str(cred_file), cli_last_heartbeat_at=None)
    monkeypatch.setattr(
        "httpx.post", lambda url, json, timeout: _FakeResponse(_verify("You've hit your session limit · resets 3pm", is_error=True))
    )

    recorded = []
    monkeypatch.setattr("app.config.write_overrides", lambda updates, owner_id=None: recorded.append((updates, owner_id)))

    worker.run_cli_credential_heartbeat(db_session)

    assert not any(u.get("cli_credential_error") for u, _ in recorded)
    hit_at = [u["cli_usage_limit_hit_at"] for u, _ in recorded if "cli_usage_limit_hit_at" in u]
    assert len(hit_at) == 1 and hit_at[0] is not None


def test_heartbeat_records_an_error_when_claude_cli_is_unreachable(db_session, tmp_path, monkeypatch):
    cred_file = tmp_path / "cred.json"
    cred_file.write_text("{}")
    _make_project(db_session, tmp_path)
    _mock_settings(monkeypatch, cli_heartbeat_interval_hours=24, claude_credentials_file=str(cred_file), cli_last_heartbeat_at=None)

    def _raise(*a, **k):
        raise ConnectionError("connection refused")

    monkeypatch.setattr("httpx.post", _raise)

    recorded = []
    monkeypatch.setattr("app.config.write_overrides", lambda updates, owner_id=None: recorded.append((updates, owner_id)))

    worker.run_cli_credential_heartbeat(db_session)

    errors = [u["cli_credential_error"] for u, _ in recorded if "cli_credential_error" in u]
    assert len(errors) == 1
    assert "connection refused" in errors[0]


def test_a_usage_limit_clears_a_credential_error_recorded_earlier(db_session, tmp_path, monkeypatch):
    """A limit message means the credential signed in, so a credential
    error recorded before (e.g. by the old misreading of a limit, as
    on 2026-12-18) shouldn't keep cli auto-submit paused."""
    cred_file = tmp_path / "cred.json"
    cred_file.write_text("{}")
    _make_project(db_session, tmp_path)
    _mock_settings(
        monkeypatch,
        cli_heartbeat_interval_hours=24,
        claude_credentials_file=str(cred_file),
        cli_last_heartbeat_at=None,
        cli_credential_error="heartbeat check failed",
    )
    monkeypatch.setattr("httpx.post", lambda url, json, timeout: _FakeResponse(_verify("You've reached your weekly limit", is_error=True)))
    recorded = []
    monkeypatch.setattr("app.config.write_overrides", lambda updates, owner_id=None: recorded.append((updates, owner_id)))

    worker.run_cli_credential_heartbeat(db_session)

    assert [u["cli_credential_error"] for u, _ in recorded if "cli_credential_error" in u] == [None]
    assert any(u.get("cli_usage_limit_hit_at") for u, _ in recorded)
