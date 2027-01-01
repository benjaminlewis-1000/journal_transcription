from datetime import datetime, timedelta

from app.timeutil import utcnow
from app.models import Notebook, Page, PageText, Project, ProjectMember, Run, Scan, Span, User
from tests.conftest import TEST_CROP, auth_headers, write_test_original

AUTH_SUBJECT = "editor-a"


def _add_member(db, auth_subject, project_id, role):
    user = User(auth_subject=auth_subject, display_name=auth_subject)
    db.add(user)
    db.flush()
    db.add(ProjectMember(project_id=project_id, user_id=user.id, role=role))
    db.commit()
    return user


def _make_page_with_run(db, tmp_path, raw_json, spans=()):
    project = Project(name="p", source_type="local", source_path_or_folder_id=str(tmp_path))
    db.add(project)
    db.flush()
    notebook = Notebook(project_id=project.id, label="nb", sort_key="nb")
    db.add(notebook)
    db.flush()
    img_path = tmp_path / "p0.jpg"
    write_test_original(img_path)
    scan = Scan(notebook_id=notebook.id, filename="p0.jpg", source_ref=str(img_path), file_hash="h0")
    db.add(scan)
    db.flush()
    page = Page(scan_id=scan.id, notebook_id=notebook.id, seq=0, side="single", crop=TEST_CROP, status="transcribed")
    db.add(page)
    db.flush()
    run = Run(page_id=page.id, engine="cli", model="claude-sonnet-5-5", raw_json=raw_json)
    db.add(run)
    db.flush()
    db.add(PageText(page_id=page.id, run_id=run.id, text="whatever"))
    for s in spans:
        s.run_id = run.id
        db.add(s)
    db.commit()
    db.refresh(page)
    return project, page


def test_get_page_returns_lines_and_flags(client, db_session, tmp_path):
    raw_json = {"lines": [{"n": 1, "text": "Hello world", "new_paragraph": True}]}
    span = Span(line=1, text="Hello", alts=["Hallo"], reason="unclear", kind="uncertain")
    project, page = _make_page_with_run(db_session, tmp_path, raw_json, spans=[span])
    _add_member(db_session, AUTH_SUBJECT, project.id, "viewer")

    resp = client.get(f"/projects/{project.id}/pages/{page.id}", headers=auth_headers(AUTH_SUBJECT))

    assert resp.status_code == 200
    body = resp.json()
    assert body["lines"] == [{"n": 1, "text": "Hello world", "new_paragraph": True, "y": None, "inserted": False}]
    assert body["flags"][0]["text"] == "Hello"
    assert body["flags"][0]["kind"] == "uncertain"
    assert body["model"] == "claude-sonnet-5-5"
    assert body["engine"] == "cli"


def test_update_text_assembles_lines_into_paragraphs_and_marks_reviewed(client, db_session, tmp_path):
    raw_json = {"lines": [{"n": 1, "text": "original", "new_paragraph": True}]}
    project, page = _make_page_with_run(db_session, tmp_path, raw_json)
    _add_member(db_session, AUTH_SUBJECT, project.id, "editor")

    resp = client.put(
        f"/projects/{project.id}/pages/{page.id}/text",
        json={"lines": [
            {"n": 1, "text": "First paragraph line one.", "new_paragraph": True},
            {"n": 2, "text": "line two.", "new_paragraph": False},
            {"n": 3, "text": "Second paragraph.", "new_paragraph": True},
        ]},
        headers=auth_headers(AUTH_SUBJECT),
    )

    assert resp.status_code == 200
    db_session.refresh(page)
    assert page.text.text == "First paragraph line one. line two.\n\nSecond paragraph."
    assert page.text.edited_by_human is True
    assert page.status == "reviewed"


def test_update_text_with_mark_reviewed_false_persists_without_leaving_the_queue(client, db_session, tmp_path):
    """The review screen's auto-save-on-line-edit -- persists the text
    (so it isn't silently lost if the human navigates away before
    clicking "Save & mark reviewed") without prematurely marking the
    whole page reviewed over editing one line.
    """
    raw_json = {"lines": [{"n": 1, "text": "original", "new_paragraph": True}]}
    project, page = _make_page_with_run(db_session, tmp_path, raw_json)
    _add_member(db_session, AUTH_SUBJECT, project.id, "editor")

    resp = client.put(
        f"/projects/{project.id}/pages/{page.id}/text",
        json={"lines": [{"n": 1, "text": "edited original", "new_paragraph": True}], "mark_reviewed": False},
        headers=auth_headers(AUTH_SUBJECT),
    )

    assert resp.status_code == 200
    db_session.refresh(page)
    assert page.text.text == "edited original"
    assert page.text.edited_by_human is True
    assert page.status == "transcribed"  # unchanged -- still in the review queue


def test_line_range_update_replaces_only_the_bounded_segment(client, db_session, tmp_path):
    # Edit-in-place from the reading screen -- bounds mirror an
    # EntryPage's own start_line/end_line, so only that segment's lines
    # are touched; everything outside [start_line, end_line) survives
    # untouched.
    raw_json = {
        "lines": [
            {"n": 1, "text": "Before.", "new_paragraph": True},
            {"n": 2, "text": "Old middle line one.", "new_paragraph": True},
            {"n": 3, "text": "Old middle line two.", "new_paragraph": False},
            {"n": 4, "text": "After.", "new_paragraph": True},
        ]
    }
    project, page = _make_page_with_run(db_session, tmp_path, raw_json)
    _add_member(db_session, AUTH_SUBJECT, project.id, "editor")

    resp = client.put(
        f"/projects/{project.id}/pages/{page.id}/line-range",
        json={"start_line": 2, "end_line": 4, "text": "Corrected middle."},
        headers=auth_headers(AUTH_SUBJECT),
    )

    assert resp.status_code == 200
    db_session.refresh(page)
    assert page.text.text == "Before.\n\nCorrected middle.\n\nAfter."
    assert page.text.edited_by_human is True
    assert page.status == "reviewed"
    ns = sorted(l["n"] for l in page.text.lines_json)
    assert ns[0] == 1 and ns[-1] == 4
    # The replacement starts at the segment's own start_line (where a
    # date marker would sit) and stays inside the bound.
    assert ns[1] == 2 and len(ns) == 3


