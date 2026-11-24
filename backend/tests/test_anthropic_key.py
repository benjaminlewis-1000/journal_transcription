import httpx

from app.services.anthropic_key import check_anthropic_key


def test_no_key_configured(monkeypatch):
    assert check_anthropic_key("") == {"valid": False, "detail": "No key configured"}


def test_valid_key(monkeypatch):
    monkeypatch.setattr("httpx.get", lambda *a, **k: httpx.Response(200, request=httpx.Request("GET", "x")))

    assert check_anthropic_key("sk-good") == {"valid": True, "detail": None}


def test_invalid_or_expired_key(monkeypatch):
    monkeypatch.setattr("httpx.get", lambda *a, **k: httpx.Response(401, request=httpx.Request("GET", "x")))

    result = check_anthropic_key("sk-bad")
    assert result["valid"] is False
    assert "expiration" in result["detail"]


def test_network_failure_reported_as_invalid_not_a_crash(monkeypatch):
    def raise_connect_error(*a, **k):
        raise httpx.ConnectError("boom")

    monkeypatch.setattr("httpx.get", raise_connect_error)

    result = check_anthropic_key("sk-whatever")
    assert result["valid"] is False
    assert "Could not reach" in result["detail"]
