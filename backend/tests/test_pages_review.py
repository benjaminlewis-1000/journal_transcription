import pytest

from app.models import Notebook, OcrRun, OcrWord, Page, PageText, Project, Run, Scan, Span
from app.services.ocr_align import OcrWordLike
from app.services.pages_review import (
    _apply_even_spacing_cadence,
    assemble_paragraph_text,
    build_review_detail,
    ensure_review_cache,
)

OWNER = "admin-a"


def test_assemble_paragraph_text_joins_within_and_breaks_between_paragraphs():
    lines = [
        {"n": 1, "text": "First line of", "new_paragraph": True},
        {"n": 2, "text": "the opening paragraph.", "new_paragraph": False},
        {"n": 3, "text": "A new thought starts here.", "new_paragraph": True},
    ]
    assert assemble_paragraph_text(lines) == "First line of the opening paragraph.\n\nA new thought starts here."


def test_assemble_paragraph_text_skips_blank_lines():
    lines = [
        {"n": 1, "text": "Some text.", "new_paragraph": True},
        {"n": 2, "text": "   ", "new_paragraph": False},
        {"n": 3, "text": "More text.", "new_paragraph": False},
    ]
    assert assemble_paragraph_text(lines) == "Some text. More text."


def _make_page_with_run(db, tmp_path, raw_json, spans=()):
    project = Project(name="p", source_type="local", source_path_or_folder_id=str(tmp_path), credential_owner_id=OWNER)
    db.add(project)
    db.flush()
    notebook = Notebook(project_id=project.id, label="nb", sort_key="nb")
    db.add(notebook)
    db.flush()
    img_path = tmp_path / "p0.jpg"
    img_path.write_bytes(b"fake-jpeg-bytes")
    scan = Scan(notebook_id=notebook.id, filename="p0.jpg", source_ref=str(img_path), file_hash="h0")
    db.add(scan)
    db.flush()
    page = Page(scan_id=scan.id, notebook_id=notebook.id, seq=0, side="single", image_path=str(img_path), status="transcribed")
    db.add(page)
    db.flush()
    run = Run(page_id=page.id, engine="cli", model="claude-sonnet-5-5", raw_json=raw_json)
    db.add(run)
    db.flush()
    db.add(PageText(page_id=page.id, run_id=run.id, text="whatever"))
    for s in spans:
        db.add(s)
        s.run_id = run.id
    db.commit()
    db.refresh(page)
    return page


def test_build_review_detail_without_ocr_leaves_bbox_none(db_session, tmp_path):
    raw_json = {"lines": [{"n": 1, "text": "Hello world", "new_paragraph": True}]}
    span = Span(line=1, text="Hello", alts=["Hallo"], reason="unclear", kind="uncertain")
    page = _make_page_with_run(db_session, tmp_path, raw_json, spans=[span])

    detail = build_review_detail(db_session, page)

    assert detail["lines"] == [{"n": 1, "text": "Hello world", "new_paragraph": True, "y": None, "inserted": False}]
    assert detail["flags"][0]["bbox"] is None
    assert detail["flags"][0]["kind"] == "uncertain"


def test_build_review_detail_resolves_bbox_from_ocr_words(db_session, tmp_path):
    raw_json = {"lines": [{"n": 1, "text": "Our large group meeting", "new_paragraph": True}]}
    span = Span(line=1, text="large", alts=[], reason="unclear", kind="uncertain")
    page = _make_page_with_run(db_session, tmp_path, raw_json, spans=[span])

    ocr_run = OcrRun(page_id=page.id, engine="google_vision", raw_json={})
    db_session.add(ocr_run)
    db_session.flush()
    for i, text in enumerate(["Our", "large", "group", "meeting"]):
        x0 = i * 100
        db_session.add(
            OcrWord(
                ocr_run_id=ocr_run.id,
                line=0,
                text=text,
                bbox={"vertices": [{"x": x0, "y": 10}, {"x": x0 + 90, "y": 10}, {"x": x0 + 90, "y": 30}, {"x": x0, "y": 30}]},
            )
        )
    db_session.commit()

    detail = build_review_detail(db_session, page)

    assert detail["flags"][0]["bbox"] == {"x0": 100, "y0": 10, "x1": 190, "y1": 30}
    assert detail["flags"][0]["bbox_approx"] is False
    assert detail["lines"][0]["y"] == 10  # top edge of the whole line's merged bbox (y0=10, y1=30)


