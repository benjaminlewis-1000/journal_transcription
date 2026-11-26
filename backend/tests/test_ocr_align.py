from app.services.ocr_align import (
    OcrWordLike,
    consistent_with_estimate,
    estimate_bbox_by_word_index,
    locate_line,
    locate_phrase,
)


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


def test_locate_phrase_tolerates_a_garbled_neighboring_word():
    """Confirmed against a real page: Vision's own reading order
    sometimes drops a stray misread word right next to a flagged
    phrase (its paragraph/line grouping disagreeing with the model's).
    Edit-distance matching absorbs that as a cheap, localized cost
    instead of the strict contiguous-run check breaking entirely.
    """
    words = _words("We", "went", "to", "the", "Estrela", "glarble", "Syphus", "and", "I")
    bbox = locate_phrase("We went to", "the Estrela", ". Syphus and", words)
    assert bbox is not None
    assert bbox["x0"] == 300  # "the" is the 4th word (index 3) -> x0 = 3*100


def test_locate_phrase_tolerates_a_misspelled_ocr_word():
    # Two scattered single-character substitutions fragment a literal
    # contiguous match badly, but barely register as an edit-distance
    # cost -- confirmed against a real page's "Elizabete"/"Elizabere"
    # mismatch between the model's transcription and Vision's own read.
    words = _words("we", "saw", "Elizabere", "again", "today")
    bbox = locate_phrase("we saw", "Elizabete", "again today", words)
    assert bbox is not None
    assert bbox["x0"] == 200  # "Elizabere" is the 3rd word (index 2)


def test_locate_phrase_refuses_an_ambiguous_bare_word():
    # No real context on either side, and "it" appears twice with
    # identical (zero) cost -- must not guess between them.
    words = _words("it", "was", "cold", "and", "it", "rained", "hard")
    bbox = locate_phrase("", "it", "", words)
    assert bbox is None


def test_locate_line_anchors_a_whole_line():
    words = _words("Our", "large", "group", "meeting", "was", "on")
    bbox = locate_line("Our large group meeting was on", words)
    assert bbox is not None
    assert bbox["x0"] == 0
    assert bbox["x1"] == 590  # last word ("on") ends at index 5 -> 5*100+90


def test_estimate_bbox_by_word_index_maps_proportionally():
    # 10 OCR words; a target starting at transcript word 4 of 8 total
    # should land around OCR word index 4*10/8 = 5.
    words = _words(*"a b c d e f g h i j".split())
    bbox = estimate_bbox_by_word_index(start_word_index=4, word_count=1, total_words=8, ocr_words=words)
    assert bbox is not None
    assert bbox["x0"] == 500


def test_estimate_bbox_by_word_index_returns_none_without_ocr_words():
    assert estimate_bbox_by_word_index(start_word_index=0, word_count=1, total_words=5, ocr_words=[]) is None


def test_consistent_with_estimate_true_when_close():
    words = _words(*"a b c d e f g h i j".split())
    exact = {"x0": 0, "y0": 8, "x1": 50, "y1": 12}
    approx = {"x0": 0, "y0": 9, "x1": 50, "y1": 11}
    assert consistent_with_estimate(exact, approx, words) is True


def test_consistent_with_estimate_false_when_far_apart():
    # Word bboxes in this fixture all share the same y-range (10..30),
    # so build an estimate far outside the page's own vertical span to
    # represent a text match that landed somewhere implausible.
    words = _words("a", "b", "c")
    exact = {"x0": 0, "y0": 10, "x1": 50, "y1": 30}
    approx = {"x0": 0, "y0": 500, "x1": 50, "y1": 520}
    assert consistent_with_estimate(exact, approx, words) is False
