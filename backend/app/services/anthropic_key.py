"""Validates an Anthropic API key with a free, lightweight call (listing
models costs nothing and needs no completion) rather than letting a bad
or expired key only surface the next time a real batch is submitted.

Raw HTTP, not the `anthropic` SDK: the pinned SDK version in this project
(0.39.0) predates the SDK's `client.models.list()` binding, and jumping to
a current SDK major version is a separate, riskier upgrade (breaking
changes across the Batches API this app also uses) than this check
warrants. This is a narrow, deliberate exception to using the SDK -- see
`app/services/transcribe.py` for where the SDK itself is still used for
everything else.
"""
from __future__ import annotations

import httpx

_MODELS_URL = "https://api.anthropic.com/v1/models?limit=1"
_ANTHROPIC_VERSION = "2023-06-01"


def check_anthropic_key(api_key: str) -> dict:
    if not api_key:
        return {"valid": False, "detail": "No key configured"}

    try:
        resp = httpx.get(
            _MODELS_URL,
            headers={"x-api-key": api_key, "anthropic-version": _ANTHROPIC_VERSION},
            timeout=10.0,
        )
    except httpx.HTTPError as exc:
        return {"valid": False, "detail": f"Could not reach the Anthropic API: {exc}"}

    if resp.status_code == 200:
        return {"valid": True, "detail": None}
    if resp.status_code == 401:
        # Covers both a malformed/revoked key and one past its configured
        # expiration date -- the API returns the same 401 for either, so
        # there's no way to tell them apart without the separate
        # Admin API; either way, the fix is the same: issue a new key.
        return {"valid": False, "detail": "Key is invalid, revoked, or past its expiration date"}
    return {"valid": False, "detail": f"Unexpected response ({resp.status_code})"}