def test_line_range_update_handles_an_open_ended_segment(client, db_session, tmp_path):
    # start_line=None/end_line=None means "runs to the edge of the
    # page" -- the common case for a segment that continues from (or
    # into) a neighboring page.
    raw_json = {"lines": [{"n": 1, "text": "Only line.", "new_paragraph": True}]}
    project, page = _make_page_with_run(db_session, tmp_path, raw_json)
    _add_member(db_session, AUTH_SUBJECT, project.id, "editor")

    resp = client.put(
        f"/projects/{project.id}/pages/{page.id}/line-range",
        json={"start_line": None, "end_line": None, "text": "Fixed the whole page."},
        headers=auth_headers(AUTH_SUBJECT),
    )

    assert resp.status_code == 200
    db_session.refresh(page)
    assert page.text.text == "Fixed the whole page."


def test_line_range_update_re_stitches_so_the_entry_reflects_it_immediately(client, db_session, tmp_path):
    from app.models import DateMarker, Entry

    raw_json = {"lines": [{"n": 1, "text": "Original text."}]}
    project, page = _make_page_with_run(db_session, tmp_path, raw_json)
    _add_member(db_session, AUTH_SUBJECT, project.id, "editor")
    db_session.add(DateMarker(page_id=page.id, line_n=1, date=__import__("datetime").date(2010, 3, 25)))
    page.status = "reviewed"
    db_session.commit()
    from app.services.stitch import stitch_notebook

    stitch_notebook(db_session, page.notebook)
    assert db_session.query(Entry).one().text == "Original text."

    client.put(
        f"/projects/{project.id}/pages/{page.id}/line-range",
        json={"start_line": None, "end_line": None, "text": "Corrected text."},
        headers=auth_headers(AUTH_SUBJECT),
    )

    assert db_session.query(Entry).one().text == "Corrected text."


def test_line_range_edit_of_a_dated_segment_leaves_no_trace_of_the_old_lines(client, db_session, tmp_path):
    """Confirmed live (2026-12-17, Journal 1 page 35): a reading-screen
    edit of the segment starting at a date marker saved its paragraphs at
    new line numbers, and the original lines those numbers no longer
    covered came back from the machine transcription -- the entry showed
    the date header twice, then the old wording again after the corrected
    text. The marker was also left on a line the page no longer had."""
    from datetime import date

    from app.models import DateMarker, Entry
    from app.services.stitch import stitch_notebook

    raw_json = {
        "lines": [
            {"n": 1, "text": "End of the day before.", "new_paragraph": True},
            {"n": 2, "text": "26 June 2009 Friday", "new_paragraph": True},
            {"n": 3, "text": "the ham & cheese", "new_paragraph": True},
            {"n": 4, "text": "pineapple pizza.", "new_paragraph": False},
        ]
    }
    project, page = _make_page_with_run(db_session, tmp_path, raw_json)
    _add_member(db_session, AUTH_SUBJECT, project.id, "editor")
    db_session.add(DateMarker(page_id=page.id, line_n=2, date=date(2009, 6, 26)))
    page.status = "reviewed"
    db_session.commit()
    stitch_notebook(db_session, page.notebook)

    resp = client.put(
        f"/projects/{project.id}/pages/{page.id}/line-range",
        json={"start_line": 2, "end_line": None, "text": "26 June 2009 Friday\n\nthe ham & pineapple pizza."},
        headers=auth_headers(AUTH_SUBJECT),
    )
    assert resp.status_code == 200

    dated = db_session.query(Entry).filter(Entry.date == date(2009, 6, 26)).one()
    assert dated.text == "26 June 2009 Friday\n\nthe ham & pineapple pizza."

    detail = client.get(f"/projects/{project.id}/pages/{page.id}", headers=auth_headers(AUTH_SUBJECT)).json()
    assert [l["text"] for l in detail["lines"]] == [
        "End of the day before.",
        "26 June 2009 Friday",
        "the ham & pineapple pizza.",
    ]
    # Still on the date line itself, not orphaned.
    assert next(l for l in detail["lines"] if l["n"] == 2)["text"] == "26 June 2009 Friday"


def test_get_page_after_update_text_shows_the_edit_not_the_original_transcription(client, db_session, tmp_path):
    # Confirmed as a real bug: saving used to only update page_text.text
    # (the paragraph-flowed version consumed by export/stitching) -- the
    # GET route always re-read raw_json["lines"], the run's own original
    # transcription, so a saved edit would silently revert on reload.
    raw_json = {"lines": [{"n": 1, "text": "original first", "new_paragraph": True}, {"n": 2, "text": "original second", "new_paragraph": False}]}
    project, page = _make_page_with_run(db_session, tmp_path, raw_json)
    _add_member(db_session, AUTH_SUBJECT, project.id, "editor")

    client.put(
        f"/projects/{project.id}/pages/{page.id}/text",
        json={
            "lines": [
                {"n": 1, "text": "original first", "new_paragraph": True},
                {"n": 2, "text": "edited second", "new_paragraph": False},
            ],
            "mark_reviewed": False,
        },
        headers=auth_headers(AUTH_SUBJECT),
    )

    resp = client.get(f"/projects/{project.id}/pages/{page.id}", headers=auth_headers(AUTH_SUBJECT))

    assert [line["text"] for line in resp.json()["lines"]] == ["original first", "edited second"]


def test_a_page_with_no_writing_found_takes_a_typed_first_line(client, db_session, tmp_path):
    """The review screen's "Type a line" on a page the transcription found
    no writing on (blank, or faint pencil it missed): the line is kept, and
    comes back as one added by hand, so it can be taken off again."""
    project, page = _make_page_with_run(db_session, tmp_path, {"lines": []})
    page.text.text = ""
    db_session.commit()
    _add_member(db_session, AUTH_SUBJECT, project.id, "editor")
    url = f"/projects/{project.id}/pages/{page.id}"
    assert client.get(url, headers=auth_headers(AUTH_SUBJECT)).json()["lines"] == []

    resp = client.put(
        f"{url}/text",
        json={"lines": [{"n": 1, "text": "faint pencil words", "new_paragraph": False}], "mark_reviewed": False},
        headers=auth_headers(AUTH_SUBJECT),
    )

    assert resp.status_code == 200
    assert client.get(url, headers=auth_headers(AUTH_SUBJECT)).json()["lines"] == [
        {"n": 1, "text": "faint pencil words", "new_paragraph": False, "y": None, "inserted": True}
    ]
    db_session.refresh(page)
    assert page.text.text == "faint pencil words"


