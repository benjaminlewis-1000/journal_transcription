from datetime import date

from app.models import Entry, EntryPage, Notebook, Page, Project, Scan
from app.services.dates import reflow_inferred_dates
from tests.conftest import TEST_CROP


def _add_entry(db, notebook, seq, date_value, date_source):
    scan = Scan(notebook_id=notebook.id, filename=f"s{seq}.jpg", source_ref=f"/x/s{seq}.jpg", file_hash=f"h{seq}")
    db.add(scan)
    db.flush()
    page = Page(scan_id=scan.id, notebook_id=notebook.id, seq=seq, crop=TEST_CROP, status="reviewed")
    db.add(page)
    db.flush()

    entry = Entry(notebook_id=notebook.id, date=date_value, date_source=date_source, text=f"text {seq}")
    db.add(entry)
    db.flush()
    db.add(EntryPage(entry_id=entry.id, page_id=page.id, order=0))
    db.flush()
    return entry


def test_reflow_propagates_header_date_to_following_inferred_entries(db_session):
    project = Project(name="p", source_type="local", source_path_or_folder_id="/x")
    db_session.add(project)
    db_session.flush()
    notebook = Notebook(project_id=project.id, label="nb", sort_key="nb")
    db_session.add(notebook)
    db_session.flush()

    e0 = _add_entry(db_session, notebook, 0, date(2010, 3, 25), "header")
    e1 = _add_entry(db_session, notebook, 1, None, "inferred")
    e2 = _add_entry(db_session, notebook, 2, None, "inferred")
    db_session.commit()

    reflow_inferred_dates(db_session, notebook.id)

    db_session.refresh(e1)
    db_session.refresh(e2)
    assert e1.date == date(2010, 3, 25)
    assert e2.date == date(2010, 3, 25)


def test_reflow_does_not_cross_a_manual_date(db_session):
    project = Project(name="p", source_type="local", source_path_or_folder_id="/x")
    db_session.add(project)
    db_session.flush()
    notebook = Notebook(project_id=project.id, label="nb", sort_key="nb")
    db_session.add(notebook)
    db_session.flush()

    _add_entry(db_session, notebook, 0, date(2010, 3, 25), "header")
    manual = _add_entry(db_session, notebook, 1, date(2010, 4, 1), "manual")
    inferred = _add_entry(db_session, notebook, 2, None, "inferred")
    db_session.commit()

    reflow_inferred_dates(db_session, notebook.id)

    db_session.refresh(manual)
    db_session.refresh(inferred)
    assert manual.date == date(2010, 4, 1)  # untouched
    assert inferred.date == date(2010, 4, 1)  # inherits from the manual date, not the header before it
