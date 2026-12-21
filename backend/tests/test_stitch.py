from datetime import date

from app.models import DateMarker, Notebook, Page, PageText, Project, Run, Scan
from app.services.stitch import stitch_notebook
from tests.conftest import TEST_CROP


def _add_page(db, notebook, seq, raw_json, text, status="reviewed"):
    scan = Scan(notebook_id=notebook.id, filename=f"s{seq}.jpg", source_ref=f"/x/s{seq}.jpg", file_hash=f"hash{seq}")
    db.add(scan)
    db.flush()

    page = Page(scan_id=scan.id, notebook_id=notebook.id, seq=seq, crop=TEST_CROP, status=status)
    db.add(page)
    db.flush()

    run = Run(page_id=page.id, engine="batch", model="test", raw_json=raw_json)
    db.add(run)
    db.flush()

    db.add(PageText(page_id=page.id, run_id=run.id, text=text))
    db.flush()
    return page


def _add_marker(db, page, line_n, iso, raw_text=None):
    db.add(DateMarker(page_id=page.id, line_n=line_n, date=date.fromisoformat(iso), raw_text=raw_text))
    db.flush()


def _setup_notebook(db):
    project = Project(name="Mission", source_type="local", source_path_or_folder_id="/x")
    db.add(project)
    db.flush()
    notebook = Notebook(project_id=project.id, label="nb03", sort_key="nb03")
    db.add(notebook)
    db.flush()
    return notebook


def test_stitch_starts_a_new_entry_on_each_date_marker(db_session):
    notebook = _setup_notebook(db_session)
    p0 = _add_page(
        db_session, notebook, 0,
        {"lines": [{"n": 1, "text": "First entry text."}], "starts_mid_sentence": False, "ends_mid_sentence": False},
        "First entry text.",
    )
    _add_marker(db_session, p0, 1, "2010-03-25")
    p1 = _add_page(
        db_session, notebook, 1,
        {"lines": [{"n": 1, "text": "Second entry text."}], "starts_mid_sentence": False, "ends_mid_sentence": False},
        "Second entry text.",
    )
    _add_marker(db_session, p1, 1, "2010-03-26")

    entries = stitch_notebook(db_session, notebook)
    assert [e.date.isoformat() for e in entries] == ["2010-03-25", "2010-03-26"]
    assert entries[0].date_source == "manual"


def test_stitch_splits_a_single_page_into_multiple_entries(db_session):
    """A page can carry more than one date change -- the top continues
    the previous entry, a marker partway down starts a new one, and a
    second marker further down starts yet another, all on one page.
    """
    notebook = _setup_notebook(db_session)
    p0 = _add_page(
        db_session, notebook, 0,
        {"lines": [{"n": 1, "text": "Tail of yesterday."}]},
        "Tail of yesterday.",
    )
    _add_marker(db_session, p0, 1, "2010-03-25")

    lines = [
        {"n": 1, "text": "Still the 25th."},
        {"n": 2, "text": "Now the 26th starts."},
        {"n": 3, "text": "And the 27th starts here."},
    ]
    p1 = _add_page(db_session, notebook, 1, {"lines": lines}, "unused")
    _add_marker(db_session, p1, 2, "2010-03-26")
    _add_marker(db_session, p1, 3, "2010-03-27")

    entries = stitch_notebook(db_session, notebook)
    assert [e.date.isoformat() for e in entries] == ["2010-03-25", "2010-03-26", "2010-03-27"]
    assert entries[0].text == "Tail of yesterday. Still the 25th."
    assert entries[1].text == "Now the 26th starts."
    assert entries[2].text == "And the 27th starts here."


def test_stitch_joins_sentence_across_a_page_break(db_session):
    notebook = _setup_notebook(db_session)
    p0 = _add_page(
        db_session, notebook, 0,
        {"lines": [{"n": 1, "text": "He went out in the"}], "starts_mid_sentence": False, "ends_mid_sentence": True},
        "He went out in the",
    )
    _add_marker(db_session, p0, 1, "2010-03-25")
    _add_page(
        db_session, notebook, 1,
        {"lines": [{"n": 1, "text": "rain anyway."}], "starts_mid_sentence": True, "ends_mid_sentence": False},
        "rain anyway.",
    )

    entries = stitch_notebook(db_session, notebook)
    assert len(entries) == 1
    assert entries[0].text == "He went out in the rain anyway."


