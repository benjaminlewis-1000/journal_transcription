"""CliEngine.transcribe_one was previously untested -- `claude -p
--output-format json` wraps the transcription in a CLI metadata
envelope ({"result": "...", "usage": {...}, ...}), and that "result"
string is itself typically ```json-fenced. Confirmed empirically
against real `claude -p` calls before this test was added.

CliEngine calls the claude_cli service over HTTP (see
app/services/transcribe.py's docstring for why `claude` can never run
as a local subprocess from this image) -- these tests mock httpx.post,
not subprocess. The credential itself is a per-admin uploaded
~/.claude/.credentials.json file (see claude_cli/app.py's docstring for
why this replaced an automated OAuth flow); CliEngine only checks that
file's presence, never its contents.
"""
import json
from types import SimpleNamespace

import pytest

from app.config import Settings
from app.services.transcribe import CliEngine, PageInput, UsageLimitError


def _fake_resp(stdout="", stderr="", returncode=0):
    body = {"stdout": stdout, "stderr": stderr, "returncode": returncode}
    return SimpleNamespace(json=lambda: body, raise_for_status=lambda: None)


def _engine(monkeypatch, tmp_path):
    cred_file = tmp_path / "claude_credentials.json"
    cred_file.write_text('{"claudeAiOauth": {}}')
    fake_settings = lambda user_id=None: Settings(claude_credentials_file=str(cred_file), journal_data_dir=str(tmp_path))  # noqa: E731
    monkeypatch.setattr("app.services.transcribe.get_settings", fake_settings)
    return CliEngine()


def test_engine_requires_an_uploaded_credential(monkeypatch, tmp_path):
    missing = tmp_path / "nope.json"
    fake_settings = lambda user_id=None: Settings(claude_credentials_file=str(missing))  # noqa: E731
    monkeypatch.setattr("app.services.transcribe.get_settings", fake_settings)
    with pytest.raises(RuntimeError):
        CliEngine()


def test_transcribe_one_unwraps_cli_envelope_and_json_fence(monkeypatch, tmp_path):
    envelope = json.dumps({"result": '```json\n{"lines": [{"n": 1, "text": "hello"}]}\n```'})
    engine = _engine(monkeypatch, tmp_path)
    monkeypatch.setattr("app.services.transcribe.httpx.post", lambda *a, **k: _fake_resp(stdout=envelope))

    result = engine.transcribe_one(PageInput(page_id="p1", jpeg=b"jpeg-bytes", languages=[]))

    assert result == {"lines": [{"n": 1, "text": "hello"}]}


def test_transcribe_one_raises_usage_limit_error_on_limit_message(monkeypatch, tmp_path):
    engine = _engine(monkeypatch, tmp_path)
    monkeypatch.setattr(
        "app.services.transcribe.httpx.post",
        lambda *a, **k: _fake_resp(stderr="You have hit your usage limit", returncode=1),
    )

    with pytest.raises(UsageLimitError):
        engine.transcribe_one(PageInput(page_id="p1", jpeg=b"jpeg-bytes", languages=[]))


def test_transcribe_one_falls_back_to_the_stdout_envelope_when_stderr_is_empty(monkeypatch, tmp_path):
    """Confirmed live (2026-12-08): claude -p's real error text for an
    ordinary failure ("Not logged in") lands in the stdout JSON
    envelope's "result" field with stderr completely empty, not in
    stderr -- without this fallback, the resulting RuntimeError message
    is blank and useless.
    """
    engine = _engine(monkeypatch, tmp_path)
    envelope = json.dumps({"is_error": True, "result": "Not logged in · Please run /login"})
    monkeypatch.setattr(
        "app.services.transcribe.httpx.post",
        lambda *a, **k: _fake_resp(stdout=envelope, stderr="", returncode=1),
    )

    with pytest.raises(RuntimeError, match="Not logged in"):
        engine.transcribe_one(PageInput(page_id="p1", jpeg=b"jpeg-bytes", languages=[]))


