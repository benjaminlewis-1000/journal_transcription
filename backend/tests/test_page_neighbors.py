"""The words around a page that the review screen shows as read-only
context (app/services/page_neighbors.py)."""
from app.models import Notebook, OcrRun, Page, PageText, Project, Run, Scan
from app.services.ocr_align import pack_word
from app.services.page_neighbors import page_neighbors
from tests.conftest import TEST_CROP, auth_headers, local_scans_folder


def _notebook(db):
    project = Project(name="P", source_type="local", source_path_or_folder_id="/x")
    db.add(project)
    db.flush()
    nb = Notebook(project_id=project.id, label="nb", sort_key="nb")
    db.add(nb)
    db.flush()
    return nb


def _page(db, nb, seq, lines=None, status="reviewed", deferred=False, ocr_rows=None):
    scan = Scan(notebook_id=nb.id, filename=f"s{seq}.jpg", source_ref="/x", file_hash=f"h{seq}")
    db.add(scan)
    db.flush()
    page = Page(scan_id=scan.id, notebook_id=nb.id, seq=seq, crop=TEST_CROP, status=status, deferred=deferred)
    db.add(page)
    db.flush()
    if lines is not None:
        run = Run(page_id=page.id, engine="cli", model="m", raw_json={"lines": [{"n": i + 1, "text": t} for i, t in enumerate(lines)]})
        db.add(run)
        db.flush()
        db.add(PageText(page_id=page.id, run_id=run.id, text=" ".join(lines)))
    if ocr_rows is not None:
        words = []
        for row_i, row in enumerate(ocr_rows):
            for word_i, word in enumerate(row):
                x, y = 100 * word_i, 100 * row_i
                words.append(pack_word(word, {"vertices": [{"x": x, "y": y}, {"x": x + 80, "y": y}, {"x": x + 80, "y": y + 40}, {"x": x, "y": y + 40}]}))
        db.add(OcrRun(page_id=page.id, words=words))
    db.flush()
    return page


def test_the_last_and_first_ten_words_across_lines(db_session):
    nb = _notebook(db_session)
    _page(db_session, nb, 0, ["one two three four five six", "seven eight nine ten eleven twelve", "When", ""])
    middle = _page(db_session, nb, 1, ["Middle."])
    _page(db_session, nb, 2, ["I went to the market early, they", "gave me a card", "and more"], status="transcribed")

    around = page_neighbors(db_session, middle)

    assert around["previous"] == {
        "page_seq": 0, "text": "four five six seven eight nine ten eleven twelve When", "cut": True, "source": "reviewed"
    }
    assert around["next"] == {
        "page_seq": 2, "text": "I went to the market early, they gave me a", "cut": True, "source": "transcribed"
    }


def test_deferred_and_blank_pages_are_looked_past_like_stitch_does(db_session):
    nb = _notebook(db_session)
    _page(db_session, nb, 0, ["Before the doodle."])
    _page(db_session, nb, 1, ["A caption."], deferred=True)
    _page(db_session, nb, 2, ["", "   "])
    middle = _page(db_session, nb, 3, ["Middle."])

    assert page_neighbors(db_session, middle)["previous"] == {"page_seq": 0, "text": "Before the doodle.", "cut": False, "source": "reviewed"}


def test_an_untranscribed_page_falls_back_to_vision_reading_it(db_session):
    nb = _notebook(db_session)
    _page(db_session, nb, 0, status="ready", ocr_rows=[["top", "row"], ["a", "b", "c", "d", "e", "f"], ["walking", "by", "the", "river"]])
    middle = _page(db_session, nb, 1, ["Middle."])
    _page(db_session, nb, 2, status="ready", ocr_rows=[["the", "river."], ["next", "row"]])

    around = page_neighbors(db_session, middle)

    assert around["previous"] == {"page_seq": 0, "text": "a b c d e f walking by the river", "cut": True, "source": "ocr"}
    assert around["next"] == {"page_seq": 2, "text": "the river. next row", "cut": False, "source": "ocr"}


def test_a_page_with_no_text_and_no_ocr_says_so_and_the_notebooks_ends_are_none(db_session):
    nb = _notebook(db_session)
    first = _page(db_session, nb, 0, ["Only the first."])
    _page(db_session, nb, 1, status="ready")

    around = page_neighbors(db_session, first)

    assert around["previous"] is None
    assert around["next"] == {"page_seq": 1, "text": None, "cut": False, "source": "none"}


def test_the_route_answers_for_its_own_project_only(client, db_session, monkeypatch, tmp_path):
    from app.config import Settings

    monkeypatch.setattr("app.config._base_settings", lambda: Settings(journal_data_dir=str(tmp_path)))
    headers = auth_headers("root", "journal-admins")
    make = lambda name: client.post(  # noqa: E731
        "/projects",
        json={"name": name, "source_type": "local", "source_path_or_folder_id": str(local_scans_folder(tmp_path)), "languages": ["en"]},
        headers=headers,
    ).json()["id"]
    mine, other = make("Mine"), make("Other")
    nb = Notebook(project_id=mine, label="nb", sort_key="nb")
    db_session.add(nb)
    db_session.flush()
    _page(db_session, nb, 0, ["Before."])
    middle = _page(db_session, nb, 1, ["Middle."])
    db_session.commit()

    ok = client.get(f"/projects/{mine}/pages/{middle.id}/neighbors", headers=headers)
    assert ok.status_code == 200
    assert ok.json()["previous"]["text"] == "Before."
    assert client.get(f"/projects/{other}/pages/{middle.id}/neighbors", headers=headers).status_code == 404