def test_stitch_skips_an_unreviewed_page_without_blocking_later_pages(db_session):
    # Only human-reviewed pages ever get stitched -- a page that's still
    # "ready"/"submitted", or even machine-"transcribed" but not yet
    # reviewed, is skipped over rather than blocking every later page in
    # the notebook (the old behavior: a stuck page -- e.g. an empty/
    # failed batch run that never advances past "ready" -- silently
    # held the whole notebook's reading hostage forever).
    notebook = _setup_notebook(db_session)
    p0 = _add_page(db_session, notebook, 0, {"lines": [{"n": 1, "text": "Done page."}]}, "Done page.")
    _add_marker(db_session, p0, 1, "2010-03-25")
    _add_page(db_session, notebook, 1, {}, "", status="ready")  # stuck -- never transcribed
    _add_page(db_session, notebook, 2, {"lines": [{"n": 1, "text": "Not reviewed yet."}]}, "Not reviewed yet.", status="transcribed")
    p3 = _add_page(db_session, notebook, 3, {"lines": [{"n": 1, "text": "Later page."}]}, "Later page.")
    _add_marker(db_session, p3, 1, "2010-03-27")

    entries = stitch_notebook(db_session, notebook)
    assert [e.text for e in entries] == ["Done page.", "Later page."]


def test_stitch_skips_a_deferred_page_without_blocking_later_pages(db_session):
    # A deferred page (a cover/doodle a human marked "don't transcribe" --
    # see Page.deferred) never reaches "reviewed" status, since nothing
    # ever submits it -- same skip-not-block behavior as any other
    # unreviewed page above, just via a different reason for never
    # reaching "reviewed".
    notebook = _setup_notebook(db_session)
    p0 = _add_page(db_session, notebook, 0, {"lines": [{"n": 1, "text": "Done page."}]}, "Done page.")
    _add_marker(db_session, p0, 1, "2010-03-25")
    cover = _add_page(db_session, notebook, 1, {}, "", status="ready")
    cover.deferred = True
    p2 = _add_page(db_session, notebook, 2, {"lines": [{"n": 1, "text": "Later page."}]}, "Later page.")
    _add_marker(db_session, p2, 1, "2010-03-27")

    entries = stitch_notebook(db_session, notebook)
    assert [e.text for e in entries] == ["Done page.", "Later page."]


def test_stitch_records_page_breaks_for_assessment(db_session):
    # Assessment-only (Entry.page_breaks) -- lets the reading screen show
    # where one page's contribution ends and the next begins, e.g. to
    # sanity-check an inferred date. Page 1 has no marker of its own, so
    # it just extends page 0's entry -- the break should land right at
    # the join between their two texts.
    notebook = _setup_notebook(db_session)
    p0 = _add_page(db_session, notebook, 0, {"lines": [{"n": 1, "text": "First page text."}]}, "First page text.")
    _add_marker(db_session, p0, 1, "2010-03-25")
    _add_page(db_session, notebook, 1, {"lines": [{"n": 1, "text": "Second page text."}]}, "Second page text.")

    entries = stitch_notebook(db_session, notebook)
    assert len(entries) == 1
    assert entries[0].text == "First page text. Second page text."
    assert entries[0].page_breaks == [{"offset": 17, "page_seq": 1}]  # right after "First page text. "


def test_stitch_page_breaks_are_empty_for_a_single_page_entry(db_session):
    notebook = _setup_notebook(db_session)
    p0 = _add_page(db_session, notebook, 0, {"lines": [{"n": 1, "text": "Just one page."}]}, "Just one page.")
    _add_marker(db_session, p0, 1, "2010-03-25")

    entries = stitch_notebook(db_session, notebook)
    assert entries[0].page_breaks == []


def test_stitch_still_records_a_page_break_for_a_mid_sentence_join(db_session):
    # A sentence continuing across a page break joins with a space, not
    # a line break -- but the second page still gets its own EntryPage
    # row and its own page_breaks entry, right where its (lstripped)
    # text begins. Previously the two pages' text got collapsed into a
    # single segment, silently losing the second page's own identity --
    # confirmed on a real page (Journal 1) where that left a genuinely
    # consecutive, reviewed page with no EntryPage and no page-break
    # marker at all.
    notebook = _setup_notebook(db_session)
    p0 = _add_page(
        db_session, notebook, 0,
        {"lines": [{"n": 1, "text": "He went out in the"}], "starts_mid_sentence": False, "ends_mid_sentence": True},
        "He went out in the",
    )
    _add_marker(db_session, p0, 1, "2010-03-25")
    _add_page(
        db_session, notebook, 1,
        {"lines": [{"n": 1, "text": "rain anyway."}], "starts_mid_sentence": True, "ends_mid_sentence": False},
        "rain anyway.",
    )

    entries = stitch_notebook(db_session, notebook)
    assert entries[0].text == "He went out in the rain anyway."
    assert entries[0].page_breaks == [{"offset": 19, "page_seq": 1}]  # right after "He went out in the "

    pages_in_order = [ep.page_id for ep in sorted(entries[0].entry_pages, key=lambda ep: ep.order)]
    assert len(pages_in_order) == 2  # both pages tracked, not collapsed into one