def test_build_review_detail_locates_a_flag_even_when_row_and_line_counts_drift(db_session, tmp_path):
    # Reproduces a real page: cluster_rows merged two physical lines'
    # words into one detected row elsewhere on the page, so num_rows (4)
    # ends up short of num_lines (5) -- map_line_to_row's purely
    # positional, proportional mapping has no way to notice that, and
    # ends up pointing line 3 (our flagged line) at row 2, which actually
    # holds line 4's words ("juliet kilo lima"), not line 3's own
    # ("golf hotel india"). A flag search that trusted that row
    # assignment at all (even loosely, via a window around it) would
    # miss "hotel" entirely -- it's found here because the search runs
    # against every OCR word on the page, independent of any row mapping.
    raw_json = {
        "lines": [
            {"n": 1, "text": "alpha bravo charlie", "new_paragraph": True},
            {"n": 2, "text": "delta echo foxtrot", "new_paragraph": False},
            {"n": 3, "text": "golf hotel india", "new_paragraph": False},
            {"n": 4, "text": "juliet kilo lima", "new_paragraph": False},
            {"n": 5, "text": "mike november oscar", "new_paragraph": False},
        ]
    }
    span = Span(line=3, text="hotel", alts=[], reason="unclear", kind="uncertain")
    page = _make_page_with_run(db_session, tmp_path, raw_json, spans=[span])

    ocr_run = OcrRun(page_id=page.id, engine="google_vision", raw_json={})
    db_session.add(ocr_run)
    db_session.flush()
    # Row 0 merges lines 1 and 2's words together (the simulated
    # cluster_rows mistake) -- 4 detected rows for 5 real transcript lines.
    rows = [
        ["alpha", "bravo", "charlie", "delta", "echo", "foxtrot"],
        ["golf", "hotel", "india"],
        ["juliet", "kilo", "lima"],
        ["mike", "november", "oscar"],
    ]
    for row_i, words in enumerate(rows):
        y0 = row_i * 100 + 10
        for word_i, text in enumerate(words):
            x0 = word_i * 100
            db_session.add(
                OcrWord(
                    ocr_run_id=ocr_run.id,
                    line=0,
                    text=text,
                    bbox={"vertices": [{"x": x0, "y": y0}, {"x": x0 + 90, "y": y0}, {"x": x0 + 90, "y": y0 + 20}, {"x": x0, "y": y0 + 20}]},
                )
            )
    db_session.commit()

    detail = build_review_detail(db_session, page)

    assert detail["flags"][0]["bbox"] == {"x0": 100, "y0": 110, "x1": 190, "y1": 130}  # "hotel", row 1, not row 2
    assert detail["flags"][0]["bbox_approx"] is False


def test_build_review_detail_word_count_fallback_uses_reading_order_not_storage_order(db_session, tmp_path):
    # Reproduces a real page: the OCR words came back from storage in an
    # order that is *not* reading order (Vision's own internal block
    # grouping interleaved a later row's words with an earlier row's),
    # confirmed on a real page where this put several words from one row
    # in the middle of another row's words with nothing to do with text
    # ambiguity. The word-count position estimate (the fallback used when
    # no text candidate is found at all) implicitly assumes the OCR word
    # list it's given is already in reading order -- fed the raw storage
    # order, it picked out the wrong row's words entirely.
    raw_json = {
        "lines": [
            {"n": 1, "text": "ignored ignored", "new_paragraph": True},
            {"n": 2, "text": "also ignored", "new_paragraph": False},
        ]
    }
    # "zzzz" doesn't appear verbatim in line 2's own text, and shares no
    # vocabulary with any OCR word below -- locate_phrase finds nothing,
    # forcing this flag down the word-count-only fallback path.
    span = Span(line=2, text="zzzz", alts=[], reason="unclear", kind="uncertain")
    page = _make_page_with_run(db_session, tmp_path, raw_json, spans=[span])

    ocr_run = OcrRun(page_id=page.id, engine="google_vision", raw_json={})
    db_session.add(ocr_run)
    db_session.flush()

    def add_word(text, x0, y0):
        db_session.add(
            OcrWord(
                ocr_run_id=ocr_run.id,
                line=0,
                text=text,
                bbox={"vertices": [{"x": x0, "y": y0}, {"x": x0 + 90, "y": y0}, {"x": x0 + 90, "y": y0 + 20}, {"x": x0, "y": y0 + 20}]},
            )
        )

    # Row 0 (y=10): aaa, bbb, ccc, ddd. Row 1 (y=110): eee, fff, ggg, hhh.
    # Stored (insertion) order deliberately interleaves the two rows --
    # simulating Vision's own non-reading-order block grouping -- so a
    # naive "4th/5th word in storage order" read ends up at row 0's
    # "ccc"/"ddd" even though the flag is on line 2, which belongs to row 1.
    add_word("aaa", 0, 10)
    add_word("bbb", 100, 10)
    add_word("eee", 0, 110)
    add_word("fff", 100, 110)
    add_word("ccc", 200, 10)
    add_word("ddd", 300, 10)
    add_word("ggg", 200, 110)
    add_word("hhh", 300, 110)
    db_session.commit()

    detail = build_review_detail(db_session, page)

    assert detail["flags"][0]["bbox"] == {"x0": 0, "y0": 110, "x1": 190, "y1": 130}  # row 1's "eee fff", not row 0's "ccc ddd"
    assert detail["flags"][0]["bbox_approx"] is True


