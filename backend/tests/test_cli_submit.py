"""Covers `journal submit --engine cli` -- previously untested, which is
how it went unnoticed that this path only ever wrote the bare Run row
and never PageText/Span, so a CLI-transcribed page never actually
showed up properly in the review UI (see
app/services/transcription_results.py).

Also covers --scan (scope to explicit scan ids) and --ignore-enabled-gate
(bypass transcription_enabled for one explicit, human-typed `--engine cli`
invocation) -- added so a handful of manually-adjudicated scans could be
run through `claude -p` without also sweeping in every other
ready+human_reviewed page in the notebook, and without opening the
transcription_enabled gate that the worker's auto-submit tick also
watches (see run_batch_auto_submit in app/worker/worker.py).
"""
import json

import pytest
import typer

from app.config import Settings
from app.models import Notebook, Page, PageText, Project, Scan, Span
from tests.conftest import TEST_CROP, add_user, write_test_original

OWNER = "admin-a"


class _NonClosingSession:
    """cli.submit() calls db.close() in a finally block -- this test
    wants to keep inspecting the same db_session fixture afterward, so
    .close() is a no-op and everything else forwards to the real session.
    """

    def __init__(self, real):
        self._real = real

    def close(self):
        pass

    def __getattr__(self, name):
        return getattr(self._real, name)


def _make_project_with_ready_page(db, tmp_path):
    project = Project(name="p", source_type="local", source_path_or_folder_id=str(tmp_path), credential_owner_id=add_user(db, OWNER).id)
    db.add(project)
    db.flush()
    notebook = Notebook(project_id=project.id, label="nb", sort_key="nb")
    db.add(notebook)
    db.flush()
    img_path = tmp_path / "p0.jpg"
    write_test_original(img_path)
    scan = Scan(notebook_id=notebook.id, filename="p0.jpg", source_ref=str(img_path), file_hash="h0", human_reviewed=True)
    db.add(scan)
    db.flush()
    page = Page(scan_id=scan.id, notebook_id=notebook.id, seq=0, side="single", crop=TEST_CROP, status="ready")
    db.add(page)
    db.commit()
    return project, page


def test_submit_cli_engine_writes_page_text_and_spans(db_session, tmp_path, monkeypatch):
    import cli

    project, page = _make_project_with_ready_page(db_session, tmp_path)
    monkeypatch.setattr("cli.SessionLocal", lambda: _NonClosingSession(db_session))
    (tmp_path / "claude_creds.json").write_text("{}")
    fake_settings = lambda user_id=None: Settings(transcription_enabled=True, batch_min_pages=1, claude_credentials_file=str(tmp_path / "claude_creds.json"))  # noqa: E731
    monkeypatch.setattr("app.services.batch_submit.get_settings", fake_settings)
    monkeypatch.setattr("app.services.transcribe.get_settings", fake_settings)
    monkeypatch.setattr(
        "app.services.transcribe.CliEngine.transcribe_one",
        lambda self, page_input, model=None: {
            "lines": [{"n": 1, "text": "Dear diary", "new_paragraph": True}],
            "uncertain": [{"line": 1, "text": "Dear", "alts": ["Deer"], "reason": "unclear"}],
        },
    )

    cli.submit(
        project=project.id,
        notebook=None,
        engine="cli",
        model="claude-sonnet-5-5",
        force=False,
        scan=None,
        ignore_enabled_gate=False,
    )

    db_session.refresh(page)
    assert page.status == "transcribed"
    page_text = db_session.query(PageText).filter_by(page_id=page.id).one()
    assert page_text.text == "Dear diary"
    spans = [s for s in db_session.query(Span).all() if s.run.page_id == page.id]
    assert len(spans) == 1
    assert spans[0].text == "Dear"
    assert spans[0].alts == ["Deer"]


def test_submit_cli_engine_fires_even_below_the_batch_min_pages_threshold(db_session, tmp_path, monkeypatch):
    """Confirmed live (2026-11-27): an admin with 16 ready+reviewed pages
    and the default batch_min_pages=20 saw the CLI engine never fire at
    all, even with a valid credential and transcription_enabled on --
    the Batch-API-only "don't submit an inefficiently small job"
    threshold was wrongly gating claude -p too, which submits one page
    at a time regardless of how many are ready.
    """
    import cli

    project, page = _make_project_with_ready_page(db_session, tmp_path)
    monkeypatch.setattr("cli.SessionLocal", lambda: _NonClosingSession(db_session))
    (tmp_path / "claude_creds.json").write_text("{}")
    fake_settings = lambda user_id=None: Settings(  # noqa: E731
        transcription_enabled=True, batch_min_pages=20, claude_credentials_file=str(tmp_path / "claude_creds.json")
    )
    monkeypatch.setattr("app.services.batch_submit.get_settings", fake_settings)
    monkeypatch.setattr("app.services.transcribe.get_settings", fake_settings)
    monkeypatch.setattr(
        "app.services.transcribe.CliEngine.transcribe_one",
        lambda self, page_input, model=None: {"lines": [{"n": 1, "text": "x", "new_paragraph": True}], "uncertain": []},
    )

    cli.submit(project=project.id, notebook=None, engine="cli", model="claude-sonnet-5-5", force=False, scan=None, ignore_enabled_gate=False)

    db_session.refresh(page)
    assert page.status == "transcribed"  # not held, despite being the only ready page against a min of 20


