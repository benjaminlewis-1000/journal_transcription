"""Covers `journal submit --engine cli` -- previously untested, which is
how it went unnoticed that this path only ever wrote the bare Run row
and never PageText/Span, so a CLI-transcribed page never actually
showed up properly in the review UI (see
app/services/transcription_results.py).
"""
from app.config import Settings
from app.models import Notebook, Page, PageText, Project, Scan, Span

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
    project = Project(name="p", source_type="local", source_path_or_folder_id=str(tmp_path), credential_owner_id=OWNER)
    db.add(project)
    db.flush()
    notebook = Notebook(project_id=project.id, label="nb", sort_key="nb")
    db.add(notebook)
    db.flush()
    img_path = tmp_path / "p0.jpg"
    img_path.write_bytes(b"fake-jpeg-bytes")
    scan = Scan(notebook_id=notebook.id, filename="p0.jpg", source_ref=str(img_path), file_hash="h0", human_reviewed=True)
    db.add(scan)
    db.flush()
    page = Page(scan_id=scan.id, notebook_id=notebook.id, seq=0, side="single", image_path=str(img_path), status="ready")
    db.add(page)
    db.commit()
    return project, page


def test_submit_cli_engine_writes_page_text_and_spans(db_session, tmp_path, monkeypatch):
    import cli

    project, page = _make_project_with_ready_page(db_session, tmp_path)
    monkeypatch.setattr("cli.SessionLocal", lambda: _NonClosingSession(db_session))
    fake_settings = lambda user_id=None: Settings(transcription_enabled=True, batch_min_pages=1)  # noqa: E731
    monkeypatch.setattr("app.config.get_settings", fake_settings)
    monkeypatch.setattr("app.services.transcribe.get_settings", fake_settings)
    monkeypatch.setattr(
        "app.services.transcribe.CliEngine.transcribe_one",
        lambda self, page_input, model=None: {
            "lines": [{"n": 1, "text": "Dear diary", "new_paragraph": True}],
            "uncertain": [{"line": 1, "text": "Dear", "alts": ["Deer"], "reason": "unclear"}],
        },
    )

    cli.submit(project=project.id, notebook=None, engine="cli", model="claude-sonnet-5-5", force=False)

    db_session.refresh(page)
    assert page.status == "transcribed"
    page_text = db_session.query(PageText).filter_by(page_id=page.id).one()
    assert page_text.text == "Dear diary"
    spans = [s for s in db_session.query(Span).all() if s.run.page_id == page.id]
    assert len(spans) == 1
    assert spans[0].text == "Dear"
    assert spans[0].alts == ["Deer"]