def test_review_queue_keeps_a_page_with_zero_open_flags_until_explicitly_marked_reviewed(client, db_session, tmp_path):
    # A page must not silently drop out of the queue just because every
    # flag happened to reach a non-"open" status -- the human may not
    # have actually looked the page over yet (and a resolve's replacement
    # text can silently fail to match the line, which used to make a
    # flag count as "handled" with nothing actually fixed). Only an
    # explicit mark-reviewed action should remove a page from here.
    raw_json = {"lines": [{"n": 1, "text": "Hello world", "new_paragraph": True}]}
    span = Span(line=1, text="Hello", alts=["Hallo"], reason="unclear", kind="uncertain", review_status="accepted")
    project, page = _make_page_with_run(db_session, tmp_path, raw_json, spans=[span])
    _add_member(db_session, AUTH_SUBJECT, project.id, "editor")

    resp = client.get(f"/projects/{project.id}/pages/review-queue", headers=auth_headers(AUTH_SUBJECT))

    assert resp.status_code == 200
    body = resp.json()
    assert [item["page_id"] for item in body] == [page.id]
    assert body[0]["open_flags"] == 0


def test_review_queue_orders_by_notebook_then_seq_and_can_be_scoped_to_one(client, db_session, tmp_path):
    project = Project(name="p", source_type="local", source_path_or_folder_id=str(tmp_path))
    db_session.add(project)
    db_session.flush()
    nb_a = Notebook(project_id=project.id, label="Journal A", sort_key="a")
    nb_b = Notebook(project_id=project.id, label="Journal B", sort_key="b")
    db_session.add_all([nb_a, nb_b])
    db_session.flush()
    _add_member(db_session, AUTH_SUBJECT, project.id, "editor")

    def add_page(notebook, seq):
        img_path = tmp_path / f"{notebook.id}-{seq}.jpg"
        write_test_original(img_path)
        scan = Scan(notebook_id=notebook.id, filename=img_path.name, source_ref=str(img_path), file_hash=f"h{notebook.id}{seq}")
        db_session.add(scan)
        db_session.flush()
        page = Page(scan_id=scan.id, notebook_id=notebook.id, seq=seq, side="single", crop=TEST_CROP, status="transcribed")
        db_session.add(page)
        db_session.flush()
        run = Run(page_id=page.id, engine="cli", model="claude-sonnet-5-5", raw_json={"lines": []})
        db_session.add(run)
        db_session.flush()
        db_session.add(PageText(page_id=page.id, run_id=run.id, text=""))
        db_session.commit()
        return page

    # Pages added out of seq order on purpose -- the response must still
    # come back seq-ordered within each notebook, not insertion order.
    a1 = add_page(nb_a, seq=1)
    b0 = add_page(nb_b, seq=0)
    a0 = add_page(nb_a, seq=0)

    resp = client.get(f"/projects/{project.id}/pages/review-queue", headers=auth_headers(AUTH_SUBJECT))
    assert [item["page_id"] for item in resp.json()] == [a0.id, a1.id, b0.id]

    scoped = client.get(
        f"/projects/{project.id}/pages/review-queue", params={"notebook_id": nb_b.id}, headers=auth_headers(AUTH_SUBJECT)
    )
    assert [item["page_id"] for item in scoped.json()] == [b0.id]


def test_resolve_flag_with_custom_text(client, db_session, tmp_path):
    raw_json = {"lines": [{"n": 1, "text": "Hello world", "new_paragraph": True}]}
    span = Span(line=1, text="Hello", alts=["Hallo"], reason="unclear", kind="uncertain")
    project, page = _make_page_with_run(db_session, tmp_path, raw_json, spans=[span])
    _add_member(db_session, AUTH_SUBJECT, project.id, "editor")

    resp = client.post(
        f"/projects/{project.id}/pages/{page.id}/flags/{span.id}/resolve",
        json={"custom_text": "Howdy"},
        headers=auth_headers(AUTH_SUBJECT),
    )

    assert resp.status_code == 200
    db_session.refresh(span)
    assert span.text == "Howdy"
    assert span.review_status == "edited"


def test_resolve_flag_accept_as_is(client, db_session, tmp_path):
    raw_json = {"lines": [{"n": 1, "text": "Hello world", "new_paragraph": True}]}
    span = Span(line=1, text="Hello", alts=["Hallo"], reason="unclear", kind="uncertain")
    project, page = _make_page_with_run(db_session, tmp_path, raw_json, spans=[span])
    _add_member(db_session, AUTH_SUBJECT, project.id, "editor")

    resp = client.post(
        f"/projects/{project.id}/pages/{page.id}/flags/{span.id}/resolve",
        json={},
        headers=auth_headers(AUTH_SUBJECT),
    )

    assert resp.status_code == 200
    db_session.refresh(span)
    assert span.text == "Hello"
    assert span.review_status == "accepted"


def test_resolve_flag_can_tag_a_language_alongside_accepting_as_is(client, db_session, tmp_path):
    # Confirming the model's own spelling is fine ("accept as-is") and
    # noting it's actually a different language are independent -- a
    # human can do both in the one resolve action.
    raw_json = {"lines": [{"n": 1, "text": "he's kind of mole, but", "new_paragraph": True}]}
    span = Span(line=1, text="mole", alts=["male", "mule"], reason="unclear word", kind="uncertain")
    project, page = _make_page_with_run(db_session, tmp_path, raw_json, spans=[span])
    _add_member(db_session, AUTH_SUBJECT, project.id, "editor")

    resp = client.post(
        f"/projects/{project.id}/pages/{page.id}/flags/{span.id}/resolve",
        json={"lang": "pt"},
        headers=auth_headers(AUTH_SUBJECT),
    )

    assert resp.status_code == 200
    db_session.refresh(span)
    assert span.text == "mole"  # unchanged -- accept as-is
    assert span.review_status == "accepted"
    assert span.lang == "pt"