def test_build_review_detail_shows_edited_line_text_not_the_original_transcription(db_session, tmp_path):
    # Confirmed as a real bug: PUT .../text used to only update
    # page_text.text (the paragraph-flowed version), so an edit genuinely
    # saved but the review screen always re-read raw_json["lines"] -- the
    # run's own, never-edited transcription -- and silently showed the
    # original text back on the next load.
    raw_json = {
        "lines": [
            {"n": 1, "text": "Original first line", "new_paragraph": True},
            {"n": 2, "text": "Original second line", "new_paragraph": False},
        ]
    }
    page = _make_page_with_run(db_session, tmp_path, raw_json)
    page.text.lines_json = [
        {"n": 1, "text": "Original first line", "new_paragraph": True},
        {"n": 2, "text": "Edited second line", "new_paragraph": False},
    ]
    db_session.commit()

    detail = build_review_detail(db_session, page)

    assert [line["text"] for line in detail["lines"]] == ["Original first line", "Edited second line"]


def test_build_review_detail_extrapolates_an_inserted_line_before_the_first_real_one(db_session, tmp_path):
    """A line inserted before line 1 (e.g. a date the model never
    transcribed at all -- see effective_lines) has no "before" neighbor
    to interpolate from. It used to fall back to the same y as its one
    real neighbor (line 1), rendering directly on top of it -- it should
    instead be placed one line-pitch above, using the page's own
    established uniform spacing.
    """
    raw_json = {
        "lines": [
            {"n": 1, "text": "First real line here", "new_paragraph": True},
            {"n": 2, "text": "Second real line here", "new_paragraph": False},
            {"n": 3, "text": "Third real line here", "new_paragraph": False},
        ]
    }
    page = _make_page_with_run(db_session, tmp_path, raw_json)
    page.text.lines_json = [{"n": 0.5, "text": "10/27/2008", "new_paragraph": True}, *raw_json["lines"]]
    db_session.commit()

    ocr_run = OcrRun(page_id=page.id, engine="google_vision", raw_json={})
    db_session.add(ocr_run)
    db_session.flush()
    # Offset every word well below 0 so line 1's own anchor isn't near the
    # top-of-image floor -- otherwise extrapolating one pitch above it
    # would get clamped to 0 (see the module docstring on the y<0 floor),
    # masking the pitch-based extrapolation this test actually checks.
    y_offset = 200
    words = "First real line here".split() + "Second real line here".split() + "Third real line here".split()
    for i, text in enumerate(words):
        db_session.add(
            OcrWord(
                ocr_run_id=ocr_run.id,
                line=0,
                text=text,
                bbox={"vertices": [{"x": 0, "y": y_offset + i * 20}, {"x": 90, "y": y_offset + i * 20}, {"x": 90, "y": y_offset + i * 20 + 15}, {"x": 0, "y": y_offset + i * 20 + 15}]},
            )
        )
    db_session.commit()

    detail = build_review_detail(db_session, page)
    by_n = {l["n"]: l for l in detail["lines"]}
    pitch = by_n[2]["y"] - by_n[1]["y"]
    assert by_n[0.5]["y"] == by_n[1]["y"] - pitch
    assert by_n[0.5]["inserted"] is True


