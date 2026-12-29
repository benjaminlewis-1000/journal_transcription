from PIL import Image

from app.config import Settings
from app.models import Notebook, OcrRun, Page, Project, Scan
from app.services.ocr_align import unpack_box
from app.services import vision_ocr
from tests.conftest import TEST_CROP


def _make_page(db, tmp_path):
    project = Project(name="p", source_type="local", source_path_or_folder_id="/x")
    db.add(project)
    db.flush()
    notebook = Notebook(project_id=project.id, label="nb", sort_key="nb")
    db.add(notebook)
    db.flush()
    original = tmp_path / "s1.jpg"
    Image.new("RGB", (40, 60), "white").save(original, "JPEG")
    scan = Scan(notebook_id=notebook.id, filename="s1.jpg", source_ref=str(original), file_hash="h1")
    db.add(scan)
    db.flush()
    page = Page(scan_id=scan.id, notebook_id=notebook.id, seq=0, crop=TEST_CROP, status="transcribed")
    db.add(page)
    db.flush()
    return page


def test_disabled_returns_none_without_calling_the_api(db_session, tmp_path, monkeypatch):
    monkeypatch.setattr(vision_ocr, "get_settings", lambda user_id=None: Settings(google_vision_enabled=False))

    def _boom(user_id=None):
        raise AssertionError("should not build a Vision client when the feature is disabled")

    monkeypatch.setattr(vision_ocr, "_vision_client", _boom)

    page = _make_page(db_session, tmp_path)
    assert vision_ocr.run_vision_ocr(db_session, page, "admin-1") is None


class _FakeSymbol:
    def __init__(self, text):
        self.text = text


class _FakeVertex:
    def __init__(self, x, y):
        self.x = x
        self.y = y


class _FakeBoundingBox:
    def __init__(self, vertices):
        self.vertices = vertices


class _FakeWord:
    def __init__(self, text, confidence):
        self.symbols = [_FakeSymbol(c) for c in text]
        self.confidence = confidence
        self.bounding_box = _FakeBoundingBox([_FakeVertex(0, 0), _FakeVertex(10, 10)])


class _FakeParagraph:
    def __init__(self, words):
        self.words = words


class _FakeBlock:
    def __init__(self, paragraphs):
        self.paragraphs = paragraphs


class _FakeDocPage:
    def __init__(self, blocks):
        self.blocks = blocks


class _FakeFullTextAnnotation:
    def __init__(self, pages):
        self.pages = pages


class _FakeError:
    message = ""


class _FakeResponse:
    def __init__(self, full_text_annotation):
        self.full_text_annotation = full_text_annotation
        self.error = _FakeError()


class _FakeClient:
    def __init__(self, response):
        self._response = response

    def document_text_detection(self, image, retry=None, timeout=None):
        return self._response


def test_parses_words_into_ocr_run_and_words(db_session, tmp_path, monkeypatch):
    response = _FakeResponse(
        _FakeFullTextAnnotation(
            pages=[
                _FakeDocPage(
                    blocks=[
                        _FakeBlock(
                            paragraphs=[
                                _FakeParagraph(words=[_FakeWord("Dear", 0.9), _FakeWord("Diary", 0.8)]),
                                _FakeParagraph(words=[_FakeWord("Today", 0.95)]),
                            ]
                        )
                    ]
                )
            ]
        )
    )

    monkeypatch.setattr(vision_ocr, "get_settings", lambda user_id=None: Settings(google_vision_enabled=True))
    monkeypatch.setattr(vision_ocr, "_vision_client", lambda user_id=None: _FakeClient(response))

    page = _make_page(db_session, tmp_path)
    run = vision_ocr.run_vision_ocr(db_session, page, "admin-1")

    assert run is not None
    stored_run = db_session.get(OcrRun, run.id)
    assert stored_run.engine == "google_vision"

    # One list on the run, in Vision's order, boxes flattened (see pack_word).
    words = stored_run.words
    assert [(w["para"], w["word"], w["conf"]) for w in words] == [
        (0, "Dear", 0.9),
        (0, "Diary", 0.8),
        (1, "Today", 0.95),
    ]
    assert words[0]["box"] == [0, 0, 10, 10]
    assert unpack_box(words[0]["box"]) == {"vertices": [{"x": 0, "y": 0}, {"x": 10, "y": 10}]}


def test_raises_on_a_vision_api_error_instead_of_silently_storing_nothing(db_session, tmp_path, monkeypatch):
    response = _FakeResponse(_FakeFullTextAnnotation(pages=[]))
    response.error.message = "permission denied"

    monkeypatch.setattr(vision_ocr, "get_settings", lambda user_id=None: Settings(google_vision_enabled=True))
    monkeypatch.setattr(vision_ocr, "_vision_client", lambda user_id=None: _FakeClient(response))

    page = _make_page(db_session, tmp_path)
    try:
        vision_ocr.run_vision_ocr(db_session, page, "admin-1")
        assert False, "expected RuntimeError"
    except RuntimeError as exc:
        assert "permission denied" in str(exc)
