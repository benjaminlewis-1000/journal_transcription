"""Where a boxed picture goes in an entry (stitch.py's _picture_slots,
Entry.pictures) and in the exports: right after the last line the box
reaches, alongside the text, never instead of it."""
import zipfile
from datetime import date

from PIL import Image

from app.models import DateMarker, Notebook, Page, PagePicture, PageText, Project, Run, Scan
from app.services import export as export_service
from app.services.stitch import stitch_notebook
from tests.conftest import TEST_CROP

LINES = ["We called it the clubhouse, and here it is", 'in "secret" code:', "Q/x |3.141.. | a.b", "Music, art, and other things..."]
TOPS = [100, 200, 300, 400]  # each line's top on the page picture


def _notebook(db, tmp_path):
    project = Project(name="P", source_type="local", source_path_or_folder_id=str(tmp_path))
    db.add(project)
    db.flush()
    nb = Notebook(project_id=project.id, label="Journal 1", sort_key="1")
    db.add(nb)
    db.flush()
    return nb


def _page(db, nb, tmp_path, seq, lines, tops=None, boxes=(), new_paragraph_first=True):
    original = tmp_path / f"p{seq}.jpg"
    Image.new("RGB", (800, 1000), "white").save(original, "JPEG")
    scan = Scan(notebook_id=nb.id, filename=f"p{seq}.jpg", source_ref=str(original), file_hash=f"h{seq}")
    db.add(scan)
    db.flush()
    page = Page(scan_id=scan.id, notebook_id=nb.id, seq=seq, crop=TEST_CROP, status="reviewed")
    db.add(page)
    db.flush()
    raw = [{"n": i + 1, "text": t, "new_paragraph": i == 0 and new_paragraph_first} for i, t in enumerate(lines)]
    run = Run(page_id=page.id, engine="cli", model="m", raw_json={"lines": raw})
    if tops is not None:
        run.line_anchors = {str(line["n"]): top for line, top in zip(raw, tops)}
    db.add(run)
    db.flush()
    db.add(PageText(page_id=page.id, run_id=run.id, text="\n".join(lines)))
    for x0, y0, x1, y1 in boxes:
        db.add(PagePicture(page_id=page.id, x0=x0, y0=y0, x1=x1, y1=y1))
    db.flush()
    return page


def _around(entry, before, after, picture_index=0):
    """The picture sits exactly between text ending `before` and text starting `after`."""
    offset = entry.pictures[picture_index]["offset"]
    return entry.text[:offset].endswith(before) and entry.text[offset:].startswith(after)


def test_a_box_around_a_line_goes_right_after_that_line_and_the_text_stays(db_session, tmp_path):
    nb = _notebook(db_session, tmp_path)
    _page(db_session, nb, tmp_path, 0, LINES, TOPS, boxes=[(40, 290, 600, 360)])  # around the symbols line

    (entry,) = stitch_notebook(db_session, nb)

    assert "Q/x |3.141.. | a.b" in entry.text  # alongside, not instead
    assert _around(entry, 'code: Q/x |3.141.. | a.b', " Music, art")
    assert entry.pictures[0]["page_seq"] == 0


def test_a_box_above_every_line_goes_first_and_one_below_them_goes_last(db_session, tmp_path):
    nb = _notebook(db_session, tmp_path)
    _page(db_session, nb, tmp_path, 0, LINES, TOPS, boxes=[(40, 10, 600, 80), (40, 500, 600, 700)])

    (entry,) = stitch_notebook(db_session, nb)

    assert [p["offset"] for p in entry.pictures] == [0, len(entry.text)]


def test_a_page_without_line_positions_puts_its_pictures_after_its_last_line(db_session, tmp_path):
    nb = _notebook(db_session, tmp_path)
    _page(db_session, nb, tmp_path, 0, LINES, tops=None, boxes=[(40, 10, 600, 80)])

    (entry,) = stitch_notebook(db_session, nb)

    assert entry.pictures[0]["offset"] == len(entry.text)


def test_a_picture_on_the_second_page_of_an_entry_lands_after_its_line_there(db_session, tmp_path):
    nb = _notebook(db_session, tmp_path)
    _page(db_session, nb, tmp_path, 0, ["First page ends mid"], [100])
    _page(db_session, nb, tmp_path, 1, ["sentence here.", "A drawing below:", "After it."], [100, 200, 300], boxes=[(40, 210, 600, 280)], new_paragraph_first=False)

    (entry,) = stitch_notebook(db_session, nb)

    assert entry.text == "First page ends mid sentence here. A drawing below: After it."
    assert _around(entry, "here. A drawing below:", " After it.")


def test_a_picture_after_a_date_marker_goes_with_the_new_entry(db_session, tmp_path):
    nb = _notebook(db_session, tmp_path)
    page = _page(db_session, nb, tmp_path, 0, ["Old day ends.", "Mon, 3/5/12", "A sketch:", "More."], [100, 200, 300, 400], boxes=[(40, 310, 600, 380)])
    db_session.add(DateMarker(page_id=page.id, line_n=2, date=date(2012, 3, 5)))
    db_session.flush()

    first, second = stitch_notebook(db_session, nb)

    assert first.pictures == []
    assert _around(second, "Mon, 3/5/12 A sketch:", " More.")