def test_build_review_detail_ignores_a_flags_bbox_for_an_inserted_lines_position(db_session, tmp_path):
    """An inserted line's position always comes from the page's own
    uniform line-to-line grid, never from a flag's bbox -- that bbox is
    found by searching the *whole page* for the flag's text (see the
    module docstring), not scoped to this line, so trusting it as a
    line position broke both monotonic ordering and uniform spacing on
    a real page (the date's bbox landed below the very next real
    line's own grid anchor). A flag anchored to this same `n` with a
    wildly different bbox should have zero effect on where the line
    renders.
    """
    raw_json = {
        "lines": [
            {"n": 1, "text": "First real line here", "new_paragraph": True},
            {"n": 2, "text": "Second real line here", "new_paragraph": False},
        ]
    }
    span = Span(line=0, text="10/27/2008", alts=None, reason="year uncertain", kind="uncertain", bbox={"x0": 100, "y0": 999, "x1": 300, "y1": 1020})
    page = _make_page_with_run(db_session, tmp_path, raw_json, spans=[span])
    page.text.lines_json = [{"n": 0, "text": "10/27/2008", "new_paragraph": True}, *raw_json["lines"]]

    ocr_run = OcrRun(page_id=page.id, engine="google_vision", raw_json={})
    db_session.add(ocr_run)
    db_session.flush()
    accepted_run = page.runs[0]
    accepted_run.cached_ocr_run_id = ocr_run.id
    accepted_run.cached_inserted_lines = [0]
    accepted_run.line_anchors = {"1": 200.0, "2": 300.0}
    db_session.commit()

    detail = build_review_detail(db_session, page)
    by_n = {l["n"]: l for l in detail["lines"]}
    pitch = by_n[2]["y"] - by_n[1]["y"]
    assert by_n[0]["y"] == by_n[1]["y"] - pitch  # one uniform pitch above line 1, not the bbox's y0=999
    assert by_n[0]["y"] < by_n[1]["y"] < by_n[2]["y"]


def test_build_review_detail_spaces_out_two_inserted_lines_in_the_same_gap(db_session, tmp_path):
    """Reported live on bfad213a: inserting a date twice by mistake left
    two blank inserted lines both before line 1 -- each only ever looked
    at the same two real neighbors in isolation, so they landed on the
    exact same y, stacked with no way to tell them apart. A run of
    inserted lines between the same two real anchors (or past just one
    end) must be spaced out evenly among themselves, not collapsed.
    """
    raw_json = {
        "lines": [
            {"n": 1, "text": "First real line here", "new_paragraph": True},
            {"n": 2, "text": "Second real line here", "new_paragraph": False},
        ]
    }
    page = _make_page_with_run(db_session, tmp_path, raw_json)
    page.text.lines_json = [
        {"n": 0, "text": "10/27/2008", "new_paragraph": True},
        {"n": 0.5, "text": "", "new_paragraph": True},
        *raw_json["lines"],
    ]

    ocr_run = OcrRun(page_id=page.id, engine="google_vision", raw_json={})
    db_session.add(ocr_run)
    db_session.flush()
    accepted_run = page.runs[0]
    accepted_run.cached_ocr_run_id = ocr_run.id
    accepted_run.cached_inserted_lines = [0, 0.5]
    accepted_run.line_anchors = {"1": 200.0, "2": 300.0}
    db_session.commit()

    detail = build_review_detail(db_session, page)
    by_n = {l["n"]: l for l in detail["lines"]}
    assert by_n[0]["y"] != by_n[0.5]["y"]
    assert by_n[0]["y"] < by_n[0.5]["y"] < by_n[1]["y"]
    # Evenly spaced, not just "somewhere different" -- both gaps equal.
    assert by_n[0.5]["y"] - by_n[0]["y"] == pytest.approx(by_n[1]["y"] - by_n[0.5]["y"])


