from app.models import Notebook, Page, PageText, Project, Run, Scan
from app.services.stitch import stitch_notebook


def _add_page(db, notebook, seq, raw_json, text, status="transcribed"):
    scan = Scan(notebook_id=notebook.id, filename=f"s{seq}.jpg", source_ref=f"/x/s{seq}.jpg", file_hash=f"hash{seq}")
    db.add(scan)
    db.flush()

    page = Page(scan_id=scan.id, notebook_id=notebook.id, seq=seq, image_path=f"/x/p{seq}.jpg", status=status)
    db.add(page)
    db.flush()

    run = Run(page_id=page.id, engine="batch", model="test", raw_json=raw_json)
    db.add(run)
    db.flush()

    db.add(PageText(page_id=page.id, run_id=run.id, text=text))
    db.flush()
    return page


def _setup_notebook(db):
    project = Project(name="Mission", source_type="local", source_path_or_folder_id="/x")
    db.add(project)
    db.flush()
    notebook = Notebook(project_id=project.id, label="nb03", sort_key="nb03")
    db.add(notebook)
    db.flush()
    return notebook


def test_stitch_starts_a_new_entry_on_each_date_header(db_session):
    notebook = _setup_notebook(db_session)
    _add_page(
        db_session, notebook, 0,
        {"date_header": {"iso": "2010-03-25"}, "starts_mid_sentence": False, "ends_mid_sentence": False},
        "First entry text.",
    )
    _add_page(
        db_session, notebook, 1,
        {"date_header": {"iso": "2010-03-26"}, "starts_mid_sentence": False, "ends_mid_sentence": False},
        "Second entry text.",
    )

    entries = stitch_notebook(db_session, notebook)
    assert [e.date.isoformat() if hasattr(e.date, "isoformat") else e.date for e in entries] == ["2010-03-25", "2010-03-26"]
    assert entries[0].date_source == "header"


def test_stitch_joins_sentence_across_a_page_break(db_session):
    notebook = _setup_notebook(db_session)
    _add_page(
        db_session, notebook, 0,
        {"date_header": {"iso": "2010-03-25"}, "starts_mid_sentence": False, "ends_mid_sentence": True},
        "He went out in the",
    )
    _add_page(
        db_session, notebook, 1,
        {"date_header": None, "starts_mid_sentence": True, "ends_mid_sentence": False},
        "rain anyway.",
    )

    entries = stitch_notebook(db_session, notebook)
    assert len(entries) == 1
    assert entries[0].text == "He went out in the rain anyway."


def test_stitch_stops_at_first_unfinished_page(db_session):
    notebook = _setup_notebook(db_session)
    _add_page(db_session, notebook, 0, {"date_header": {"iso": "2010-03-25"}}, "Done page.", status="transcribed")
    _add_page(db_session, notebook, 1, {}, "", status="ready")  # not transcribed yet
    _add_page(db_session, notebook, 2, {"date_header": {"iso": "2010-03-27"}}, "Later page.", status="transcribed")

    entries = stitch_notebook(db_session, notebook)
    # Only the contiguous finished prefix (page 0) should be stitched.
    assert len(entries) == 1
    assert entries[0].text == "Done page."


def test_stitch_is_idempotent_and_rebuilds_from_scratch(db_session):
    from app.models import Entry

    notebook = _setup_notebook(db_session)
    _add_page(db_session, notebook, 0, {"date_header": {"iso": "2010-03-25"}}, "Text v1.")

    stitch_notebook(db_session, notebook)
    assert db_session.query(Entry).count() == 1

    # Fix the page text and re-stitch: should still be exactly one entry, updated.
    page_text = db_session.query(PageText).one()
    page_text.text = "Text v2, corrected."
    db_session.commit()

    stitch_notebook(db_session, notebook)
    assert db_session.query(Entry).count() == 1
    assert db_session.query(Entry).one().text == "Text v2, corrected."
