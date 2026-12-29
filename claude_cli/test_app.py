"""Tests for claude_cli/app.py. Run from claude_cli/ with any Python that has
fastapi (the backend's venv does): `python -m pytest -q test_app.py`. claude
itself never runs: subprocess.run is replaced."""
import subprocess

import pytest
from fastapi.testclient import TestClient

import app as claude_app


@pytest.fixture()
def calls(monkeypatch, tmp_path):
    monkeypatch.setattr(claude_app, "SECRETS_ROOT", tmp_path / "secrets")
    monkeypatch.setattr(claude_app, "HOMES_ROOT", tmp_path / "homes")
    monkeypatch.setattr(claude_app, "PROJECTS_ROOT", tmp_path / "projects")
    (tmp_path / "secrets" / "owner-1").mkdir(parents=True)
    (tmp_path / "secrets" / "owner-1" / "claude_credentials.json").write_text("{}")
    seen = []

    def run(cmd, **kwargs):
        seen.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, stdout="{}", stderr="")

    monkeypatch.setattr(claude_app.subprocess, "run", run)
    return seen


def _transcribe(image_path):
    return TestClient(claude_app.app).post("/transcribe", json={"owner_id": "owner-1", "prompt": "p", "image_path": image_path})


@pytest.mark.parametrize("image_path, folder", [("/data/tmp/abc123/page.jpg", "/data/tmp/abc123"), ("/data/originals/project-1/x.jpg", "/data/originals/project-1")])
def test_a_transcription_may_read_only_the_pictures_own_folder(calls, image_path, folder):
    """It used to be all of /data: the database and the settings files with
    API keys included (audit #36)."""
    assert _transcribe(image_path).status_code == 200
    cmd = calls[0]
    assert cmd.count("--add-dir") == 1 and cmd[cmd.index("--add-dir") + 1] == folder


@pytest.mark.parametrize("image_path", ["/data/journal.db", "/data/settings/owner-1.json", "/data/tmp/x.jpg", "/data/originals/x.jpg", "/data/tmp/abc/../../settings/x.json", "/etc/passwd"])
def test_a_picture_anywhere_else_is_refused_before_claude_runs(calls, image_path):
    assert (_transcribe(image_path).status_code, calls) == (400, [])


def test_the_credential_check_reads_no_files(calls):
    assert TestClient(claude_app.app).post("/verify", json={"owner_id": "owner-1"}).status_code == 200
    assert "--add-dir" not in calls[0]