def test_build_review_detail_shifts_the_whole_page_down_when_extrapolation_goes_negative(db_session, tmp_path):
    """The bug reported live on a1968365: a line inserted above the
    first real line (one full pitch above it) landed below 0 and
    rendered off the top of the viewport. Rather than clamp just that
    one line -- which would compress its gap and break the uniform
    spacing the rest of the page relies on -- every line on the page
    shifts down by the same constant, so the grid (and therefore every
    gap) stays exactly uniform.
    """
    raw_json = {
        "lines": [
            {"n": 1, "text": "First real line here", "new_paragraph": True},
            {"n": 2, "text": "Second real line here", "new_paragraph": False},
        ]
    }
    page = _make_page_with_run(db_session, tmp_path, raw_json)
    page.text.lines_json = [{"n": 0, "text": "10/27/2008", "new_paragraph": True}, *raw_json["lines"]]

    ocr_run = OcrRun(page_id=page.id, engine="google_vision", raw_json={})
    db_session.add(ocr_run)
    db_session.flush()
    accepted_run = page.runs[0]
    accepted_run.cached_ocr_run_id = ocr_run.id
    accepted_run.cached_inserted_lines = [0]
    # Pitch is 100; extrapolating line 0 one pitch above line 1 (45) lands
    # at -55, which is where the bug showed up.
    accepted_run.line_anchors = {"1": 45.0, "2": 145.0}
    db_session.commit()

    detail = build_review_detail(db_session, page)
    by_n = {l["n"]: l for l in detail["lines"]}
    assert by_n[0]["y"] >= 0
    assert by_n[1]["y"] - by_n[0]["y"] == pytest.approx(100.0)
    assert by_n[2]["y"] - by_n[1]["y"] == pytest.approx(100.0)


def test_build_review_detail_pins_the_grid_to_the_real_first_and_last_row(db_session, tmp_path):
    """_apply_even_spacing_cadence fits its uniform grid through the
    second-from-start and second-from-end real anchors (on purpose, to
    not trust a possibly-misdetected edge row in isolation) -- but with
    nothing pinning the fitted grid back to the real first/last row
    afterward, that fit can drift past where those two anchors actually,
    really are. Confirmed live on a page where this put the transcript's
    total rendered height past the bottom of its own source image: the
    first and last line must land exactly on the real first/last row
    that map_line_to_row anchors them to, by construction, no matter how
    the inner grid is fit.
    """
    raw_json = {
        "lines": [
            {"n": 1, "text": "First real line here", "new_paragraph": True},
            {"n": 2, "text": "Second real line here", "new_paragraph": False},
            {"n": 3, "text": "Third real line here", "new_paragraph": False},
            {"n": 4, "text": "Fourth real line here", "new_paragraph": False},
        ]
    }
    page = _make_page_with_run(db_session, tmp_path, raw_json)

    ocr_run = OcrRun(page_id=page.id, engine="google_vision", raw_json={})
    db_session.add(ocr_run)
    db_session.flush()
    # Deliberately uneven real spacing (10 -> 150 -> 500 -> 650) so the
    # second-from-each-end fit (150 -> 500, pitch ~117) would, uncorrected,
    # put line 4 at ~617 -- past the real last row at 650... and line 1
    # at ~33, short of the real first row at 10. Pinning must correct both.
    words = [
        ("First", 10), ("real", 10), ("line", 10), ("here", 10),
        ("Second", 150), ("real", 150), ("line", 150), ("here", 150),
        ("Third", 500), ("real", 500), ("line", 500), ("here", 500),
        ("Fourth", 650), ("real", 650), ("line", 650), ("here", 650),
    ]
    for i, (text, y) in enumerate(words):
        db_session.add(
            OcrWord(
                ocr_run_id=ocr_run.id,
                line=0,
                text=text,
                bbox={"vertices": [{"x": i * 100, "y": y}, {"x": i * 100 + 90, "y": y}, {"x": i * 100 + 90, "y": y + 20}, {"x": i * 100, "y": y + 20}]},
            )
        )
    db_session.commit()

    detail = build_review_detail(db_session, page)
    by_n = {l["n"]: l for l in detail["lines"]}
    assert by_n[1]["y"] == pytest.approx(10)
    assert by_n[4]["y"] == pytest.approx(650)


