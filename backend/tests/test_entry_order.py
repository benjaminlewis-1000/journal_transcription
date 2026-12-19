"""One reading order for the reading screen and every export
(app/services/entry_order.py, audit 2026-12-15 #13)."""
import re
import zipfile

from app.models import Entry, EntryPage, Notebook, Project
from app.services import export as export_service
from app.services.entry_order import notebook_entries
from app.services.stitch import stitch_notebook
from tests.conftest import auth_headers
from tests.test_entries_router import _add_marker, _add_member, _add_page

READING_ORDER = ["Undated", "2010-03-25", "2010-03-26", "2010-03-20"]


def _notebook(db):
    project = Project(name="p", source_type="local", source_path_or_folder_id="/x")
    db.add(project)
    db.flush()
    notebook = Notebook(project_id=project.id, label="nb", sort_key="nb")
    db.add(notebook)
    db.flush()
    return project, notebook


def _stitched_notebook(db):
    """An undated opening page, then a page with two entries on it, then
    an entry dated before both of them (written later, looking back).
    Sorting by date would give 03-20, 03-25, 03-26, then the undated one."""
    project, notebook = _notebook(db)
    _add_page(db, notebook, 0, {"lines": [{"n": 1, "text": "Undated opening."}]}, "Undated opening.")
    both = _add_page(db, notebook, 1, {"lines": [{"n": 1, "text": "Day one."}, {"n": 2, "text": "Day two."}]}, "Day one.\nDay two.")
    _add_marker(db, both, 1, "2010-03-25")
    _add_marker(db, both, 2, "2010-03-26")
    back = _add_page(db, notebook, 2, {"lines": [{"n": 1, "text": "Looking back."}]}, "Looking back.")
    _add_marker(db, back, 1, "2010-03-20")
    stitch_notebook(db, notebook)
    db.commit()
    return project, notebook


def _epub_headings(path):
    with zipfile.ZipFile(path) as z:
        chapters = sorted(n for n in z.namelist() if re.search(r"/(entry|image)_\d+\.xhtml$", n))
        return [re.search(r"<h1>(.*?)</h1>", z.read(n).decode("utf-8")).group(1) for n in chapters]


def test_the_screen_and_every_export_give_the_same_reading_order(client, db_session, tmp_path):
    project, notebook = _stitched_notebook(db_session)
    _add_member(db_session, "viewer-a", project.id, "viewer")

    resp = client.get(f"/projects/{project.id}/notebooks/{notebook.id}/entries", headers=auth_headers("viewer-a"))
    screen = [e["date"] or "Undated" for e in resp.json()]
    markdown = re.findall(r"^## (.+)$", export_service.export_markdown(db_session, notebook, tmp_path / "nb.md").read_text(), re.M)
    text_epub = _epub_headings(export_service.export_epub(db_session, notebook, tmp_path / "t.epub", edition="text"))
    full_epub = _epub_headings(export_service.export_epub(db_session, notebook, tmp_path / "f.epub", edition="full"))

    assert screen == READING_ORDER
    assert markdown == READING_ORDER
    assert text_epub == READING_ORDER
    assert full_epub == READING_ORDER


def test_entries_starting_on_one_page_go_by_the_line_each_starts_on(db_session):
    """Whatever order the database hands the rows back in -- here, the
    lower entry and a page-less one were inserted first."""
    _, notebook = _notebook(db_session)
    page = _add_page(db_session, notebook, 0, {"lines": [{"n": 1, "text": "a"}, {"n": 5, "text": "b"}]}, "a\nb")
    orphan = Entry(notebook_id=notebook.id, text="pages gone")
    lower = Entry(notebook_id=notebook.id, text="lower")
    upper = Entry(notebook_id=notebook.id, text="upper")
    for entry in (orphan, lower, upper):
        db_session.add(entry)
        db_session.flush()
    db_session.add(EntryPage(entry_id=lower.id, page_id=page.id, order=0, start_line=5))
    db_session.add(EntryPage(entry_id=upper.id, page_id=page.id, order=0, start_line=None, end_line=5))
    db_session.commit()

    assert [item.entry.text for item in notebook_entries(db_session, notebook.id).entries] == ["upper", "lower", "pages gone"]
