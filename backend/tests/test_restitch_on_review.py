"""A review-screen save that leaves a page reviewed re-stitches every
notebook the page is in (routers/pages.py update_text ->
stitch.restitch_in_background), so the reading screen and exports don't
lag behind reviews until someone clicks "Re-stitch"."""
import logging
import sqlite3

from app.models import Entry, Notebook, NotebookPage, Project
from app.services import stitch as stitch_service
from tests.conftest import auth_headers
from tests.test_pages_router import _add_member, _make_page_with_run

EDITOR = "editor-a"


def _save(client, project, page, text, mark_reviewed):
    resp = client.put(
        f"/projects/{project.id}/pages/{page.id}/text",
        json={"lines": [{"n": 1, "text": text, "new_paragraph": True}], "mark_reviewed": mark_reviewed},
        headers=auth_headers(EDITOR),
    )
    assert resp.status_code == 200, resp.text


def _entry_texts(db, notebook_id):
    db.expire_all()
    return [e.text for e in db.query(Entry).filter_by(notebook_id=notebook_id).all()]


def _reviewable_page(db, tmp_path):
    project, page = _make_page_with_run(db, tmp_path, {"lines": [{"n": 1, "text": "original", "new_paragraph": True}]})
    _add_member(db, EDITOR, project.id, "editor")
    return project, page


def test_save_and_mark_reviewed_puts_the_page_into_the_entries(client, db_session, tmp_path):
    project, page = _reviewable_page(db_session, tmp_path)
    assert _entry_texts(db_session, page.notebook_id) == []

    _save(client, project, page, "Reviewed text.", mark_reviewed=True)

    assert _entry_texts(db_session, page.notebook_id) == ["Reviewed text."]


def test_a_later_edit_of_a_reviewed_page_updates_its_entry(client, db_session, tmp_path):
    project, page = _reviewable_page(db_session, tmp_path)
    _save(client, project, page, "First version.", mark_reviewed=True)

    _save(client, project, page, "Corrected version.", mark_reviewed=False)

    assert _entry_texts(db_session, page.notebook_id) == ["Corrected version."]


def test_an_autosave_on_a_page_not_reviewed_yet_does_not_restitch(client, db_session, tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr("app.routers.pages.restitch_in_background", lambda *args: calls.append(args))
    project, page = _reviewable_page(db_session, tmp_path)

    _save(client, project, page, "Half done.", mark_reviewed=False)

    assert calls == []


def test_a_page_pointed_into_another_notebook_restitches_both(client, db_session, tmp_path):
    project, page = _reviewable_page(db_session, tmp_path)
    other_project = Project(name="other", source_type="local", source_path_or_folder_id="/y")
    db_session.add(other_project)
    db_session.flush()
    other = Notebook(project_id=other_project.id, label="other", sort_key="other")
    db_session.add(other)
    db_session.flush()
    db_session.add(NotebookPage(notebook_id=other.id, page_id=page.id, seq=0))
    db_session.commit()

    _save(client, project, page, "Shared page.", mark_reviewed=True)

    assert _entry_texts(db_session, page.notebook_id) == ["Shared page."]
    assert _entry_texts(db_session, other.id) == ["Shared page."]


def test_a_failed_restitch_is_logged_and_the_save_still_succeeds(client, db_session, tmp_path, monkeypatch, caplog):
    def broken(db, notebook, dry_run=False):
        raise RuntimeError("stitch broke")

    monkeypatch.setattr(stitch_service, "stitch_notebook", broken)
    project, page = _reviewable_page(db_session, tmp_path)

    with caplog.at_level(logging.ERROR, logger="journal.stitch"):
        _save(client, project, page, "Saved anyway.", mark_reviewed=True)

    db_session.expire_all()
    assert page.text.text == "Saved anyway."
    assert "re-stitching notebook" in caplog.text


def test_stitch_holds_the_write_lock_while_it_reads_the_pages(db_session, tmp_path, monkeypatch):
    """So two stitches of one notebook (any of the api's processes can run
    one) go one after the other, each reading what the last one wrote."""
    _, page = _make_page_with_run(db_session, tmp_path, {"lines": [{"n": 1, "text": "x", "new_paragraph": True}]})
    path = db_session.get_bind().url.database
    real_read = stitch_service.pages_with_seq_for_notebook
    seen = []

    def read_while_another_writer_tries(db, notebook_id):
        other = sqlite3.connect(path, timeout=0)
        try:
            other.execute("BEGIN IMMEDIATE")
            other.rollback()
            seen.append("another writer got in")
        except sqlite3.OperationalError as exc:
            seen.append(str(exc))
        finally:
            other.close()
        return real_read(db, notebook_id)

    monkeypatch.setattr(stitch_service, "pages_with_seq_for_notebook", read_while_another_writer_tries)
    stitch_service.stitch_notebook(db_session, db_session.get(Notebook, page.notebook_id))

    assert seen == ["database is locked"]