def test_build_review_detail_counts_an_inserted_line_as_a_real_row_for_detection(db_session, tmp_path):
    """Root cause confirmed live on a1968365: OCR naturally detects a
    human-inserted line with real text (a backfilled date header) as its
    own physical row, same as any other line -- but row detection used
    to count only raw_json["lines"] (the model's original, date-
    excluded output), undercounting real physical rows by one and
    shifting cluster_rows' k-means grouping for every row after that
    point. Here all 4 real rows (the date + 3 body lines) are evenly
    spaced and individually distinguishable; if the date weren't
    counted as a row, forcing 4 real rows into 3 expected groups would
    merge two of them and throw off every following line's own position.
    """
    raw_json = {
        "lines": [
            {"n": 1, "text": "Alpha bravo", "new_paragraph": True},
            {"n": 2, "text": "Charlie delta", "new_paragraph": False},
            {"n": 3, "text": "Echo foxtrot", "new_paragraph": False},
        ]
    }
    page = _make_page_with_run(db_session, tmp_path, raw_json)
    page.text.lines_json = [{"n": 0, "text": "10/27/2008", "new_paragraph": True}, *raw_json["lines"]]
    db_session.commit()

    ocr_run = OcrRun(page_id=page.id, engine="google_vision", raw_json={})
    db_session.add(ocr_run)
    db_session.flush()
    rows_words = [["10/27/2008"], ["Alpha", "bravo"], ["Charlie", "delta"], ["Echo", "foxtrot"]]
    for row_i, words in enumerate(rows_words):
        y = 10 + row_i * 100
        for word_i, text in enumerate(words):
            x0 = word_i * 100
            db_session.add(
                OcrWord(
                    ocr_run_id=ocr_run.id,
                    line=0,
                    text=text,
                    bbox={"vertices": [{"x": x0, "y": y}, {"x": x0 + 90, "y": y}, {"x": x0 + 90, "y": y + 20}, {"x": x0, "y": y + 20}]},
                )
            )
    db_session.commit()

    detail = build_review_detail(db_session, page)
    by_n = {l["n"]: l for l in detail["lines"]}
    assert by_n[0]["y"] == pytest.approx(10)
    assert by_n[1]["y"] == pytest.approx(110)
    assert by_n[2]["y"] == pytest.approx(210)
    assert by_n[3]["y"] == pytest.approx(310)


def test_build_review_detail_falls_back_to_raw_lines_when_never_edited(db_session, tmp_path):
    raw_json = {"lines": [{"n": 1, "text": "Never touched", "new_paragraph": True}]}
    page = _make_page_with_run(db_session, tmp_path, raw_json)

    detail = build_review_detail(db_session, page)

    assert detail["lines"][0]["text"] == "Never touched"


def test_build_review_detail_interpolates_a_line_with_no_confident_match_between_its_neighbors(db_session, tmp_path):
    """OCR exists, but reads this line's words so differently from the
    model's transcription that no text match is confident -- the line
    should still get a position (interpolated between its confidently-
    matched neighbors, assuming even line spacing) rather than None or
    an independent, noisier word-count estimate of its own.
    """
    raw_json = {
        "lines": [
            {"n": 1, "text": "First line of the page here", "new_paragraph": True},
            {"n": 2, "text": "xyjklmq qzvwxpt totally unreadable", "new_paragraph": False},
            {"n": 3, "text": "Last line of the page here", "new_paragraph": False},
        ]
    }
    span = Span(line=2, text="xyjklmq", alts=[], reason="unclear", kind="uncertain")
    page = _make_page_with_run(db_session, tmp_path, raw_json, spans=[span])

    ocr_run = OcrRun(page_id=page.id, engine="google_vision", raw_json={})
    db_session.add(ocr_run)
    db_session.flush()
    # 15 OCR words total, evenly spaced top to bottom, standing in for
    # all 3 lines combined (5 words each) -- Vision's own read of line 2
    # looks nothing like the model's transcription of it.
    words = (
        "First line of the page".split()
        + "completely garbled nonsense words here".split()
        + "Last line of the page".split()
    )
    for i, text in enumerate(words):
        db_session.add(
            OcrWord(
                ocr_run_id=ocr_run.id,
                line=0,
                text=text,
                bbox={"vertices": [{"x": 0, "y": i * 20}, {"x": 90, "y": i * 20}, {"x": 90, "y": i * 20 + 15}, {"x": 0, "y": i * 20 + 15}]},
            )
        )
    db_session.commit()

    detail = build_review_detail(db_session, page)

    line2_y = detail["lines"][1]["y"]
    assert line2_y is not None
    # Interpolated strictly between its two confidently-matched
    # neighbors, not pinned to either one.
    assert detail["lines"][0]["y"] < line2_y < detail["lines"][2]["y"]
    # The flagged word within that same line still uses its own
    # word-count estimate -- that assumption (evenly spaced *lines*)
    # doesn't apply to where a word sits *within* a line.
    assert detail["flags"][0]["bbox"] is not None
    assert detail["flags"][0]["bbox_approx"] is True


