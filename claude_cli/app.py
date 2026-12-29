"""Isolated service that owns the `claude` CLI binary -- kept out of the
main `api`/`worker` images so neither of those needs Node.js installed
just for this (see app/services/transcribe.py's CliEngine docstring for
why `claude` was never reachable from inside those containers to begin
with: it's a Node CLI, and `/data` is a Docker-managed named volume with
no host path the bare binary could run against anyway).

Credential model: each admin uploads their own `~/.claude/.credentials.json`
(Settings page, same pattern as the Google credential upload) -- produced
by a normal, interactive `claude login` on their own machine. This used to
instead drive `claude setup-token`/`claude auth login` headlessly via a
pty, so the admin never needed a real terminal at all -- dropped because
both of those turned out to be broken upstream in live testing (the
former issues a token every real call then 401s on; the latter fails the
code exchange itself with an opaque 400). See CLAUDE.md's "claude -p
engine currently blocked" note. A real terminal login, done once, is the
only path confirmed to actually work, so uploading its result is what
this builds around instead of trying to automate the login itself.

Per-admin credentials are mounted read-only at /secrets/<owner_id>/
claude_credentials.json (api's settings router writes them there) --
`_home_dir_for` stages each into its own HOME so `claude`'s normal
credential-file lookup (~/.claude/.credentials.json) just works.

Every call runs in its own dedicated, fixed project directory (one per
owner_id, not shared with this service's own /app) rather than wherever
the service process happens to be, and every call's session/project
history is wiped from HOME immediately afterward, keeping only the
credential file -- otherwise `claude` happily accumulates a project
history entry under ~/.claude/projects/ (plus history.jsonl,
shell-snapshots/, etc.) for every single page, forever, which was never
useful here (each transcription is independent -- there's no reason for
one page's call to carry any session state into the next) and would
otherwise grow unbounded with page volume.
"""
from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

app = FastAPI()

SECRETS_ROOT = Path("/secrets")
DATA_ROOT = Path("/data")
HOMES_ROOT = Path("/tmp/claude_homes")
PROJECTS_ROOT = Path("/tmp/claude_projects")


def _home_dir_for(owner_id: str) -> Path:
    """Stages this admin's uploaded credential into its own HOME dir where
    `claude` will find it (~/.claude/.credentials.json) -- but only
    (re-)copies it when the uploaded source is newer than what's already
    staged. `claude` itself may rewrite .credentials.json mid-call with a
    freshly-refreshed access token (refresh tokens can be one-time-use);
    unconditionally overwriting from the read-only source every call
    would silently discard that refresh and could break auth on a later
    call. Comparing mtimes means a genuine re-upload (e.g. the admin ran
    `claude login` again) still gets picked up, while an internal refresh
    in between is left alone.
    """
    src = SECRETS_ROOT / owner_id / "claude_credentials.json"
    if not src.exists():
        raise HTTPException(status_code=400, detail=f"No claude credential uploaded for owner {owner_id}")

    home = HOMES_ROOT / owner_id
    claude_dir = home / ".claude"
    claude_dir.mkdir(parents=True, exist_ok=True)
    dest = claude_dir / ".credentials.json"
    if not dest.exists() or src.stat().st_mtime > dest.stat().st_mtime:
        shutil.copyfile(src, dest)
    return home


def _project_dir_for(owner_id: str) -> Path:
    d = PROJECTS_ROOT / owner_id
    d.mkdir(parents=True, exist_ok=True)
    return d


def _clear_session_history(home: Path) -> None:
    """Keeps only .claude/.credentials.json -- everything else `claude`
    writes under HOME (project/session history, shell snapshots, caches)
    gets wiped after every call. Safe even mid-refresh: this runs after
    the subprocess has already exited, so whatever it last wrote to
    .credentials.json is what gets preserved.
    """
    cred = home / ".claude" / ".credentials.json"
    saved = cred.read_bytes() if cred.exists() else None
    shutil.rmtree(home, ignore_errors=True)
    if saved is not None:
        claude_dir = home / ".claude"
        claude_dir.mkdir(parents=True, exist_ok=True)
        cred.write_bytes(saved)


def _picture_folder(image_path: str) -> Path:
    """The one folder claude -p may read for a transcription: the picture's
    own. A cut picture is alone in a folder of its own under /data/tmp, and
    an original read in place is in its project's originals folder. It used
    to be all of /data, the database and the settings files with API keys
    included (audit #36)."""
    folder = Path(image_path).resolve().parent
    if folder.parent not in (DATA_ROOT / "tmp", DATA_ROOT / "originals"):
        raise HTTPException(status_code=400, detail="The picture must be in /data/tmp/<its folder>/ or /data/originals/<project>/.")
    return folder


def _run_claude(owner_id: str, prompt: str, model: str | None, timeout: int, read_folder: Path | None = None) -> dict:
    home = _home_dir_for(owner_id)
    project_dir = _project_dir_for(owner_id)
    # `claude -p` refuses to read files outside directories it's been
    # explicitly granted (confirmed live: it declined to read a page
    # image under /data with "read permission for that path hasn't been
    # granted" rather than erroring or prompting, since -p has no TTY to
    # prompt on), so the picture's folder is granted -- that one only
    # (`_picture_folder`).
    cmd = ["claude", "-p", prompt, "--output-format", "json"]
    if read_folder is not None:
        cmd += ["--add-dir", str(read_folder)]
    if model:
        cmd += ["--model", model]
    env = {**os.environ, "HOME": str(home)}
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, env=env, cwd=str(project_dir))
        return {"stdout": proc.stdout, "stderr": proc.stderr, "returncode": proc.returncode}
    finally:
        _clear_session_history(home)


class TranscribeIn(BaseModel):
    owner_id: str
    prompt: str
    image_path: str
    model: str | None = None


@app.post("/transcribe")
def transcribe(body: TranscribeIn):
    return _run_claude(body.owner_id, f"{body.prompt}\n\nImage file: {body.image_path}", body.model, timeout=120, read_folder=_picture_folder(body.image_path))


class VerifyIn(BaseModel):
    owner_id: str


@app.post("/verify")
def verify(body: VerifyIn):
    """A real (cheap) call, not just a credential-file-exists check --
    `claude auth status` alone isn't trustworthy here: the setup-token bug
    this replaced showed "logged in" while every real call still 401'd.

    Returns claude -p's raw result, like /transcribe. The api decides
    what it means (app/services/transcribe.py's cli_failure and
    record_cli_check), so a failure is read one way everywhere. This used
    to pass back only stderr, which is empty for claude -p's own errors,
    so a usage limit reached the api as a blank "credential problem"
    (audit 2026-12-15 #8).
    """
    return _run_claude(body.owner_id, "Reply with exactly one word: ok", model=None, timeout=30)


@app.get("/health")
def health():
    return {"ok": True}