def test_stitch_splits_a_new_entry_across_a_gap_in_stitched_pages(db_session):
    # Reproduces a real page (Journal 1): page 0 is reviewed with no
    # marker of its own (an undated opening -- "USA", "July 4", etc),
    # page 1 is skipped (not yet reviewed), page 2 is reviewed with no
    # marker either. Page 2's text has nothing to do with page 0's --
    # merging them into one entry just because page 1 was invisible to
    # this walk would silently imply continuity that was never verified.
    notebook = _setup_notebook(db_session)
    _add_page(db_session, notebook, 0, {"lines": [{"n": 1, "text": "USA. July 4."}]}, "USA. July 4.")
    _add_page(db_session, notebook, 1, {}, "", status="ready")  # not reviewed yet
    _add_page(db_session, notebook, 2, {"lines": [{"n": 1, "text": "Unrelated later page."}]}, "Unrelated later page.")

    entries = stitch_notebook(db_session, notebook)
    assert [e.text for e in entries] == ["USA. July 4.", "Unrelated later page."]


def test_stitch_does_not_split_consecutive_pages_with_no_gap(db_session):
    # Sanity check for the fix above: two genuinely back-to-back pages
    # (no skipped page between them) still merge into one entry as
    # before.
    notebook = _setup_notebook(db_session)
    _add_page(db_session, notebook, 0, {"lines": [{"n": 1, "text": "First page."}]}, "First page.")
    _add_page(db_session, notebook, 1, {"lines": [{"n": 1, "text": "Second page."}]}, "Second page.")

    entries = stitch_notebook(db_session, notebook)
    assert [e.text for e in entries] == ["First page. Second page."]


def test_stitch_does_not_forward_fill_a_date_across_a_gap(db_session):
    # Reproduces a real page (Journal 1): a marker gives page 0 a real
    # date, page 1 is skipped (not yet reviewed), and page 2 (no marker
    # of its own) is about something else entirely ("fireworks...
    # including 4th of July") that has nothing to do with the date on
    # page 0. Forward-filling page 0's date onto it anyway was wrong --
    # there's no way to know it's really the same day once something
    # unverified sits in between, so it should stay undated instead.
    notebook = _setup_notebook(db_session)
    p0 = _add_page(db_session, notebook, 0, {"lines": [{"n": 1, "text": "Dated page."}]}, "Dated page.")
    _add_marker(db_session, p0, 1, "2009-06-26")
    _add_page(db_session, notebook, 1, {}, "", status="ready")  # not reviewed yet
    _add_page(db_session, notebook, 2, {"lines": [{"n": 1, "text": "Fireworks, unrelated."}]}, "Fireworks, unrelated.")

    entries = stitch_notebook(db_session, notebook)
    assert len(entries) == 2
    assert entries[0].date.isoformat() == "2009-06-26"
    assert entries[1].date is None
    assert entries[1].date_source == "inferred"
    assert entries[1].text == "Fireworks, unrelated."


def test_stitch_resumes_forward_fill_once_a_real_marker_appears_again(db_session):
    # A gap breaks the chain, but a later page's own marker still dates
    # everything from that point on normally -- the gap only means "no
    # good date for entries caught in between", not "never again".
    notebook = _setup_notebook(db_session)
    p0 = _add_page(db_session, notebook, 0, {"lines": [{"n": 1, "text": "First dated page."}]}, "First dated page.")
    _add_marker(db_session, p0, 1, "2009-06-26")
    _add_page(db_session, notebook, 1, {}, "", status="ready")  # not reviewed yet
    p2 = _add_page(db_session, notebook, 2, {"lines": [{"n": 1, "text": "New marker."}]}, "New marker.")
    _add_marker(db_session, p2, 1, "2009-07-02")
    _add_page(db_session, notebook, 3, {"lines": [{"n": 1, "text": "Continues normally."}]}, "Continues normally.")

    entries = stitch_notebook(db_session, notebook)
    # Page 3 has no marker of its own, so it just extends page 2's
    # still-open entry (same as any no-gap continuation) rather than
    # becoming a separate entry.
    assert [e.date for e in entries] == [date(2009, 6, 26), date(2009, 7, 2)]
    assert entries[1].text == "New marker. Continues normally."


