"""Exercises `app.auth._verify_with_authelia` directly, unmocked -- the
`client`/`auth_headers` fixtures used everywhere else monkeypatch this
function away (there's no real Authelia to call in tests), so it otherwise
never runs in the suite at all. Authelia itself is an httpx MockTransport
behind the real client `_make_authelia_client` builds.
"""

import httpx
import pytest

from app import auth
from app.auth import AUTH_RECHECK_SECONDS, _verify_with_authelia
from app.config import Settings

URL = Settings().authelia_verify_url


class _FakeRequest:
    def __init__(self, cookies: dict, host: str | None = "journal.example.org"):
        self.cookies = cookies
        self.headers = {"host": host} if host else {}


class _Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


@pytest.fixture(autouse=True)
def fresh_state(monkeypatch):
    monkeypatch.setattr("app.auth.get_settings", lambda: Settings())
    monkeypatch.setattr(auth, "_verified", {})
    monkeypatch.setattr(auth, "_client", None)
    clock = _Clock()
    monkeypatch.setattr(auth.time, "monotonic", clock)
    return clock


def _authelia(monkeypatch, handler):
    """Installs a fake Authelia; returns the list of requests it received."""
    calls = []

    def recording(request):
        calls.append(request)
        return handler(request)

    monkeypatch.setattr(auth, "_client", auth._make_authelia_client(httpx.MockTransport(recording)))
    return calls


def _ok(user="ben", groups="journal-admins,other", set_cookie=None):
    def handler(request):
        headers = {"Remote-User": user, "Remote-Groups": groups}
        if set_cookie:
            headers["Set-Cookie"] = set_cookie
        return httpx.Response(200, headers=headers)

    return handler


def test_no_session_cookie_fails_closed(monkeypatch):
    calls = _authelia(monkeypatch, _ok())
    assert _verify_with_authelia(_FakeRequest({})) is None
    assert calls == []


def test_a_request_naming_no_site_fails_closed_without_asking_authelia(monkeypatch):
    calls = _authelia(monkeypatch, _ok())
    assert _verify_with_authelia(_FakeRequest({"authelia_session": "abc"}, host=None)) is None
    assert calls == []


def test_the_check_names_the_site_being_opened(monkeypatch):
    """As nginx's check for the app's page does, so Authelia applies the
    journal's own access rule (audit #34)."""
    calls = _authelia(monkeypatch, _ok())
    _verify_with_authelia(_FakeRequest({"authelia_session": "abc"}))
    assert calls[0].headers["x-original-url"] == "https://journal.example.org/api/"


def test_authelia_unreachable_fails_closed(monkeypatch):
    def _raise(request):
        raise httpx.ConnectError("connection refused")

    _authelia(monkeypatch, _raise)
    assert _verify_with_authelia(_FakeRequest({"authelia_session": "abc"})) is None
    assert auth._verified == {}


def test_non_200_from_authelia_fails_closed_and_is_never_remembered(monkeypatch):
    calls = _authelia(monkeypatch, lambda request: httpx.Response(401))
    assert _verify_with_authelia(_FakeRequest({"authelia_session": "abc"})) is None
    assert _verify_with_authelia(_FakeRequest({"authelia_session": "abc"})) is None
    assert len(calls) == 2  # asked again: a failure is never cached


def test_verified_session_returns_authelia_headers(monkeypatch):
    calls = _authelia(monkeypatch, _ok())
    headers = _verify_with_authelia(_FakeRequest({"authelia_session": "my-cookie-value"}))

    assert headers["Remote-User"] == "ben"
    assert headers["Remote-Groups"] == "journal-admins,other"
    assert calls[0].headers["cookie"] == "authelia_session=my-cookie-value"


def test_a_passed_check_is_trusted_until_the_recheck_window_ends(monkeypatch, fresh_state):
    """Audit 2026-12-15 #14: asking Authelia on every request cost ~270 ms
    each. Within the window the same cookie isn't checked again."""
    calls = _authelia(monkeypatch, _ok())
    request = _FakeRequest({"authelia_session": "abc"})

    assert _verify_with_authelia(request)["Remote-User"] == "ben"
    fresh_state.now += AUTH_RECHECK_SECONDS - 1
    assert _verify_with_authelia(request)["Remote-User"] == "ben"
    assert len(calls) == 1

    fresh_state.now += 2  # window over: ask again
    assert _verify_with_authelia(request)["Remote-User"] == "ben"
    assert len(calls) == 2


def test_a_session_ended_on_authelias_side_is_refused_once_the_window_ends(monkeypatch, fresh_state):
    state = {"valid": True}
    _authelia(monkeypatch, lambda request: _ok()(request) if state["valid"] else httpx.Response(401))
    request = _FakeRequest({"authelia_session": "abc"})
    assert _verify_with_authelia(request) is not None

    state["valid"] = False  # e.g. an admin revoked the session
    fresh_state.now += AUTH_RECHECK_SECONDS + 1
    assert _verify_with_authelia(request) is None
    assert _verify_with_authelia(request) is None  # and it stays refused


def test_two_users_never_get_each_others_identity(monkeypatch):
    users = {"authelia_session=alice-cookie": "alice", "authelia_session=bob-cookie": "bob"}
    calls = _authelia(monkeypatch, lambda request: _ok(user=users[request.headers["cookie"]])(request))

    assert _verify_with_authelia(_FakeRequest({"authelia_session": "alice-cookie"}))["Remote-User"] == "alice"
    assert _verify_with_authelia(_FakeRequest({"authelia_session": "bob-cookie"}))["Remote-User"] == "bob"
    assert _verify_with_authelia(_FakeRequest({"authelia_session": "alice-cookie"}))["Remote-User"] == "alice"
    assert len(calls) == 2


def test_a_cookie_authelia_sets_on_one_check_never_rides_along_on_the_next(monkeypatch):
    """The connection is shared by every request, so its cookie jar must
    never keep anything: user A's check getting a Set-Cookie back can't add
    that cookie to user B's check."""
    calls = _authelia(monkeypatch, _ok(set_cookie="authelia_session=alice-refreshed; Domain=auth.example.com; Path=/"))

    _verify_with_authelia(_FakeRequest({"authelia_session": "alice-cookie"}))
    _verify_with_authelia(_FakeRequest({"authelia_session": "bob-cookie"}))

    assert calls[1].headers["cookie"] == "authelia_session=bob-cookie"