def test_a_page_with_only_a_picture_on_it_still_shows_it(db_session, tmp_path):
    nb = _notebook(db_session, tmp_path)
    _page(db_session, nb, tmp_path, 0, ["Before the drawing."], [100])
    _page(db_session, nb, tmp_path, 1, [""], tops=None, boxes=[(40, 40, 700, 900)])
    _page(db_session, nb, tmp_path, 2, ["After it."], [100], new_paragraph_first=False)

    (entry,) = stitch_notebook(db_session, nb)

    assert entry.text == "Before the drawing. After it."
    assert entry.pictures[0]["offset"] == len("Before the drawing.")
    assert entry.pictures[0]["page_seq"] == 1


def test_exports_put_the_picture_at_its_spot(db_session, tmp_path):
    nb = _notebook(db_session, tmp_path)
    _page(db_session, nb, tmp_path, 0, ["Bread & butter:", "Music, art."], [100, 200], boxes=[(40, 110, 600, 180)])
    stitch_notebook(db_session, nb)
    db_session.commit()

    md = export_service.export_markdown(db_session, nb, tmp_path / "out.md").read_text()
    assert "Bread & butter:\n\n[picture, page 1]\n\nMusic, art." in md  # seq 0, counted from 1

    for edition in ("text", "full"):
        epub_path = export_service.export_epub(db_session, nb, tmp_path / f"out-{edition}.epub", edition=edition)
        with zipfile.ZipFile(epub_path) as book:
            chapter = next(book.read(n).decode() for n in book.namelist() if "entry_" in n)
            pictures = [n for n in book.namelist() if "picture_" in n]
        assert "Bread &amp; butter:" in chapter  # escaped, so the chapter stays valid
        assert 'class="picture"' in chapter and '<img src="images/picture_' in chapter
        assert 'alt="A picture from page 1"' in chapter
        assert chapter.index("butter:") < chapter.index('class="picture"') < chapter.index("Music")
        assert len(pictures) == 1


def test_a_box_that_just_clips_the_next_line_goes_after_the_line_it_takes_in(db_session, tmp_path):
    # Lines start at 100, 200, 300, 400 (100 px apart). The box ends at 320:
    # into the top of the symbols line (300), but not past its middle (350).
    nb = _notebook(db_session, tmp_path)
    _page(db_session, nb, tmp_path, 0, LINES, TOPS, boxes=[(40, 190, 600, 320)])

    (entry,) = stitch_notebook(db_session, nb)

    assert _around(entry, 'in "secret" code:', " Q/x")


def test_saved_positions_match_lines_by_number_whether_11_or_11_point_0(db_session, tmp_path):
    nb = _notebook(db_session, tmp_path)
    page = _page(db_session, nb, tmp_path, 0, LINES, TOPS, boxes=[(40, 290, 600, 360)])
    pt = db_session.get(PageText, page.id)
    pt.lines_json = [{"n": float(i + 1), "text": t, "new_paragraph": i == 0} for i, t in enumerate(LINES)]  # as an edit saves them
    db_session.flush()

    (entry,) = stitch_notebook(db_session, nb)

    assert _around(entry, "Q/x |3.141.. | a.b", " Music, art")  # not the end of the page


def _ocr(db, page, rows):
    """Vision's words, one row per (top, text)."""
    from app.models import OcrRun
    from app.services.ocr_align import pack_word

    words = []
    for top, text in rows:
        for i, word in enumerate(text.split()):
            x = 40 + 90 * i
            words.append(pack_word(word, {"vertices": [{"x": x, "y": top}, {"x": x + 80, "y": top}, {"x": x + 80, "y": top + 40}, {"x": x, "y": top + 40}]}))
    db.add(OcrRun(page_id=page.id, words=words))
    db.flush()


def test_lines_a_reading_screen_edit_re_split_are_found_by_their_words(db_session, tmp_path):
    # The edit left three lines with numbers between the old ones and no
    # saved positions; Vision's words say where they start.
    nb = _notebook(db_session, tmp_path)
    page = _page(db_session, nb, tmp_path, 0, LINES, TOPS, boxes=[(40, 290, 600, 360)])
    db_session.get(PageText, page.id).lines_json = [
        {"n": 1.25, "text": 'We called it the clubhouse, and here it is in "secret" code:', "new_paragraph": True},
        {"n": 2.5, "text": "Q/x |3.141.. | a.b", "new_paragraph": False},
        {"n": 3.75, "text": "Music, art, and other things...", "new_paragraph": False},
    ]
    _ocr(db_session, page, [(100, "We called it the clubhouse, and here it is"), (200, 'in "secret" code:'), (300, "Qlx 13.141 ab"), (400, "Music, art, and other things...")])
    db_session.flush()

    (entry,) = stitch_notebook(db_session, nb)

    assert _around(entry, "Q/x |3.141.. | a.b", " Music, art")


def test_a_line_that_cant_be_found_still_keeps_the_picture_before_the_next_known_line(db_session, tmp_path):
    nb = _notebook(db_session, tmp_path)
    page = _page(db_session, nb, tmp_path, 0, LINES, TOPS, boxes=[(40, 290, 600, 360)])
    db_session.get(PageText, page.id).lines_json = [
        {"n": 1.5, "text": 'We called it the clubhouse, and here it is in "secret" code: Q/x |3.141.. | a.b', "new_paragraph": True},
        {"n": 4.0, "text": "Music, art, and other things...", "new_paragraph": False},
    ]
    _ocr(db_session, page, [(400, "Music, art, and other things...")])  # Vision read nothing else
    db_session.flush()

    (entry,) = stitch_notebook(db_session, nb)

    assert _around(entry, "Q/x |3.141.. | a.b", " Music, art")