def test_stitch_forward_fills_normally_with_no_gap_involved(db_session):
    # Sanity check: the common case (no gap at all) is unaffected.
    notebook = _setup_notebook(db_session)
    p0 = _add_page(db_session, notebook, 0, {"lines": [{"n": 1, "text": "Dated."}]}, "Dated.")
    _add_marker(db_session, p0, 1, "2009-06-26")
    _add_page(db_session, notebook, 1, {"lines": [{"n": 1, "text": "No marker, right after."}]}, "No marker, right after.")

    entries = stitch_notebook(db_session, notebook)
    # No marker on page 1, no gap either -- just extends page 0's entry.
    assert [e.date for e in entries] == [date(2009, 6, 26)]
    assert entries[0].text == "Dated. No marker, right after."


def test_stitch_is_idempotent_and_rebuilds_from_scratch(db_session):
    from app.models import Entry

    notebook = _setup_notebook(db_session)
    p0 = _add_page(db_session, notebook, 0, {"lines": [{"n": 1, "text": "Text v1."}]}, "Text v1.")
    _add_marker(db_session, p0, 1, "2010-03-25")

    stitch_notebook(db_session, notebook)
    assert db_session.query(Entry).count() == 1

    # Fix the page text (as the review screen's PUT .../text would, via
    # a lines_json overlay -- page_text.text alone is a derived field
    # once a page has a marker, since stitch reassembles text from the
    # page's current lines, not the stale blob) and re-stitch: should
    # still be exactly one entry, updated.
    page_text = db_session.query(PageText).one()
    page_text.lines_json = [{"n": 1, "text": "Text v2, corrected."}]
    page_text.text = "Text v2, corrected."
    db_session.commit()

    stitch_notebook(db_session, notebook)
    assert db_session.query(Entry).count() == 1
    assert db_session.query(Entry).one().text == "Text v2, corrected."


def test_manual_date_marker_survives_a_re_stitch(db_session):
    """The old page-level date_header design had a confirmed bug: a
    human's manual date fix was silently wiped by any later re-stitch.
    A DateMarker is durable across re-stitching by construction, since
    stitch_notebook reads it fresh every time rather than copying a
    value onto the Entry row that a rebuild then discards.
    """
    from app.models import Entry

    notebook = _setup_notebook(db_session)
    p0 = _add_page(db_session, notebook, 0, {"lines": [{"n": 1, "text": "Some text."}]}, "Some text.")
    _add_marker(db_session, p0, 1, "2010-03-25")

    stitch_notebook(db_session, notebook)
    stitch_notebook(db_session, notebook)  # re-stitch, as the UI's "Re-stitch" button would trigger

    entry = db_session.query(Entry).one()
    assert entry.date == date(2010, 3, 25)
    assert entry.date_source == "manual"


def test_stitch_skips_a_blank_page_instead_of_making_it_an_entry(db_session):
    # Confirmed live: Journal 1's blank inside cover (reviewed, zero lines)
    # became an empty, undated first entry.
    notebook = _setup_notebook(db_session)
    _add_page(db_session, notebook, 0, {"lines": []}, "")
    p1 = _add_page(db_session, notebook, 1, {"lines": [{"n": 1, "text": "First real entry."}]}, "First real entry.")
    _add_marker(db_session, p1, 1, "2010-03-25")

    entries = stitch_notebook(db_session, notebook)

    assert [e.text for e in entries] == ["First real entry."]
    assert entries[0].date == date(2010, 3, 25)


def test_stitch_carries_an_entry_across_a_blank_page_without_an_empty_segment(db_session):
    notebook = _setup_notebook(db_session)
    p0 = _add_page(db_session, notebook, 0, {"lines": [{"n": 1, "text": "Before the blank page."}]}, "Before the blank page.")
    _add_marker(db_session, p0, 1, "2010-03-25")
    blank = _add_page(db_session, notebook, 1, {"lines": []}, "")
    _add_page(db_session, notebook, 2, {"lines": [{"n": 1, "text": "After it."}]}, "After it.")

    entries = stitch_notebook(db_session, notebook)

    assert len(entries) == 1
    assert entries[0].date == date(2010, 3, 25)
    assert "Before the blank page." in entries[0].text and "After it." in entries[0].text
    assert blank.id not in [ep.page_id for ep in entries[0].entry_pages]