def test_transcribe_one_raises_usage_limit_error_when_the_message_is_in_stdout_not_stderr(monkeypatch, tmp_path):
    """Same real shape as the fallback test above -- a usage-limit
    message arriving via the stdout envelope (not stderr) must still be
    classified as UsageLimitError, not a generic credential RuntimeError.
    """
    engine = _engine(monkeypatch, tmp_path)
    envelope = json.dumps({"is_error": True, "result": "You have hit your usage limit. Try again later."})
    monkeypatch.setattr(
        "app.services.transcribe.httpx.post",
        lambda *a, **k: _fake_resp(stdout=envelope, stderr="", returncode=1),
    )

    with pytest.raises(UsageLimitError):
        engine.transcribe_one(PageInput(page_id="p1", jpeg=b"jpeg-bytes", languages=[]))


def test_transcribe_one_recognises_the_current_claude_limit_wording(monkeypatch, tmp_path):
    """claude 2.1.197 says "You've hit your session limit", with no
    "usage limit" in it -- the old check filed that as a credential
    error and paused auto-submit (audit #8)."""
    engine = _engine(monkeypatch, tmp_path)
    envelope = json.dumps({"is_error": True, "result": "You've hit your session limit · resets 3pm"})
    monkeypatch.setattr(
        "app.services.transcribe.httpx.post",
        lambda *a, **k: _fake_resp(stdout=envelope, stderr="", returncode=1),
    )

    with pytest.raises(UsageLimitError):
        engine.transcribe_one(PageInput(page_id="p1", jpeg=b"jpeg-bytes", languages=[]))


def test_transcribe_one_saves_the_raw_response_when_it_fails_to_parse(monkeypatch, tmp_path):
    """Confirmed live: a malformed response (an unescaped quote broke JSON
    parsing) used to just vanish once the caller skipped the page -- there
    was no way to actually look at what the model returned afterward.
    """
    data_dir = tmp_path / "data"
    cred_file = tmp_path / "claude_credentials.json"
    cred_file.write_text('{"claudeAiOauth": {}}')
    fake_settings = lambda user_id=None: Settings(  # noqa: E731
        claude_credentials_file=str(cred_file), journal_data_dir=str(data_dir)
    )
    monkeypatch.setattr("app.services.transcribe.get_settings", fake_settings)
    engine = CliEngine()

    broken_text = '{"lines": [{"n": 1, "text": "she said "hi" to me"}]}'  # unescaped quotes
    envelope = json.dumps({"result": broken_text})
    monkeypatch.setattr("app.services.transcribe.httpx.post", lambda *a, **k: _fake_resp(stdout=envelope))

    with pytest.raises(json.JSONDecodeError):
        engine.transcribe_one(PageInput(page_id="p-broken", jpeg=b"jpeg-bytes", languages=[]))

    saved = list((data_dir / "cli_parse_failures").glob("*p-broken.txt"))
    assert len(saved) == 1
    assert saved[0].read_text() == broken_text


def test_transcribe_one_hands_claude_cli_a_picture_file_and_deletes_it_after(monkeypatch, tmp_path):
    """claude -p reads the picture from a file on the shared data volume;
    pictures aren't saved, so CliEngine writes one for the call only."""
    engine = _engine(monkeypatch, tmp_path)
    envelope = json.dumps({"result": '{"lines": []}'})
    seen = {}

    def fake_post(url, json=None, timeout=None):
        seen["path"] = json["image_path"]
        with open(json["image_path"], "rb") as f:
            seen["bytes"] = f.read()
        return _fake_resp(stdout=envelope)

    monkeypatch.setattr("app.services.transcribe.httpx.post", fake_post)
    engine.transcribe_one(PageInput(page_id="p1", jpeg=b"jpeg-bytes", languages=[]))

    assert seen["bytes"] == b"jpeg-bytes"
    assert seen["path"].startswith(str(tmp_path / "tmp") + "/")
    assert list((tmp_path / "tmp").iterdir()) == []
