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


def test_locate_phrase_shrinks_context_past_a_garbled_neighboring_word():
    """Confirmed against a real page: Vision's own reading order
    sometimes drops a stray misread word right next to a flagged
    phrase (its paragraph/line grouping disagreeing with the model's),
    which breaks a full-context contiguous match even though the
    phrase plus one real neighbor is right there.
    """
    words = _words("We", "went", "to", "the", "Estrela", "glarble", "Syphus", "and", "I")
    bbox = locate_phrase("We went to", "the Estrela", ". Syphus and", words)
    assert bbox is not None
    assert bbox["x0"] == 300  # "the" is the 4th word (index 3) -> x0 = 3*100


def test_locate_phrase_still_requires_at_least_one_word_of_context():
    # Even with shrinking, a bare phrase match alone is never attempted --
    # "it" appears twice and neither context word matches here, so this
    # must stay None rather than guess one of the two occurrences.
    words = _words("it", "was", "cold", "and", "it", "rained", "hard")
    bbox = locate_phrase("unrelated", "it", "unrelated", words)
    assert bbox is None


def test_locate_line_anchors_a_whole_line():
    words = _words("Our", "large", "group", "meeting", "was", "on")
    bbox = locate_line("Our large group meeting was on", words)
    assert bbox is not None
    assert bbox["x0"] == 0
    assert bbox["x1"] == 590  # last word ("on") ends at index 5 -> 5*100+90
