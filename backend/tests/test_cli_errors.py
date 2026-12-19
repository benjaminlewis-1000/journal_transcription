"""Reading a claude -p result (app/services/transcribe.py's cli_failure
and is_usage_limit) -- shared by CliEngine, the worker's heartbeat and
Settings' "Check it works" (audit 2026-12-15 #8)."""
import json

import pytest

from app.services.transcribe import cli_failure, is_usage_limit


def _result(stdout="", stderr="", returncode=0):
    return {"stdout": stdout, "stderr": stderr, "returncode": returncode}


def _envelope(text, is_error):
    return json.dumps({"type": "result", "is_error": is_error, "result": text})


def test_a_call_that_worked_has_no_failure():
    assert cli_failure(_result(stdout=_envelope("ok", is_error=False))) is None


def test_claude_s_own_error_comes_from_stdout_when_stderr_is_empty():
    result = _result(stdout=_envelope("Not logged in · Please run /login", is_error=True), returncode=1)
    assert cli_failure(result) == "Not logged in · Please run /login"


def test_an_error_reported_with_exit_code_0_still_counts():
    result = _result(stdout=_envelope("You've hit your session limit · resets 3pm", is_error=True), returncode=0)
    assert cli_failure(result) == "You've hit your session limit · resets 3pm"


def test_stderr_is_used_when_there_is_no_error_envelope():
    assert cli_failure(_result(stdout="", stderr="node: out of memory\n", returncode=134)) == "node: out of memory"


def test_a_failure_with_no_text_anywhere_still_says_something():
    assert cli_failure(_result(returncode=1)) == "claude -p exited with code 1 and no message"


@pytest.mark.parametrize(
    "message",
    [
        # claude 2.1.197's wording, from its binary (2026-12-19)
        "You've hit your session limit · resets 3pm",
        "You've hit your weekly limit · resets Mon 9am",
        "You've hit your Opus limit",
        "You've reached your Fable 5 limit",
        "You're out of extra usage · resets 3pm",
        # claude 2.1.353's additions (2026-12-19)
        "You've hit your limit · resets 3pm",
        "You've hit your usage limit",
        "You've hit your monthly spend limit · /usage-credits to raise it",
        "You're out of usage credits",
        # older wording
        "Claude AI usage limit reached|1734567890",
        "You have hit your usage limit. Try again later.",
        "API Error: rate limit exceeded",
        # a typographic apostrophe
        "You’ve hit your session limit",
    ],
)
def test_plan_limits_are_recognised(message):
    assert is_usage_limit(message)


@pytest.mark.parametrize(
    "message",
    [
        "Not logged in · Please run /login",
        "Invalid API key · Please run /login",
        "Context limit reached",
        "claude -p exited with code 1 and no message",
        "",
        None,
    ],
)
def test_other_failures_are_not_limits(message):
    assert not is_usage_limit(message)
