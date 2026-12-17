"""The API is its own only login check: the front gate (frontend/
nginx.conf.template) checks the app shell but not /api/ (audit 2026-12-15
#14 -- it asked Authelia again on every request). So a route that forgot
`get_current_user` (directly, or via require_project_role/require_admin)
would be open to the internet. These fail if one ever does.
"""
import re

from fastapi.routing import APIRoute

from app.auth import get_current_user
from app.main import app

# Routes deliberately reachable without logging in. Keep this tiny.
OPEN_ROUTES = {"/health"}


def _requires_login(dependant) -> bool:
    stack = [dependant]
    while stack:
        d = stack.pop()
        if d.call is get_current_user:
            return True
        stack.extend(d.dependencies)
    return False


def _api_routes():
    return [r for r in app.routes if isinstance(r, APIRoute)]


def test_every_route_but_health_depends_on_get_current_user():
    open_routes = {r.path for r in _api_routes() if not _requires_login(r.dependant)}
    assert open_routes == OPEN_ROUTES


def test_every_route_refuses_a_request_without_a_login(client):
    """Not just declared: actually called, every route and method, with no
    identity -- each must answer 401 before doing anything else."""
    answered = {}
    for route in _api_routes():
        if route.path in OPEN_ROUTES:
            continue
        url = re.sub(r"\{[^}]+\}", "x", route.path)
        for method in route.methods - {"HEAD", "OPTIONS"}:
            answered[f"{method} {route.path}"] = client.request(method, url).status_code
    assert answered and all(code == 401 for code in answered.values()), {k: v for k, v in answered.items() if v != 401}


def test_no_auto_generated_docs_pages(client):
    for path in ("/docs", "/redoc", "/openapi.json"):
        assert client.get(path).status_code == 404