def test_resolve_flag_can_remove_a_wrong_language_tag(client, db_session, tmp_path):
    # Confirmed live (page f2181979): the English word "Portuguese" was
    # detected as Portuguese, and nothing could take the tag off again --
    # `lang: null` means "leave it", which is what every resolve sends.
    raw_json = {"lines": [{"n": 1, "text": "we spoke Portuguese all day", "new_paragraph": True}]}
    span = Span(line=1, text="Portuguese", alts=[], reason="detected as non-English (pt)", kind="non_english", lang="pt")
    project, page = _make_page_with_run(db_session, tmp_path, raw_json, spans=[span])
    _add_member(db_session, AUTH_SUBJECT, project.id, "editor")
    url = f"/projects/{project.id}/pages/{page.id}/flags/{span.id}/resolve"

    # An ordinary resolve leaves the tag alone...
    assert client.post(url, json={"lang": None}, headers=auth_headers(AUTH_SUBJECT)).status_code == 200
    db_session.refresh(span)
    assert span.lang == "pt"

    # ...clear_lang removes it.
    resp = client.post(url, json={"clear_lang": True}, headers=auth_headers(AUTH_SUBJECT))
    assert resp.status_code == 200
    db_session.refresh(span)
    assert span.lang is None
    assert span.text == "Portuguese"
    assert span.review_status == "accepted"

def test_create_non_english_flag_tags_a_word_the_model_never_flagged_at_all(client, db_session, tmp_path):
    raw_json = {"lines": [{"n": 1, "text": "he's kind of mole, but", "new_paragraph": True}]}
    project, page = _make_page_with_run(db_session, tmp_path, raw_json)
    _add_member(db_session, AUTH_SUBJECT, project.id, "editor")

    resp = client.post(
        f"/projects/{project.id}/pages/{page.id}/flags/non-english",
        json={"line": 1, "text": "mole", "lang": "pt"},
        headers=auth_headers(AUTH_SUBJECT),
    )

    assert resp.status_code == 200
    body = resp.json()
    assert body["text"] == "mole"
    assert body["lang"] == "pt"
    assert body["kind"] == "non_english"
    assert body["status"] == "accepted"

    detail = client.get(f"/projects/{project.id}/pages/{page.id}", headers=auth_headers(AUTH_SUBJECT)).json()
    assert any(f["kind"] == "non_english" and f["lang"] == "pt" for f in detail["flags"])


