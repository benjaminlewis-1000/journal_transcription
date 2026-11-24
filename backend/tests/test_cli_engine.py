"""CliEngine.transcribe_one was previously untested -- `claude -p
--output-format json` wraps the transcription in a CLI metadata
envelope ({"result": "...", "usage": {...}, ...}), and that "result"
string is itself typically ```json-fenced. Confirmed empirically
against real `claude -p` calls before this test was added.
"""
import json
from types import SimpleNamespace

from app.services.transcribe import CliEngine, PageInput, UsageLimitError


def _fake_proc(stdout="", stderr="", returncode=0):
    return SimpleNamespace(stdout=stdout, stderr=stderr, returncode=returncode)


def test_transcribe_one_unwraps_cli_envelope_and_json_fence(monkeypatch):
    envelope = json.dumps({"result": '```json\n{"lines": [{"n": 1, "text": "hello"}]}\n```'})
    monkeypatch.setattr("app.services.transcribe.subprocess.run", lambda *a, **k: _fake_proc(stdout=envelope))

    engine = CliEngine()
    result = engine.transcribe_one(PageInput(page_id="p1", image_path="/x.jpg", languages=[]))

    assert result == {"lines": [{"n": 1, "text": "hello"}]}


def test_transcribe_one_raises_usage_limit_error_on_limit_message(monkeypatch):
    monkeypatch.setattr(
        "app.services.transcribe.subprocess.run",
        lambda *a, **k: _fake_proc(stderr="You have hit your usage limit", returncode=1),
    )

    engine = CliEngine()
    try:
        engine.transcribe_one(PageInput(page_id="p1", image_path="/x.jpg", languages=[]))
        assert False, "expected UsageLimitError"
    except UsageLimitError:
        pass