def _add_ocr_words(db, page, texts):
    ocr_run = OcrRun(page_id=page.id, engine="google_vision", raw_json={})
    db.add(ocr_run)
    db.flush()
    for i, text in enumerate(texts):
        x0 = i * 100
        db.add(
            OcrWord(
                ocr_run_id=ocr_run.id,
                line=0,
                text=text,
                bbox={"vertices": [{"x": x0, "y": 10}, {"x": x0 + 90, "y": 10}, {"x": x0 + 90, "y": 30}, {"x": x0, "y": 30}]},
            )
        )
    db.commit()
    return ocr_run


def test_ensure_review_cache_noops_without_an_ocr_run(db_session, tmp_path):
    raw_json = {"lines": [{"n": 1, "text": "Hello world", "new_paragraph": True}]}
    page = _make_page_with_run(db_session, tmp_path, raw_json)
    accepted_run = page.runs[0]

    ensure_review_cache(db_session, page)

    assert accepted_run.cached_ocr_run_id is None
    assert accepted_run.line_anchors is None


def test_ensure_review_cache_computes_and_persists_once(db_session, tmp_path, monkeypatch):
    raw_json = {"lines": [{"n": 1, "text": "Our large group meeting", "new_paragraph": True}]}
    span = Span(line=1, text="large", alts=[], reason="unclear", kind="uncertain")
    page = _make_page_with_run(db_session, tmp_path, raw_json, spans=[span])
    ocr_run = _add_ocr_words(db_session, page, ["Our", "large", "group", "meeting"])

    calls = []
    import app.services.pages_review as pr

    real_cluster_rows = pr.cluster_rows
    monkeypatch.setattr(pr, "cluster_rows", lambda *a, **k: (calls.append(1), real_cluster_rows(*a, **k))[1])

    ensure_review_cache(db_session, page)
    accepted_run = page.runs[0]
    assert accepted_run.cached_ocr_run_id == ocr_run.id
    assert accepted_run.line_anchors == {"1": 10.0}  # top edge, not the midpoint
    assert len(calls) == 1

    # A second call against the same OCR run should be a pure cache hit --
    # no further text matching at all.
    ensure_review_cache(db_session, page)
    assert len(calls) == 1


def test_ensure_review_cache_recomputes_when_the_ocr_run_changes(db_session, tmp_path):
    raw_json = {"lines": [{"n": 1, "text": "Our large group meeting", "new_paragraph": True}]}
    page = _make_page_with_run(db_session, tmp_path, raw_json)
    first_ocr = _add_ocr_words(db_session, page, ["Our", "large", "group", "meeting"])

    ensure_review_cache(db_session, page)
    accepted_run = page.runs[0]
    assert accepted_run.cached_ocr_run_id == first_ocr.id

    second_ocr = _add_ocr_words(db_session, page, ["Our", "large", "group", "meeting"])
    ensure_review_cache(db_session, page)
    assert accepted_run.cached_ocr_run_id == second_ocr.id


def test_build_review_detail_reads_cache_without_recomputing(db_session, tmp_path, monkeypatch):
    raw_json = {"lines": [{"n": 1, "text": "Our large group meeting", "new_paragraph": True}]}
    span = Span(line=1, text="large", alts=[], reason="unclear", kind="uncertain")
    page = _make_page_with_run(db_session, tmp_path, raw_json, spans=[span])
    _add_ocr_words(db_session, page, ["Our", "large", "group", "meeting"])

    build_review_detail(db_session, page)  # first call computes and caches

    import app.services.pages_review as pr

    monkeypatch.setattr(pr, "cluster_rows", lambda *a, **k: (_ for _ in ()).throw(AssertionError("should not recompute")))
    monkeypatch.setattr(pr, "locate_phrase", lambda *a, **k: (_ for _ in ()).throw(AssertionError("should not recompute")))

    detail = build_review_detail(db_session, page)  # second call must be a pure cache read
    assert detail["flags"][0]["bbox"] == {"x0": 100, "y0": 10, "x1": 190, "y1": 30}
    assert detail["lines"][0]["y"] == 10


def test_apply_even_spacing_cadence_fills_gaps_between_two_known_anchors():
    # Only two known anchors (two lines apart) -- not enough to skip an
    # edge safely, so both are used directly to fit the grid: pitch 20
    # matches them exactly, filling the gaps in between and projecting
    # outward.
    anchors = [None, None, 100.0, None, 140.0]

    _apply_even_spacing_cadence(anchors)

    assert anchors == [60.0, 80.0, 100.0, 120.0, 140.0]


