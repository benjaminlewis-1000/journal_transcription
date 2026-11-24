from app.services.ocr_align import OcrWordLike, locate_line, locate_phrase


def _words(*texts_with_x):
    """Builds a row of OCR words left-to-right, each 100px wide, so
    their x ranges don't overlap and merging bboxes is easy to reason
    about. texts_with_x is just the texts in order.
    """
    words = []
    for i, text in enumerate(texts_with_x):
        x0 = i * 100
        words.append(OcrWordLike(text=text, bbox={"vertices": [{"x": x0, "y": 10}, {"x": x0 + 90, "y": 10}, {"x": x0 + 90, "y": 30}, {"x": x0, "y": 30}]}))
    return words


def test_locate_phrase_finds_bbox_when_context_matches():
    words = _words("the", "quick", "brown", "fox", "jumps", "over")
    bbox = locate_phrase("the quick", "brown", "fox jumps", words)
    assert bbox is not None
    assert bbox["x0"] == 200  # "brown" is the 3rd word (index 2) -> x0 = 2*100


def test_locate_phrase_returns_none_without_ocr_words():
    assert locate_phrase("the quick", "brown", "fox jumps", []) is None


def test_locate_phrase_returns_none_when_nothing_matches():
    words = _words("completely", "unrelated", "page", "content", "here")
    bbox = locate_phrase("the quick", "brown", "fox jumps", words)
    assert bbox is None


def test_locate_phrase_requires_context_not_just_the_bare_word():
    # "it" appears twice; only the second has the right neighbors.
    words = _words("it", "was", "cold", "and", "it", "rained", "hard")
    bbox = locate_phrase("and", "it", "rained hard", words)
    assert bbox is not None
    assert bbox["x0"] == 400  # the second "it" (index 4)


def test_locate_line_anchors_a_whole_line():
    words = _words("Our", "large", "group", "meeting", "was", "on")
    bbox = locate_line("Our large group meeting was on", words)
    assert bbox is not None
    assert bbox["x0"] == 0
    assert bbox["x1"] == 590  # last word ("on") ends at index 5 -> 5*100+90