def test_submit_cli_engine_scan_scoping_limits_to_named_scans(db_session, tmp_path, monkeypatch):
    import cli

    project, page1 = _make_project_with_ready_page(db_session, tmp_path)
    notebook_id = page1.notebook_id
    img_path2 = tmp_path / "p1.jpg"
    write_test_original(img_path2)
    scan2 = Scan(notebook_id=notebook_id, filename="p1.jpg", source_ref=str(img_path2), file_hash="h1", human_reviewed=True)
    db_session.add(scan2)
    db_session.flush()
    page2 = Page(scan_id=scan2.id, notebook_id=notebook_id, seq=1, side="single", crop=TEST_CROP, status="ready")
    db_session.add(page2)
    db_session.commit()

    monkeypatch.setattr("cli.SessionLocal", lambda: _NonClosingSession(db_session))
    (tmp_path / "claude_creds.json").write_text("{}")
    fake_settings = lambda user_id=None: Settings(transcription_enabled=True, batch_min_pages=1, claude_credentials_file=str(tmp_path / "claude_creds.json"))  # noqa: E731
    monkeypatch.setattr("app.services.batch_submit.get_settings", fake_settings)
    monkeypatch.setattr("app.services.transcribe.get_settings", fake_settings)
    monkeypatch.setattr(
        "app.services.transcribe.CliEngine.transcribe_one",
        lambda self, page_input, model=None: {"lines": [{"n": 1, "text": "x", "new_paragraph": True}], "uncertain": []},
    )

    cli.submit(
        project=project.id,
        notebook=None,
        engine="cli",
        model="claude-sonnet-5-5",
        force=False,
        scan=[page1.scan_id],
        ignore_enabled_gate=False,
    )

    db_session.refresh(page1)
    db_session.refresh(page2)
    assert page1.status == "transcribed"
    assert page2.status == "ready"  # untouched -- not in the --scan list


def test_submit_cli_engine_ignore_enabled_gate_bypasses_disabled_transcription(db_session, tmp_path, monkeypatch):
    import cli

    project, page = _make_project_with_ready_page(db_session, tmp_path)
    monkeypatch.setattr("cli.SessionLocal", lambda: _NonClosingSession(db_session))
    # transcription_enabled=False -- would normally raise TranscriptionDisabledError.
    (tmp_path / "claude_creds.json").write_text("{}")
    fake_settings = lambda user_id=None: Settings(transcription_enabled=False, batch_min_pages=1, claude_credentials_file=str(tmp_path / "claude_creds.json"))  # noqa: E731
    monkeypatch.setattr("app.services.batch_submit.get_settings", fake_settings)
    monkeypatch.setattr("app.services.transcribe.get_settings", fake_settings)
    monkeypatch.setattr(
        "app.services.transcribe.CliEngine.transcribe_one",
        lambda self, page_input, model=None: {"lines": [{"n": 1, "text": "x", "new_paragraph": True}], "uncertain": []},
    )

    cli.submit(
        project=project.id,
        notebook=None,
        engine="cli",
        model="claude-sonnet-5-5",
        force=False,
        scan=None,
        ignore_enabled_gate=True,
    )

    db_session.refresh(page)
    assert page.status == "transcribed"


def test_submit_ignore_enabled_gate_rejected_for_batch_engine(db_session, tmp_path, monkeypatch):
    import cli

    project, _page = _make_project_with_ready_page(db_session, tmp_path)
    monkeypatch.setattr("cli.SessionLocal", lambda: _NonClosingSession(db_session))

    with pytest.raises(typer.Exit):
        cli.submit(
            project=project.id,
            notebook=None,
            engine="batch",
            model=None,
            force=False,
            scan=None,
            ignore_enabled_gate=True,
        )


