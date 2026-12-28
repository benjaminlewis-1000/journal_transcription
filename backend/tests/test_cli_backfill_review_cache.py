"""Covers `journal backfill-review-cache` -- the one-time catch-up for
pages that were transcribed and OCR'd before app/services/pages_review.py's
caching existed, and the `--force` path for recomputing pages whose
cache is already populated but stale (the fusion algorithm changed).
"""
import cli
from app.services.ocr_align import pack_word
from app.models import Notebook, OcrRun, Page, PageText, Project, Run, Scan
from tests.conftest import TEST_CROP, add_user, write_test_original

OWNER = "admin-a"


class _NonClosingSession:
    def __init__(self, real):
        self._real = real

    def close(self):
        pass

    def __getattr__(self, name):
        return getattr(self._real, name)


def _make_transcribed_page(db, tmp_path, notebook=None, project=None):
    if project is None:
        project = Project(name="p", source_type="local", source_path_or_folder_id=str(tmp_path), credential_owner_id=add_user(db, OWNER).id)
        db.add(project)
        db.flush()
    if notebook is None:
        notebook = Notebook(project_id=project.id, label="nb", sort_key="nb")
        db.add(notebook)
        db.flush()
    img_path = tmp_path / f"{notebook.id}-p.jpg"
    write_test_original(img_path)
    scan = Scan(notebook_id=notebook.id, filename=img_path.name, source_ref=str(img_path), file_hash=img_path.name)
    db.add(scan)
    db.flush()
    page = Page(scan_id=scan.id, notebook_id=notebook.id, seq=0, side="single", crop=TEST_CROP, status="transcribed")
    db.add(page)
    db.flush()
    raw_json = {"lines": [{"n": 1, "text": "Our large group meeting", "new_paragraph": True}]}
    run = Run(page_id=page.id, engine="cli", model="claude-sonnet-5-5", raw_json=raw_json)
    db.add(run)
    db.flush()
    db.add(PageText(page_id=page.id, run_id=run.id, text="whatever"))
    db.commit()

    ocr_run = OcrRun(page_id=page.id, engine="google_vision", raw_json={})
    db.add(ocr_run)
    db.flush()
    for i, text in enumerate(["Our", "large", "group", "meeting"]):
        x0 = i * 100
        ocr_run.words = [*(ocr_run.words or []), pack_word(text, {"vertices": [{"x": x0, "y": 10}, {"x": x0 + 90, "y": 10}, {"x": x0 + 90, "y": 30}, {"x": x0, "y": 30}]}, para=0)]
    db.commit()
    return project, notebook, page, run


def test_backfill_fills_in_pages_with_no_cache_yet(db_session, tmp_path, monkeypatch):
    monkeypatch.setattr("cli.SessionLocal", lambda: _NonClosingSession(db_session))
    _project, _notebook, page, run = _make_transcribed_page(db_session, tmp_path)
    assert run.line_anchors is None

    cli.backfill_review_cache(project=None, force=False)

    db_session.refresh(run)
    assert run.line_anchors == {"1": 10.0}  # top edge, not the midpoint
    assert run.cached_ocr_run_id is not None


def test_backfill_is_a_cheap_noop_on_an_already_cached_page_without_force(db_session, tmp_path, monkeypatch):
    monkeypatch.setattr("cli.SessionLocal", lambda: _NonClosingSession(db_session))
    _project, _notebook, page, run = _make_transcribed_page(db_session, tmp_path)
    cli.backfill_review_cache(project=None, force=False)
    db_session.refresh(run)
    cached_id = run.cached_ocr_run_id

    import app.services.pages_review as pr

    monkeypatch.setattr(pr, "cluster_rows", lambda *a, **k: (_ for _ in ()).throw(AssertionError("should not recompute")))

    cli.backfill_review_cache(project=None, force=False)
    db_session.refresh(run)
    assert run.cached_ocr_run_id == cached_id


def test_backfill_force_recomputes_an_already_cached_page(db_session, tmp_path, monkeypatch):
    monkeypatch.setattr("cli.SessionLocal", lambda: _NonClosingSession(db_session))
    _project, _notebook, page, run = _make_transcribed_page(db_session, tmp_path)
    cli.backfill_review_cache(project=None, force=False)
    db_session.refresh(run)
    assert run.line_anchors is not None

    calls = []
    import app.services.pages_review as pr

    real_cluster_rows = pr.cluster_rows
    monkeypatch.setattr(pr, "cluster_rows", lambda *a, **k: (calls.append(1), real_cluster_rows(*a, **k))[1])

    cli.backfill_review_cache(project=None, force=True)
    assert len(calls) == 1  # actually recomputed, not skipped


def test_backfill_scoped_to_one_project_leaves_others_untouched(db_session, tmp_path, monkeypatch):
    monkeypatch.setattr("cli.SessionLocal", lambda: _NonClosingSession(db_session))
    project_a, _nb_a, _page_a, run_a = _make_transcribed_page(db_session, tmp_path)
    project_b, _nb_b, _page_b, run_b = _make_transcribed_page(db_session, tmp_path)

    cli.backfill_review_cache(project=project_a.id, force=False)

    db_session.refresh(run_a)
    db_session.refresh(run_b)
    assert run_a.line_anchors is not None
    assert run_b.line_anchors is None


def test_backfill_lines_only_redoes_line_positions_and_leaves_flag_boxes_alone(db_session, tmp_path, monkeypatch):
    """After the way lines are placed changed (audit #30): every page's
    line positions worked out again, its flag boxes exactly as they were,
    and no slow flag search."""
    from app.models import Span

    monkeypatch.setattr("cli.SessionLocal", lambda: _NonClosingSession(db_session))
    _project, _notebook, page, run = _make_transcribed_page(db_session, tmp_path)
    db_session.add(Span(run_id=run.id, line=1, text="large", alts=[], reason="unclear", kind="uncertain"))
    db_session.commit()
    cli.backfill_review_cache(project=None, force=False, lines_only=False)
    db_session.refresh(run)
    span = run.spans[0]
    span.bbox = {"x0": 1, "y0": 2, "x1": 3, "y1": 4}  # stands in for a box an older flag search saved
    run.line_anchors = {"1": 999.0}  # stands in for a line placed the old way
    db_session.commit()

    import app.services.pages_review as pr

    monkeypatch.setattr(pr, "locate_phrase", lambda *a, **k: (_ for _ in ()).throw(AssertionError("no flag search")))
    cli.backfill_review_cache(project=None, force=False, lines_only=True)

    db_session.refresh(run)
    assert run.line_anchors == {"1": 10.0}
    assert run.spans[0].bbox == {"x0": 1, "y0": 2, "x1": 3, "y1": 4}


def test_backfill_lines_only_gives_a_page_out_of_date_anyway_the_full_update(db_session, tmp_path, monkeypatch):
    monkeypatch.setattr("cli.SessionLocal", lambda: _NonClosingSession(db_session))
    _project, _notebook, page, run = _make_transcribed_page(db_session, tmp_path)
    assert run.cached_ocr_run_id is None  # never cached: out of date

    cli.backfill_review_cache(project=None, force=False, lines_only=True)

    db_session.refresh(run)
    assert run.line_anchors == {"1": 10.0}
    assert run.cached_ocr_run_id is not None


def test_backfill_refuses_force_with_lines_only(db_session, tmp_path, monkeypatch):
    import pytest
    import typer

    monkeypatch.setattr("cli.SessionLocal", lambda: _NonClosingSession(db_session))
    with pytest.raises(typer.BadParameter):
        cli.backfill_review_cache(project=None, force=True, lines_only=True)
