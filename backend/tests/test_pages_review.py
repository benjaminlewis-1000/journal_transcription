from app.models import Notebook, OcrRun, OcrWord, Page, PageText, Project, Run, Scan, Span
from app.services.pages_review import assemble_paragraph_text, build_review_detail, ensure_review_cache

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

    assert detail["lines"] == [{"n": 1, "text": "Hello world", "new_paragraph": True, "y": None}]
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
    assert detail["lines"][0]["y"] == 20  # midpoint of the whole line's merged bbox (y0=10, y1=30)


def test_build_review_detail_falls_back_to_word_count_position_when_text_cant_match(db_session, tmp_path):
    """OCR exists, but reads this line's words so differently from the
    model's transcription that no text match is confident -- the line
    should still get a position (just an approximate one, from how far
    into the page's own word sequence it sits) rather than None.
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
    # Should land in the middle third of the page (where the 2nd of 3
    # equal-sized lines belongs), not None and not pinned to line 1 or 3.
    assert detail["lines"][0]["y"] < line2_y < detail["lines"][2]["y"]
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

    real_locate_line = pr.locate_line
    monkeypatch.setattr(pr, "locate_line", lambda *a, **k: (calls.append(1), real_locate_line(*a, **k))[1])

    ensure_review_cache(db_session, page)
    accepted_run = page.runs[0]
    assert accepted_run.cached_ocr_run_id == ocr_run.id
    assert accepted_run.line_anchors == [20.0]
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

    monkeypatch.setattr(pr, "locate_line", lambda *a, **k: (_ for _ in ()).throw(AssertionError("should not recompute")))
    monkeypatch.setattr(pr, "locate_phrase", lambda *a, **k: (_ for _ in ()).throw(AssertionError("should not recompute")))

    detail = build_review_detail(db_session, page)  # second call must be a pure cache read
    assert detail["flags"][0]["bbox"] == {"x0": 100, "y0": 10, "x1": 190, "y1": 30}
    assert detail["lines"][0]["y"] == 20