def test_stitch_carries_an_entry_and_its_date_across_a_deferred_page(db_session):
    # A doodle page in the middle of an entry (deferred: not journal
    # content) is left out without being a gap -- the entry carries on
    # past it, date and all, instead of ending and leaving the rest
    # undated the way an unreviewed page (a real gap) does.
    notebook = _setup_notebook(db_session)
    p0 = _add_page(db_session, notebook, 0, {"lines": [{"n": 1, "text": "Before the doodle."}]}, "Before the doodle.")
    _add_marker(db_session, p0, 1, "2010-03-25")
    doodle = _add_page(db_session, notebook, 1, {}, "", status="ready")
    doodle.deferred = True
    doodle2 = _add_page(db_session, notebook, 2, {}, "", status="ready")
    doodle2.deferred = True
    _add_page(db_session, notebook, 3, {"lines": [{"n": 1, "text": "After it."}]}, "After it.")

    entries = stitch_notebook(db_session, notebook)

    assert len(entries) == 1
    assert entries[0].text == "Before the doodle. After it."
    assert entries[0].date == date(2010, 3, 25)
    assert {doodle.id, doodle2.id}.isdisjoint(ep.page_id for ep in entries[0].entry_pages)
    assert entries[0].page_breaks == [{"offset": 19, "page_seq": 3}]


def test_stitch_never_includes_a_deferred_page_even_if_it_was_reviewed(db_session):
    # Deferred after being transcribed (or even reviewed) -- still not
    # journal text.
    notebook = _setup_notebook(db_session)
    p0 = _add_page(db_session, notebook, 0, {"lines": [{"n": 1, "text": "Real text."}]}, "Real text.")
    _add_marker(db_session, p0, 1, "2010-03-25")
    deferred = _add_page(db_session, notebook, 1, {"lines": [{"n": 1, "text": "A caption on a drawing."}]}, "A caption on a drawing.")
    deferred.deferred = True

    entries = stitch_notebook(db_session, notebook)

    assert [e.text for e in entries] == ["Real text."]


# Audit-era fix (2026-12-21): a page break is joined by the paragraph mark
# on the next page's first non-blank line, the mark the review screen
# shows and edits -- not the transcription's own starts_mid_sentence.
def _two_page_entry(db, second_page_lines, starts_mid_sentence, edited_lines=None):
    notebook = _setup_notebook(db)
    p0 = _add_page(db, notebook, 0, {"lines": [{"n": 1, "text": "Church was pretty good."}]}, "Church was pretty good.")
    _add_marker(db, p0, 1, "2009-06-26")
    from app.services.pages_review import assemble_paragraph_text

    p1 = _add_page(
        db, notebook, 1, {"lines": second_page_lines, "starts_mid_sentence": starts_mid_sentence}, assemble_paragraph_text(second_page_lines)
    )
    if edited_lines is not None:
        db.get(PageText, p1.id).lines_json = edited_lines
        db.get(PageText, p1.id).text = assemble_paragraph_text(edited_lines)
        db.flush()
    (entry,) = stitch_notebook(db, notebook)
    return entry


def test_a_page_marked_as_continuing_the_paragraph_is_joined_with_a_space_whatever_the_transcription_guessed(db_session):
    entry = _two_page_entry(db_session, [{"n": 1, "text": "So, down here...", "new_paragraph": False}], starts_mid_sentence=False)
    assert entry.text == "Church was pretty good. So, down here..."  # was: a line break inside the paragraph


def test_a_page_marked_as_a_new_paragraph_gets_a_paragraph_break_whatever_the_transcription_guessed(db_session):
    entry = _two_page_entry(db_session, [{"n": 1, "text": "Literally a request.", "new_paragraph": True}], starts_mid_sentence=True)
    assert entry.text == "Church was pretty good.\n\nLiterally a request."  # was: glued on with a space
    assert entry.page_breaks == [{"offset": 25, "page_seq": 1}]  # right after the blank line


def test_blank_lines_at_the_top_of_a_page_are_skipped_when_deciding(db_session):
    lines = [{"n": 1, "text": "   ", "new_paragraph": True}, {"n": 2, "text": "the Spirit.", "new_paragraph": False}]
    entry = _two_page_entry(db_session, lines, starts_mid_sentence=False)
    assert entry.text == "Church was pretty good. the Spirit."


def test_a_reviewers_edit_to_the_first_lines_mark_is_what_counts(db_session):
    transcribed = [{"n": 1, "text": "Literally a request.", "new_paragraph": True}]
    edited = [{"n": 1, "text": "Literally a request.", "new_paragraph": False}]
    entry = _two_page_entry(db_session, transcribed, starts_mid_sentence=True, edited_lines=edited)
    assert entry.text == "Church was pretty good. Literally a request."
