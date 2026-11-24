"""Exercises `app.auth._verify_with_authelia` directly, unmocked -- the
`client`/`auth_headers` fixtures used everywhere else monkeypatch this
function away (there's no real Authelia to call in tests), so it otherwise
never runs in the suite at all.
"""

import httpx

from app.auth import _verify_with_authelia
from app.config import Settings


class _FakeRequest:
    def __init__(self, cookies: dict):
        self.cookies = cookies


def test_no_session_cookie_fails_closed(monkeypatch):
    monkeypatch.setattr("app.auth.get_settings", lambda: Settings())
    assert _verify_with_authelia(_FakeRequest({})) is None


def test_authelia_unreachable_fails_closed(monkeypatch):
    monkeypatch.setattr("app.auth.get_settings", lambda: Settings())

    def _raise(*args, **kwargs):
        raise httpx.ConnectError("connection refused")

    monkeypatch.setattr("app.auth.httpx.get", _raise)
    assert _verify_with_authelia(_FakeRequest({"authelia_session": "abc"})) is None


def test_non_200_from_authelia_fails_closed(monkeypatch):
    monkeypatch.setattr("app.auth.get_settings", lambda: Settings())
    monkeypatch.setattr(
        "app.auth.httpx.get",
        lambda *a, **k: httpx.Response(401, request=httpx.Request("GET", "http://x")),
    )
    assert _verify_with_authelia(_FakeRequest({"authelia_session": "abc"})) is None


def test_verified_session_returns_authelia_headers(monkeypatch):
    monkeypatch.setattr("app.auth.get_settings", lambda: Settings())
    seen_cookies = {}

    def _fake_get(url, cookies=None, **kwargs):
        seen_cookies.update(cookies or {})
        return httpx.Response(
            200,
            headers={"Remote-User": "ben", "Remote-Groups": "journal-admins,other"},
            request=httpx.Request("GET", url),
        )

    monkeypatch.setattr("app.auth.httpx.get", _fake_get)
    headers = _verify_with_authelia(_FakeRequest({"authelia_session": "my-cookie-value"}))

    assert headers["Remote-User"] == "ben"
    assert headers["Remote-Groups"] == "journal-admins,other"
    assert seen_cookies == {"authelia_session": "my-cookie-value"}