def test_submit_cli_engine_skips_a_page_with_unparseable_response_and_continues(db_session, tmp_path, monkeypatch):
    """Confirmed live: an occasional malformed response from the model
    itself (an unescaped quote broke JSON parsing) used to crash the
    whole `submit` call and lose track of every page already committed
    before it -- it should instead skip just that one page (left `ready`
    for a later retry) and keep going.
    """
    import cli

    project, page1 = _make_project_with_ready_page(db_session, tmp_path)
    notebook_id = page1.notebook_id
    img_path2 = tmp_path / "p1.jpg"
    write_test_original(img_path2)
    scan2 = Scan(notebook_id=notebook_id, filename="p1.jpg", source_ref=str(img_path2), file_hash="h1", human_reviewed=True)
    db_session.add(scan2)
    db_session.flush()
    page2 = Page(scan_id=scan2.id, notebook_id=notebook_id, seq=1, side="single", crop=TEST_CROP, status="ready")
    db_session.add(page2)
    db_session.commit()

    monkeypatch.setattr("cli.SessionLocal", lambda: _NonClosingSession(db_session))
    (tmp_path / "claude_creds.json").write_text("{}")
    fake_settings = lambda user_id=None: Settings(transcription_enabled=True, batch_min_pages=1, claude_credentials_file=str(tmp_path / "claude_creds.json"))  # noqa: E731
    monkeypatch.setattr("app.services.batch_submit.get_settings", fake_settings)
    monkeypatch.setattr("app.services.transcribe.get_settings", fake_settings)

    def fake_transcribe_one(self, page_input, model=None):
        if page_input.page_id == page1.id:
            raise json.JSONDecodeError("bad json", "doc", 0)
        return {"lines": [{"n": 1, "text": "ok", "new_paragraph": True}], "uncertain": []}

    monkeypatch.setattr("app.services.transcribe.CliEngine.transcribe_one", fake_transcribe_one)

    cli.submit(
        project=project.id,
        notebook=None,
        engine="cli",
        model="claude-sonnet-5-5",
        force=False,
        scan=None,
        ignore_enabled_gate=False,
    )

    db_session.refresh(page1)
    db_session.refresh(page2)
    assert page1.status == "ready"  # skipped, not crashed -- retryable later
    assert page2.status == "transcribed"  # still processed despite page1's failure


def test_submit_cli_engine_stops_cleanly_on_credential_error_instead_of_crashing(db_session, tmp_path, monkeypatch, capsys):
    """Confirmed live (2026-11-27): a stale/missing claude -p credential
    makes `transcribe_one` raise a plain RuntimeError ("Not logged in"),
    which isn't UsageLimitError or a JSON/KeyError -- it used to escape
    this loop entirely and crash the whole submit call (and, in the
    worker's auto-submit tick, the same page every 60s forever, with the
    rest of the backlog never getting a turn). Since audit #9 each failed
    call counts one attempt against its page, which stays `ready` until
    it has used them all, and the reason is shown.
    """
    import cli

    monkeypatch.setattr("app.config.write_overrides", lambda *a, **k: None)
    project, page1 = _make_project_with_ready_page(db_session, tmp_path)
    notebook_id = page1.notebook_id
    img_path2 = tmp_path / "p1.jpg"
    write_test_original(img_path2)
    scan2 = Scan(notebook_id=notebook_id, filename="p1.jpg", source_ref=str(img_path2), file_hash="h1", human_reviewed=True)
    db_session.add(scan2)
    db_session.flush()
    page2 = Page(scan_id=scan2.id, notebook_id=notebook_id, seq=1, side="single", crop=TEST_CROP, status="ready")
    db_session.add(page2)
    db_session.commit()

    monkeypatch.setattr("cli.SessionLocal", lambda: _NonClosingSession(db_session))
    (tmp_path / "claude_creds.json").write_text("{}")
    fake_settings = lambda user_id=None: Settings(transcription_enabled=True, batch_min_pages=1, claude_credentials_file=str(tmp_path / "claude_creds.json"))  # noqa: E731
    monkeypatch.setattr("app.services.batch_submit.get_settings", fake_settings)
    monkeypatch.setattr("app.services.transcribe.get_settings", fake_settings)
    monkeypatch.setattr(
        "app.services.transcribe.CliEngine.transcribe_one",
        lambda self, page_input, model=None: (_ for _ in ()).throw(RuntimeError("claude -p failed: Not logged in · Please run /login")),
    )

    cli.submit(
        project=project.id,
        notebook=None,
        engine="cli",
        model="claude-sonnet-5-5",
        force=False,
        scan=None,
        ignore_enabled_gate=False,
    )

    db_session.refresh(page1)
    db_session.refresh(page2)
    assert (page1.status, page1.transcription_attempts) == ("ready", 1)
    assert (page2.status, page2.transcription_attempts) == ("ready", 1)
    assert "Not logged in" in capsys.readouterr().out


def test_submit_scan_option_rejected_for_batch_engine(db_session, tmp_path, monkeypatch):
    import cli

    project, page = _make_project_with_ready_page(db_session, tmp_path)
    monkeypatch.setattr("cli.SessionLocal", lambda: _NonClosingSession(db_session))

    with pytest.raises(typer.Exit):
        cli.submit(
            project=project.id,
            notebook=None,
            engine="batch",
            model=None,
            force=False,
            scan=[page.scan_id],
            ignore_enabled_gate=False,
        )
