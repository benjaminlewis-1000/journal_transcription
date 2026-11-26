from app.services.ocr_align import (
    OcrWordLike,
    Row,
    cluster_rows,
    estimate_bbox_by_word_index,
    estimate_word_index,
    fuse_location_signals,
    locate_phrase,
    map_line_to_row,
    measure_row_pitch,
    row_bbox,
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
    candidates = locate_phrase("the quick", "brown", "fox jumps", words)
    assert len(candidates) == 1
    assert candidates[0].bbox["x0"] == 200  # "brown" is the 3rd word (index 2) -> x0 = 2*100


def test_locate_phrase_returns_no_candidates_without_ocr_words():
    assert locate_phrase("the quick", "brown", "fox jumps", []) == []


def test_locate_phrase_returns_no_candidates_when_nothing_matches():
    words = _words("completely", "unrelated", "page", "content", "here")
    candidates = locate_phrase("the quick", "brown", "fox jumps", words)
    assert candidates == []


def test_locate_phrase_surfaces_every_plausible_occurrence_not_just_one():
    # "it" appears twice; only the second has the right neighbors, but
    # with no neighbors asked for here both are textually plausible --
    # both should come back rather than one being silently chosen or
    # discarded for ambiguity.
    words = _words("it", "was", "cold", "and", "it", "rained", "hard")
    candidates = locate_phrase("", "it", "", words)
    assert len(candidates) == 2
    assert {round(c.word_index) for c in candidates} == {0, 4}


def test_locate_phrase_tolerates_a_garbled_neighboring_word():
    """Confirmed against a real page: Vision's own reading order
    sometimes drops a stray misread word right next to a flagged
    phrase (its paragraph/line grouping disagreeing with the model's).
    Edit-distance matching absorbs that as a cheap, localized cost
    instead of the strict contiguous-run check breaking entirely.
    """
    words = _words("We", "went", "to", "the", "Estrela", "glarble", "Syphus", "and", "I")
    candidates = locate_phrase("We went to", "the Estrela", ". Syphus and", words)
    assert len(candidates) == 1
    assert candidates[0].bbox["x0"] == 300  # "the" is the 4th word (index 3) -> x0 = 3*100


def test_locate_phrase_tolerates_a_misspelled_ocr_word():
    # Two scattered single-character substitutions fragment a literal
    # contiguous match badly, but barely register as an edit-distance
    # cost -- confirmed against a real page's "Elizabete"/"Elizabere"
    # mismatch between the model's transcription and Vision's own read.
    words = _words("we", "saw", "Elizabere", "again", "today")
    candidates = locate_phrase("we saw", "Elizabete", "again today", words)
    assert len(candidates) == 1
    assert candidates[0].bbox["x0"] == 200  # "Elizabere" is the 3rd word (index 2)




def test_estimate_word_index_maps_proportionally():
    # Transcript word 4 (0-indexed) of 8 total words, mapped onto 10 OCR
    # words -> (4 + 0.5)/8 * 10 = 5.625.
    assert estimate_word_index(start_word_index=4, word_count=1, total_words=8, n_ocr_words=10) == 5.625


def test_estimate_word_index_returns_none_without_ocr_words():
    assert estimate_word_index(start_word_index=0, word_count=1, total_words=5, n_ocr_words=0) is None


def test_estimate_bbox_by_word_index_maps_proportionally():
    words = _words(*"a b c d e f g h i j".split())
    bbox = estimate_bbox_by_word_index(start_word_index=4, word_count=1, total_words=8, ocr_words=words)
    assert bbox is not None
    assert bbox["x0"] == 500


def test_estimate_bbox_by_word_index_returns_none_without_ocr_words():
    assert estimate_bbox_by_word_index(start_word_index=0, word_count=1, total_words=5, ocr_words=[]) is None


def test_fuse_location_signals_resolves_a_genuine_tie_by_position():
    # Both occurrences of "it" are equally good text matches (bare word,
    # no context, both exact) -- the position estimate pointing at the
    # second occurrence should win the tie, not get refused.
    words = _words("it", "was", "cold", "and", "it", "rained", "hard")
    candidates = locate_phrase("", "it", "", words)
    assert len(candidates) == 2

    bbox, is_approx = fuse_location_signals(candidates, expected_word_index=4.0, approx_bbox=None, n_ocr_words=7)
    assert is_approx is False
    assert bbox["x0"] == 400  # the second "it" (OCR word index 4)


def test_fuse_location_signals_prefers_the_estimate_when_the_only_candidate_disagrees_sharply():
    words = _words(*[f"w{i}" for i in range(20)])
    # A single plausible text candidate sitting at word index ~0, but the
    # position estimate expects it near word index 19 -- too far apart to
    # trust the text match.
    from app.services.ocr_align import Candidate

    candidates = [Candidate(bbox={"x0": 0, "y0": 10, "x1": 90, "y1": 30}, cost=0, normalized_cost=0.0, word_index=0.0)]
    approx_bbox = {"x0": 1800, "y0": 10, "x1": 1890, "y1": 30}

    bbox, is_approx = fuse_location_signals(candidates, expected_word_index=19.0, approx_bbox=approx_bbox, n_ocr_words=20)
    assert is_approx is True
    assert bbox == approx_bbox


def test_fuse_location_signals_refuses_an_ambiguous_tie_with_no_position_signal():
    words = _words("it", "was", "cold", "and", "it", "rained", "hard")
    candidates = locate_phrase("", "it", "", words)
    bbox, is_approx = fuse_location_signals(candidates, expected_word_index=None, approx_bbox=None, n_ocr_words=7)
    assert bbox is None
    assert is_approx is False


def test_fuse_location_signals_falls_back_to_estimate_without_any_candidates():
    approx_bbox = {"x0": 0, "y0": 0, "x1": 10, "y1": 10}
    bbox, is_approx = fuse_location_signals([], expected_word_index=2.0, approx_bbox=approx_bbox, n_ocr_words=5)
    assert bbox == approx_bbox
    assert is_approx is True


def _word_at(text, x, y, h=80):
    return OcrWordLike(text=text, bbox={"vertices": [{"x": x, "y": y}, {"x": x + 90, "y": y}, {"x": x + 90, "y": y + h}, {"x": x, "y": y + h}]})


def test_cluster_rows_groups_by_vertical_proximity_not_reading_order():
    # Two rows of words, interleaved out of row order in the input list
    # (as Vision's own unreliable grouping might hand them to us) --
    # clustering must still recover two clean rows, sorted top-to-bottom
    # and left-to-right within each.
    words = [
        _word_at("world", 100, 10),
        _word_at("second", 0, 200),
        _word_at("hello", 0, 10),
        _word_at("line", 100, 200),
    ]
    rows = cluster_rows(words)
    assert len(rows) == 2
    assert [w.text for w in rows[0].words] == ["hello", "world"]
    assert [w.text for w in rows[1].words] == ["second", "line"]


def test_cluster_rows_keeps_words_on_the_same_row_together():
    words = [_word_at(f"w{i}", i * 100, 10 + (i % 2) * 5) for i in range(5)]  # tiny jitter, same row
    rows = cluster_rows(words)
    assert len(rows) == 1
    assert len(rows[0].words) == 5


def test_cluster_rows_returns_empty_without_words():
    assert cluster_rows([]) == []


def test_row_bbox_merges_a_rows_words():
    row = cluster_rows([_word_at("a", 0, 10), _word_at("b", 100, 10)])[0]
    assert row_bbox(row) == {"x0": 0, "y0": 10, "x1": 190, "y1": 90}


def test_row_bbox_none_for_an_empty_row():
    assert row_bbox(Row(words=[])) is None


def test_map_line_to_row_anchors_both_ends_and_spreads_evenly_between():
    # 10 transcript lines, 5 detected rows (some merged) -- first and
    # last line/row pair up exactly; the rest spread proportionally.
    assert map_line_to_row(0, num_lines=10, num_rows=5) == 0
    assert map_line_to_row(9, num_lines=10, num_rows=5) == 4
    assert map_line_to_row(4, num_lines=10, num_rows=5) == 2


def test_map_line_to_row_handles_a_single_line_or_row():
    assert map_line_to_row(0, num_lines=1, num_rows=5) == 0
    assert map_line_to_row(0, num_lines=5, num_rows=1) == 0


def test_map_line_to_row_none_without_any_rows():
    assert map_line_to_row(0, num_lines=5, num_rows=0) is None


def test_measure_row_pitch_is_the_median_gap_robust_to_one_outlier():
    # Four evenly-spaced rows (gap 100) plus one pair sitting at gap 10
    # apart (e.g. a row cluster_rows accidentally split in two) -- the
    # median should report the real 100px pitch, not be dragged toward
    # the one bad gap the way a mean would be.
    rows = [Row(words=[_word_at("w", 0, y)]) for y in (0, 100, 200, 210, 310)]
    assert measure_row_pitch(rows) == 100


def test_measure_row_pitch_none_with_fewer_than_two_rows():
    assert measure_row_pitch([]) is None
    assert measure_row_pitch([Row(words=[_word_at("w", 0, 0)])]) is None