def test_create_date_marker_and_list_it(client, db_session, tmp_path):
    raw_json = {"lines": [{"n": 1, "text": "10/27/2008"}, {"n": 2, "text": "Dear diary..."}]}
    project, page = _make_page_with_run(db_session, tmp_path, raw_json)
    _add_member(db_session, AUTH_SUBJECT, project.id, "editor")

    resp = client.post(
        f"/projects/{project.id}/pages/{page.id}/date-markers",
        json={"line_n": 1, "date": "2008-10-27", "raw_text": "10/27/2008"},
        headers=auth_headers(AUTH_SUBJECT),
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["line_n"] == 1
    assert body["date"] == "2008-10-27"
    assert body["raw_text"] == "10/27/2008"

    listed = client.get(f"/projects/{project.id}/pages/{page.id}/date-markers", headers=auth_headers(AUTH_SUBJECT)).json()
    assert len(listed) == 1
    assert listed[0]["id"] == body["id"]


def test_create_date_marker_on_same_line_replaces_the_previous_one(client, db_session, tmp_path):
    raw_json = {"lines": [{"n": 1, "text": "March 25"}]}
    project, page = _make_page_with_run(db_session, tmp_path, raw_json)
    _add_member(db_session, AUTH_SUBJECT, project.id, "editor")

    client.post(
        f"/projects/{project.id}/pages/{page.id}/date-markers",
        json={"line_n": 1, "date": "2010-03-24"},
        headers=auth_headers(AUTH_SUBJECT),
    )
    resp = client.post(
        f"/projects/{project.id}/pages/{page.id}/date-markers",
        json={"line_n": 1, "date": "2010-03-25"},
        headers=auth_headers(AUTH_SUBJECT),
    )
    assert resp.status_code == 200

    listed = client.get(f"/projects/{project.id}/pages/{page.id}/date-markers", headers=auth_headers(AUTH_SUBJECT)).json()
    assert len(listed) == 1  # replaced, not duplicated
    assert listed[0]["date"] == "2010-03-25"


def test_delete_date_marker(client, db_session, tmp_path):
    raw_json = {"lines": [{"n": 1, "text": "March 25"}]}
    project, page = _make_page_with_run(db_session, tmp_path, raw_json)
    _add_member(db_session, AUTH_SUBJECT, project.id, "editor")

    created = client.post(
        f"/projects/{project.id}/pages/{page.id}/date-markers",
        json={"line_n": 1, "date": "2010-03-25"},
        headers=auth_headers(AUTH_SUBJECT),
    ).json()

    resp = client.delete(
        f"/projects/{project.id}/pages/{page.id}/date-markers/{created['id']}",
        headers=auth_headers(AUTH_SUBJECT),
    )
    assert resp.status_code == 200

    listed = client.get(f"/projects/{project.id}/pages/{page.id}/date-markers", headers=auth_headers(AUTH_SUBJECT)).json()
    assert listed == []


def test_defer_page_also_sets_include_image_and_is_reversible(client, db_session, tmp_path):
    raw_json = {"lines": [{"n": 1, "text": "Hello world"}]}
    project, page = _make_page_with_run(db_session, tmp_path, raw_json)
    _add_member(db_session, AUTH_SUBJECT, project.id, "editor")

    resp = client.post(f"/projects/{project.id}/pages/{page.id}/defer", json={}, headers=auth_headers(AUTH_SUBJECT))
    assert resp.status_code == 200
    assert resp.json() == {"ok": True, "deferred": True, "include_image": True}
    db_session.refresh(page)
    assert page.deferred is True
    assert page.include_image is True
    # Also leaves split review, same as approving -- see scan.py's
    # split-queue tests for the full "drops out of the queue" behavior.
    assert page.scan.human_reviewed is True

    # Un-deferring leaves include_image (and human_reviewed) alone --
    # someone may still want the image kept even once the page is
    # transcribed normally, and the scan was already reviewed either way.
    resp = client.post(f"/projects/{project.id}/pages/{page.id}/defer", json={"deferred": False}, headers=auth_headers(AUTH_SUBJECT))
    assert resp.json() == {"ok": True, "deferred": False, "include_image": True}


def test_deferred_pages_lists_only_deferred_pages_in_the_project(client, db_session, tmp_path):
    raw_json = {"lines": [{"n": 1, "text": "Hello world"}]}
    project, cover_page = _make_page_with_run(db_session, tmp_path, raw_json)
    _add_member(db_session, AUTH_SUBJECT, project.id, "editor")
    other_page = Page(
        scan_id=cover_page.scan_id, notebook_id=cover_page.notebook_id, seq=1, side="single",
        crop=cover_page.crop, status="ready",
    )
    db_session.add(other_page)
    db_session.commit()

    client.post(f"/projects/{project.id}/pages/{cover_page.id}/defer", json={}, headers=auth_headers(AUTH_SUBJECT))

    resp = client.get(f"/projects/{project.id}/pages/deferred", headers=auth_headers(AUTH_SUBJECT))
    assert resp.status_code == 200
    assert [p["page_id"] for p in resp.json()] == [cover_page.id]
    assert resp.json()[0]["include_image"] is True


def test_failed_pages_lists_errored_pages_and_retry_resets_them(client, db_session, tmp_path):
    raw_json = {"lines": [{"n": 1, "text": "Hello world"}]}
    project, page = _make_page_with_run(db_session, tmp_path, raw_json)
    _add_member(db_session, AUTH_SUBJECT, project.id, "editor")
    page.status = "errored"
    page.transcription_attempts = 3
    page.last_transcription_error = "model response wasn't valid JSON"
    db_session.commit()

    resp = client.get(f"/projects/{project.id}/pages/failed", headers=auth_headers(AUTH_SUBJECT))
    assert resp.status_code == 200
    assert resp.json() == [
        {
            "page_id": page.id,
            "kind": "transcription",
            "notebook_id": page.notebook_id,
            "notebook_label": page.notebook.label,
            "seq": page.seq,
            "attempts": 3,
            "last_error": "model response wasn't valid JSON",
        }
    ]

    resp = client.post(f"/projects/{project.id}/pages/{page.id}/retry-transcription", headers=auth_headers(AUTH_SUBJECT))
    assert resp.status_code == 200
    db_session.refresh(page)
    assert page.status == "ready"
    assert page.transcription_attempts == 0
    assert page.last_transcription_error is None

    resp = client.get(f"/projects/{project.id}/pages/failed", headers=auth_headers(AUTH_SUBJECT))
    assert resp.json() == []


def test_retry_transcription_refuses_a_page_that_hasnt_failed(client, db_session, tmp_path):
    raw_json = {"lines": [{"n": 1, "text": "Hello world"}]}
    project, page = _make_page_with_run(db_session, tmp_path, raw_json)
    _add_member(db_session, AUTH_SUBJECT, project.id, "editor")

    resp = client.post(f"/projects/{project.id}/pages/{page.id}/retry-transcription", headers=auth_headers(AUTH_SUBJECT))
    assert resp.status_code == 400


def test_include_image_can_be_set_independently_of_defer(client, db_session, tmp_path):
    # A normally-transcribed page can still opt into having its image
    # shown too (an "inset image"), without being deferred at all.
    raw_json = {"lines": [{"n": 1, "text": "Hello world"}]}
    project, page = _make_page_with_run(db_session, tmp_path, raw_json)
    _add_member(db_session, AUTH_SUBJECT, project.id, "editor")

    resp = client.post(f"/projects/{project.id}/pages/{page.id}/include-image", json={}, headers=auth_headers(AUTH_SUBJECT))
    assert resp.status_code == 200
    assert resp.json() == {"ok": True, "include_image": True}
    db_session.refresh(page)
    assert page.include_image is True
    assert page.deferred is False


def test_get_page_surfaces_date_candidates_and_markers(client, db_session, tmp_path):
    raw_json = {"lines": [{"n": 1, "text": "October 27, 2008"}, {"n": 2, "text": "Dear diary"}]}
    project, page = _make_page_with_run(db_session, tmp_path, raw_json)
    project.languages = ["en"]
    db_session.commit()
    _add_member(db_session, AUTH_SUBJECT, project.id, "viewer")

    resp = client.get(f"/projects/{project.id}/pages/{page.id}", headers=auth_headers(AUTH_SUBJECT))
    body = resp.json()
    assert body["date_markers"] == []
    assert any(c["iso"] == "2008-10-27" for c in body["date_candidates"])

    _add_member(db_session, "editor-b", project.id, "editor")
    client.post(
        f"/projects/{project.id}/pages/{page.id}/date-markers",
        json={"line_n": 1, "date": "2008-10-27", "raw_text": "October 27, 2008"},
        headers=auth_headers("editor-b"),
    )

    resp2 = client.get(f"/projects/{project.id}/pages/{page.id}", headers=auth_headers(AUTH_SUBJECT))
    body2 = resp2.json()
    assert len(body2["date_markers"]) == 1
    # The confirmed line's own candidate no longer needs to nag the human.
    assert not any(c["line_n"] == 1 for c in body2["date_candidates"])


def test_a_save_answers_with_the_dates_the_saved_lines_show(client, db_session, tmp_path):
    """A date typed or fixed on the review screen gets its suggestion
    straight away: the save's answer carries the page's date suggestions,
    read from the lines just saved. (2027-01-01: a reviewer fixed a date
    line and saw no suggestion until the page was opened again.)"""
    raw_json = {"lines": [{"n": 1, "text": "14 Setembro .."}, {"n": 2, "text": "Dear diary"}]}
    project, page = _make_page_with_run(db_session, tmp_path, raw_json)
    project.languages = ["en", "pt"]
    db_session.commit()
    _add_member(db_session, AUTH_SUBJECT, project.id, "editor")
    headers = auth_headers(AUTH_SUBJECT)
    url = f"/projects/{project.id}/pages/{page.id}"
    assert client.get(url, headers=headers).json()["date_candidates"] == []

    lines = [
        {"n": 1, "text": "14 Setembro 2010 Tuesday", "new_paragraph": True},
        {"n": 2, "text": "Dear diary", "new_paragraph": False},
    ]
    saved = client.put(f"{url}/text", json={"lines": lines, "mark_reviewed": False}, headers=headers).json()
    assert [(c["line_n"], c["iso"], c["confidence"], c["raw"]) for c in saved["date_candidates"]] == [
        (1, "2010-09-14", "high", "14 Setembro")
    ]
    # The same as the page itself now shows.
    assert client.get(url, headers=headers).json()["date_candidates"] == saved["date_candidates"]

    # A line with its date set gets no suggestion, as on the page.
    client.post(f"{url}/date-markers", json={"line_n": 1, "date": "2010-09-14", "raw_text": "14 Setembro"}, headers=headers)
    body = {"lines": lines, "mark_reviewed": False, "base_version": saved["text_version"]}
    assert client.put(f"{url}/text", json=body, headers=headers).json()["date_candidates"] == []


def test_second_reviewer_cannot_acquire_a_lease_already_held(client, db_session, tmp_path):
    raw_json = {"lines": [{"n": 1, "text": "Hello world"}]}
    project, page = _make_page_with_run(db_session, tmp_path, raw_json)
    _add_member(db_session, AUTH_SUBJECT, project.id, "editor")
    _add_member(db_session, "editor-b", project.id, "editor")

    resp_a = client.post(f"/projects/{project.id}/pages/{page.id}/lease", headers=auth_headers(AUTH_SUBJECT))
    assert resp_a.status_code == 200

    resp_b = client.post(f"/projects/{project.id}/pages/{page.id}/lease", headers=auth_headers("editor-b"))
    assert resp_b.status_code == 409
    assert AUTH_SUBJECT in resp_b.json()["detail"]


def test_same_reviewer_can_refresh_their_own_lease(client, db_session, tmp_path):
    raw_json = {"lines": [{"n": 1, "text": "Hello world"}]}
    project, page = _make_page_with_run(db_session, tmp_path, raw_json)
    _add_member(db_session, AUTH_SUBJECT, project.id, "editor")

    assert client.post(f"/projects/{project.id}/pages/{page.id}/lease", headers=auth_headers(AUTH_SUBJECT)).status_code == 200
    resp = client.post(f"/projects/{project.id}/pages/{page.id}/lease", headers=auth_headers(AUTH_SUBJECT))
    assert resp.status_code == 200


def test_an_expired_lease_can_be_taken_by_someone_else(client, db_session, tmp_path):
    raw_json = {"lines": [{"n": 1, "text": "Hello world"}]}
    project, page = _make_page_with_run(db_session, tmp_path, raw_json)
    holder = _add_member(db_session, AUTH_SUBJECT, project.id, "editor")
    _add_member(db_session, "editor-b", project.id, "editor")

    page.leased_by = holder.id
    page.leased_at = utcnow() - timedelta(minutes=10)
    db_session.commit()

    resp_b = client.post(f"/projects/{project.id}/pages/{page.id}/lease", headers=auth_headers("editor-b"))
    assert resp_b.status_code == 200
    db_session.refresh(page)
    assert page.leased_by != holder.id


def test_releasing_a_lease_lets_someone_else_take_it_immediately(client, db_session, tmp_path):
    raw_json = {"lines": [{"n": 1, "text": "Hello world"}]}
    project, page = _make_page_with_run(db_session, tmp_path, raw_json)
    _add_member(db_session, AUTH_SUBJECT, project.id, "editor")
    _add_member(db_session, "editor-b", project.id, "editor")

    client.post(f"/projects/{project.id}/pages/{page.id}/lease", headers=auth_headers(AUTH_SUBJECT))
    client.post(f"/projects/{project.id}/pages/{page.id}/lease/release", headers=auth_headers(AUTH_SUBJECT))

    resp_b = client.post(f"/projects/{project.id}/pages/{page.id}/lease", headers=auth_headers("editor-b"))
    assert resp_b.status_code == 200


def test_editing_a_page_leased_by_someone_else_is_rejected(client, db_session, tmp_path):
    raw_json = {"lines": [{"n": 1, "text": "original"}]}
    project, page = _make_page_with_run(db_session, tmp_path, raw_json)
    _add_member(db_session, AUTH_SUBJECT, project.id, "editor")
    _add_member(db_session, "editor-b", project.id, "editor")

    client.post(f"/projects/{project.id}/pages/{page.id}/lease", headers=auth_headers(AUTH_SUBJECT))

    resp = client.put(
        f"/projects/{project.id}/pages/{page.id}/text",
        json={"lines": [{"n": 1, "text": "edited by the wrong person", "new_paragraph": True}]},
        headers=auth_headers("editor-b"),
    )
    assert resp.status_code == 409
    db_session.refresh(page)
    assert page.text.text == "whatever"


def test_review_queue_surfaces_an_active_lease_but_not_an_expired_one(client, db_session, tmp_path):
    raw_json = {"lines": [{"n": 1, "text": "Hello world"}]}
    project, page = _make_page_with_run(db_session, tmp_path, raw_json)
    holder = _add_member(db_session, AUTH_SUBJECT, project.id, "editor")

    page.leased_by = holder.id
    page.leased_at = utcnow()
    db_session.commit()

    resp = client.get(f"/projects/{project.id}/pages/review-queue", headers=auth_headers(AUTH_SUBJECT))
    item = next(i for i in resp.json() if i["page_id"] == page.id)
    assert item["leased_by"] == holder.id
    assert item["leased_by_name"] == AUTH_SUBJECT

    page.leased_at = utcnow() - timedelta(minutes=10)
    db_session.commit()

    resp2 = client.get(f"/projects/{project.id}/pages/review-queue", headers=auth_headers(AUTH_SUBJECT))
    item2 = next(i for i in resp2.json() if i["page_id"] == page.id)
    assert item2["leased_by"] is None


# --- Per-window leases and the text version check (two windows of the
# same reviewer used to share one lease and save over each other).


def _window(user: str, window: str) -> dict:
    return {**auth_headers(user), "X-Review-Window": window}


def _lease(client, project, page, headers, **params):
    return client.post(f"/projects/{project.id}/pages/{page.id}/lease", headers=headers, params=params)


def _save(client, project, page, headers, text, base_version=None):
    body = {"lines": [{"n": 1, "text": text, "new_paragraph": True}], "mark_reviewed": False}
    if base_version is not None:
        body["base_version"] = base_version
    return client.put(f"/projects/{project.id}/pages/{page.id}/text", json=body, headers=headers)


def test_a_second_window_of_the_same_reviewer_cannot_take_a_held_page_without_taking_over(client, db_session, tmp_path):
    project, page = _make_page_with_run(db_session, tmp_path, {"lines": [{"n": 1, "text": "Hello"}]})
    _add_member(db_session, AUTH_SUBJECT, project.id, "editor")
    win_a, win_b = _window(AUTH_SUBJECT, "win-a"), _window(AUTH_SUBJECT, "win-b")

    assert _lease(client, project, page, win_a).status_code == 200
    assert _lease(client, project, page, win_a).status_code == 200  # refreshing its own lease is fine

    resp = _lease(client, project, page, win_b)
    assert resp.status_code == 409
    assert resp.headers["X-Conflict"] == "lease_held_by_you"

    # Window A's edits still go through; window B's are refused.
    assert _save(client, project, page, win_a, "from A").status_code == 200
    resp = _save(client, project, page, win_b, "from B")
    assert resp.status_code == 409
    assert resp.headers["X-Conflict"] == "lease_held_by_you"
    db_session.refresh(page)
    assert page.text.text == "from A"


def test_taking_over_moves_the_lease_and_locks_out_the_old_window(client, db_session, tmp_path):
    project, page = _make_page_with_run(db_session, tmp_path, {"lines": [{"n": 1, "text": "Hello"}]})
    _add_member(db_session, AUTH_SUBJECT, project.id, "editor")
    win_a, win_b = _window(AUTH_SUBJECT, "win-a"), _window(AUTH_SUBJECT, "win-b")
    _lease(client, project, page, win_a)

    assert _lease(client, project, page, win_b, take_over="true").status_code == 200

    resp = _save(client, project, page, win_a, "stale window")
    assert resp.status_code == 409
    assert resp.headers["X-Conflict"] == "lease_held_by_you"
    assert _lease(client, project, page, win_a).headers["X-Conflict"] == "lease_held_by_you"
    # The old window letting go (closing, idling out) doesn't free the
    # page the reviewer is now using in window B.
    client.post(f"/projects/{project.id}/pages/{page.id}/lease/release", headers=win_a)
    db_session.refresh(page)
    assert page.lease_window == "win-b"
    # The beacon release passes the window as a query parameter instead.
    client.post(f"/projects/{project.id}/pages/{page.id}/lease/release", headers=auth_headers(AUTH_SUBJECT), params={"window": "win-b"})
    db_session.refresh(page)
    assert page.leased_by is None


def test_take_over_never_takes_a_page_from_another_reviewer(client, db_session, tmp_path):
    project, page = _make_page_with_run(db_session, tmp_path, {"lines": [{"n": 1, "text": "Hello"}]})
    _add_member(db_session, AUTH_SUBJECT, project.id, "editor")
    _add_member(db_session, "editor-b", project.id, "editor")
    _lease(client, project, page, _window(AUTH_SUBJECT, "win-a"))

    resp = _lease(client, project, page, _window("editor-b", "win-x"), take_over="true")
    assert resp.status_code == 409
    assert resp.headers["X-Conflict"] == "lease_held"
    assert AUTH_SUBJECT in resp.json()["detail"]


def test_a_page_already_marked_reviewed_cannot_be_reopened_for_review(client, db_session, tmp_path):
    project, page = _make_page_with_run(db_session, tmp_path, {"lines": [{"n": 1, "text": "Hello"}]})
    _add_member(db_session, AUTH_SUBJECT, project.id, "editor")
    win_a = _window(AUTH_SUBJECT, "win-a")
    _lease(client, project, page, win_a)
    body = {"lines": [{"n": 1, "text": "done", "new_paragraph": True}], "mark_reviewed": True}
    assert client.put(f"/projects/{project.id}/pages/{page.id}/text", json=body, headers=win_a).status_code == 200

    # A second window whose queue hasn't caught up yet.
    resp = _lease(client, project, page, _window(AUTH_SUBJECT, "win-b"))
    assert resp.status_code == 409
    assert resp.headers["X-Conflict"] == "not_awaiting_review"
    assert "already marked reviewed" in resp.json()["detail"]


def test_a_save_based_on_an_old_copy_of_the_text_is_refused(client, db_session, tmp_path):
    project, page = _make_page_with_run(db_session, tmp_path, {"lines": [{"n": 1, "text": "Hello"}]})
    _add_member(db_session, AUTH_SUBJECT, project.id, "editor")
    headers = auth_headers(AUTH_SUBJECT)
    v0 = client.get(f"/projects/{project.id}/pages/{page.id}", headers=headers).json()["text_version"]
    assert v0

    resp = _save(client, project, page, headers, "first", base_version=v0)
    assert resp.status_code == 200
    v1 = resp.json()["text_version"]
    assert v1 and v1 != v0

    # Another editor saved on top of v0 too late: refused, text kept.
    resp = _save(client, project, page, headers, "based on the old copy", base_version=v0)
    assert resp.status_code == 409
    assert resp.headers["X-Conflict"] == "stale"
    db_session.refresh(page)
    assert page.text.text == "first"

    assert _save(client, project, page, headers, "second", base_version=v1).status_code == 200
    # An older client that sends no version isn't checked.
    assert _save(client, project, page, headers, "legacy").status_code == 200


def test_the_reading_screen_edit_checks_and_bumps_the_text_version(client, db_session, tmp_path):
    project, page = _make_page_with_run(db_session, tmp_path, {"lines": [{"n": 1, "text": "Hello"}, {"n": 2, "text": "World"}]})
    _add_member(db_session, AUTH_SUBJECT, project.id, "editor")
    headers = auth_headers(AUTH_SUBJECT)
    v0 = client.get(f"/projects/{project.id}/pages/{page.id}", headers=headers).json()["text_version"]
    url = f"/projects/{project.id}/pages/{page.id}/line-range"

    resp = client.put(url, json={"start_line": None, "end_line": None, "text": "Edited", "mark_reviewed": False, "base_version": v0}, headers=headers)
    assert resp.status_code == 200
    v1 = resp.json()["text_version"]
    assert v1 != v0

    # A review window still holding v0 can't overwrite it now.
    resp = _save(client, project, page, headers, "review window's old copy", base_version=v0)
    assert resp.status_code == 409
    assert resp.headers["X-Conflict"] == "stale"

    # Nor can a reading screen that loaded before a review save.
    v2 = _save(client, project, page, headers, "review save", base_version=v1).json()["text_version"]
    resp = client.put(url, json={"start_line": None, "end_line": None, "text": "stale", "mark_reviewed": False, "base_version": v1}, headers=headers)
    assert resp.status_code == 409
    db_session.refresh(page)
    assert page.text.version == v2


def test_a_new_transcription_result_bumps_the_text_version(db_session, tmp_path):
    from app.services.transcription_results import attach_transcription

    project, page = _make_page_with_run(db_session, tmp_path, {"lines": [{"n": 1, "text": "Hello"}]})
    before = page.text.version
    run = Run(page_id=page.id, engine="cli", model="claude-sonnet-5-5", raw_json={"lines": [{"n": 1, "text": "Re-run"}]})
    db_session.add(run)
    db_session.flush()
    attach_transcription(db_session, page, run, run.raw_json)
    db_session.commit()
    db_session.refresh(page)
    assert page.text.version != before


def test_review_queue_says_which_pages_this_window_holds(client, db_session, tmp_path):
    project, page = _make_page_with_run(db_session, tmp_path, {"lines": [{"n": 1, "text": "Hello"}]})
    _add_member(db_session, AUTH_SUBJECT, project.id, "editor")
    _lease(client, project, page, _window(AUTH_SUBJECT, "win-a"))

    def item(window):
        resp = client.get(f"/projects/{project.id}/pages/review-queue", headers=_window(AUTH_SUBJECT, window))
        return next(i for i in resp.json() if i["page_id"] == page.id)

    assert item("win-a")["leased_here"] is True
    other = item("win-b")
    assert other["leased_here"] is False
    assert other["leased_by_name"] == AUTH_SUBJECT



def test_review_version_changes_with_flags_and_dates_not_just_text(client, db_session, tmp_path):
    # The review screen uses it to tell whether a prefetched copy of the
    # next page is still current -- text_version alone missed a flag
    # resolved or a date confirmed elsewhere in the meantime.
    raw_json = {"lines": [{"n": 1, "text": "October 27, 2008"}, {"n": 2, "text": "Hello wrld"}]}
    span = Span(line=2, text="wrld", alts=["world"], reason="unclear", kind="uncertain")
    project, page = _make_page_with_run(db_session, tmp_path, raw_json, spans=[span])
    _add_member(db_session, AUTH_SUBJECT, project.id, "editor")
    headers = _window(AUTH_SUBJECT, "win-a")
    base = f"/projects/{project.id}/pages/{page.id}"

    v0 = client.get(base, headers=headers).json()["review_version"]
    assert client.post(f"{base}/lease", headers=headers).json()["review_version"] == v0  # same value both ways
    assert client.get(base, headers=headers).json()["review_version"] == v0  # stable when nothing changed

    client.post(f"{base}/flags/{span.id}/resolve", json={"accept_alt": 0}, headers=headers)
    v1 = client.get(base, headers=headers).json()["review_version"]
    assert v1 != v0

    client.post(f"{base}/date-markers", json={"line_n": 1, "date": "2008-10-27", "raw_text": "October 27, 2008"}, headers=headers)
    v2 = client.post(f"{base}/lease", headers=headers).json()["review_version"]
    assert v2 not in (v0, v1)


def test_a_request_without_a_window_id_is_not_a_wildcard(client, db_session, tmp_path):
    project, page = _make_page_with_run(db_session, tmp_path, {"lines": [{"n": 1, "text": "Hello"}]})
    _add_member(db_session, AUTH_SUBJECT, project.id, "editor")
    windowless = auth_headers(AUTH_SUBJECT)
    _lease(client, project, page, _window(AUTH_SUBJECT, "win-a"))

    # Used to match any window of the same person, so an old tab could
    # edit a page another of their windows held.
    resp = _save(client, project, page, windowless, "from an old tab")
    assert resp.status_code == 409
    assert resp.headers["X-Conflict"] == "lease_held_by_you"
    assert _lease(client, project, page, windowless).status_code == 409


def test_the_reading_screen_cannot_edit_a_page_open_on_the_review_screen(client, db_session, tmp_path):
    project, page = _make_page_with_run(db_session, tmp_path, {"lines": [{"n": 1, "text": "Hello"}]})
    _add_member(db_session, AUTH_SUBJECT, project.id, "editor")
    _add_member(db_session, "editor-b", project.id, "editor")
    url = f"/projects/{project.id}/pages/{page.id}/line-range"
    body = {"start_line": None, "end_line": None, "text": "Edited from the reading screen", "mark_reviewed": False}

    # Someone else is reviewing it.
    _lease(client, project, page, _window("editor-b", "win-x"))
    resp = client.put(url, json=body, headers=_window(AUTH_SUBJECT, "reader"))
    assert resp.status_code == 409
    assert resp.headers["X-Conflict"] == "lease_held"
    assert "editor-b is reviewing this page" in resp.json()["detail"]

    # The same person has it open on the review screen in another window.
    client.post(f"/projects/{project.id}/pages/{page.id}/lease/release", headers=_window("editor-b", "win-x"))
    _lease(client, project, page, _window(AUTH_SUBJECT, "review-win"))
    resp = client.put(url, json=body, headers=_window(AUTH_SUBJECT, "reader"))
    assert resp.status_code == 409
    assert resp.headers["X-Conflict"] == "lease_held_by_you"
    assert "open on the review screen" in resp.json()["detail"]
    db_session.refresh(page)
    assert page.text.text == "whatever"

    # Free again: the edit goes through.
    client.post(f"/projects/{project.id}/pages/{page.id}/lease/release", headers=_window(AUTH_SUBJECT, "review-win"))
    assert client.put(url, json=body, headers=_window(AUTH_SUBJECT, "reader")).status_code == 200


def test_a_deferred_page_is_left_out_of_the_review_queue_and_cannot_be_opened_for_review(client, db_session, tmp_path):
    # Deferred after it was transcribed: not journal content, nothing to
    # review (audit #19 -- one such page sat in the live queue).
    project, page = _make_page_with_run(db_session, tmp_path, {"lines": [{"n": 1, "text": "A caption on a drawing."}]})
    _add_member(db_session, AUTH_SUBJECT, project.id, "editor")
    page.deferred = True
    db_session.commit()

    queue = client.get(f"/projects/{project.id}/pages/review-queue", headers=auth_headers(AUTH_SUBJECT)).json()
    assert page.id not in [i["page_id"] for i in queue]

    resp = _lease(client, project, page, _window(AUTH_SUBJECT, "win-a"))
    assert resp.status_code == 409
    assert resp.headers["X-Conflict"] == "not_awaiting_review"
    assert "set aside" in resp.json()["detail"]