def test_apply_even_spacing_cadence_leaves_a_single_known_anchor_alone():
    # No second point to fit a line through -- nothing to do.
    anchors = [None, 50.0, None]

    _apply_even_spacing_cadence(anchors)

    assert anchors == [None, 50.0, None]


def test_apply_even_spacing_cadence_snaps_every_line_onto_the_uniform_grid():
    # Ruled notebook paper is at fixed, near-exact pixel intervals --
    # confirmed necessary on a real page: a tolerance-clamp approach
    # tried here previously still left gaps ranging 33-144px on one
    # real page, which a ruled page should never show. index1's
    # measured value (108, implausibly only 8px below index0 -- two
    # distinct lines can't really be that close) is snapped fully onto
    # the grid (250), not just pulled partway toward it. Only 3 known
    # anchors -- not enough to skip both edges and still have two
    # distinct points -- so the literal first/last anchors anchor the fit.
    anchors = [100.0, 108.0, 400.0]

    _apply_even_spacing_cadence(anchors)

    assert anchors == [100.0, 250.0, 400.0]


def test_apply_even_spacing_cadence_fits_through_the_second_anchor_from_each_end():
    # With enough lines to spare (4+), the grid is fit through the
    # *second* anchor from the top and the *second* from the bottom, not
    # the very first/last -- a page's physical top/bottom edges are
    # exactly where row detection is most likely to misdetect a row (a
    # cropped line, a margin smudge, a staple mark), and also exactly
    # where a human reviewer first checks alignment against the real
    # scan. The very first anchor here (10.0) is a wild outlier against
    # an otherwise perfect 100px cadence -- it gets corrected onto the
    # grid like everything else, instead of distorting the whole page's
    # fitted pitch the way including it in the fit would.
    anchors = [10.0, 200.0, 300.0, 400.0, 500.0]

    _apply_even_spacing_cadence(anchors)

    assert anchors == [100.0, 200.0, 300.0, 400.0, 500.0]


def test_apply_even_spacing_cadence_snaps_even_a_well_spaced_anchor_onto_the_grid():
    anchors = [100.0, 250.0, 400.0, 550.0]

    _apply_even_spacing_cadence(anchors)  # already matches the anchors' own spacing exactly

    assert anchors == [100.0, 250.0, 400.0, 550.0]


def test_build_review_detail_fixes_reversed_lines_from_a_bad_ocr_stretch(db_session, tmp_path):
    """Reproduces the real page's exact failure mode: lines in the
    middle of the page whose text doesn't match OCR at all (garbled
    handwriting) fall back to the word-count estimate, and that
    estimate alone put a later line above an earlier one.
    """
    raw_json = {
        "lines": [
            {"n": 1, "text": "Our large group meeting was", "new_paragraph": True},
            {"n": 2, "text": "zxqvwm kjhgfd plonkt wabble", "new_paragraph": False},  # no OCR match at all
            {"n": 3, "text": "frobnicate squiggly nonsense", "new_paragraph": False},  # no OCR match at all
            {"n": 4, "text": "held on Tuesday afternoon here", "new_paragraph": False},
        ]
    }
    page = _make_page_with_run(db_session, tmp_path, raw_json)

    ocr_run = OcrRun(page_id=page.id, engine="google_vision", raw_json={})
    db_session.add(ocr_run)
    db_session.flush()
    # Line 1 and line 4's real words are far apart (y 10 and y 400), but
    # the handful of OCR words standing in for the garbled middle
    # stretch are deliberately out of y-order with each other.
    words = [
        ("Our", 10), ("large", 10), ("group", 10), ("meeting", 10), ("was", 10),
        ("blah1", 250), ("blah2", 200), ("blah3", 150), ("blah4", 230),
        ("held", 400), ("on", 400), ("Tuesday", 400), ("afternoon", 400), ("here", 400),
    ]
    for i, (text, y) in enumerate(words):
        db_session.add(
            OcrWord(
                ocr_run_id=ocr_run.id,
                line=0,
                text=text,
                bbox={"vertices": [{"x": i * 100, "y": y}, {"x": i * 100 + 90, "y": y}, {"x": i * 100 + 90, "y": y + 20}, {"x": i * 100, "y": y + 20}]},
            )
        )
    db_session.commit()

    detail = build_review_detail(db_session, page)

    ys = [l["y"] for l in detail["lines"]]
    assert all(y is not None for y in ys)
    assert ys == sorted(ys)
    assert len(set(ys)) == len(ys)  # strictly increasing, not just non-decreasing
