import pytest

from app.services.ocr_align import (
    OcrWordLike,
    Row,
    cluster_rows,
    estimate_bbox_by_word_index,
    estimate_word_index,
    fuse_location_signals,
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


def _densely_written_page_words():
    # 10 rows of 20 words each, with enough within-row vertical jitter
    # (realistic -- individual handwritten words on the same line don't
    # share one exact y-center) that adjacent rows' spreads overlap once
    # everything is flattened into one globally sorted-by-y-center
    # sequence. Reproduces a real page: 29 real lines collapsed into just
    # 2 detected rows this way, since word density alone (here 20
    # words/row) fills in the vertical gaps almost continuously,
    # regardless of which row a word is really on.
    return [_word_at(f"l{i}w{j}", j * 50, i * 50 + (j % 20) * 2, h=40) for i in range(10) for j in range(20)]


def test_cluster_rows_collapses_on_a_densely_written_page_without_expected_rows():
    rows = cluster_rows(_densely_written_page_words())
    assert len(rows) < 10


def test_cluster_rows_recovers_real_rows_when_given_the_expected_count():
    # Same densely-packed page as above -- but now told (from the
    # transcript's own line count, ground truth independent of this
    # function) how many rows to expect. Runs 1-D k-means instead of
    # trusting the word-height-based tolerance at all.
    rows = cluster_rows(_densely_written_page_words(), expected_rows=10)
    assert len(rows) == 10
    assert [w.text for w in rows[0].words][:3] == ["l0w0", "l0w1", "l0w2"]
    assert [w.text for w in rows[-1].words][:3] == ["l9w0", "l9w1", "l9w2"]


def test_cluster_rows_ignores_expected_rows_when_already_met():
    # A normal, not-densely-packed page already yields the right row
    # count without any search -- expected_rows must not change anything
    # in that ordinary case.
    words = [
        _word_at("world", 100, 10),
        _word_at("second", 0, 200),
        _word_at("hello", 0, 10),
        _word_at("line", 100, 200),
    ]
    assert cluster_rows(words, expected_rows=2) == cluster_rows(words)


def test_a_packed_word_unpacks_to_exactly_the_box_vision_gave():
    from app.services.ocr_align import pack_word, unpack_box

    bbox = {"vertices": [{"x": 483, "y": 491}, {"x": 1348, "y": 556}, {"x": 1337, "y": 702}, {"x": 472, "y": 638}]}
    entry = pack_word("Missionary", bbox, 0.9251945614814758, para=3)

    assert entry == {"word": "Missionary", "box": [483, 491, 1348, 556, 1337, 702, 472, 638], "conf": 0.925, "para": 3}
    assert unpack_box(entry["box"]) == bbox
    assert unpack_box(pack_word("x", {})["box"]) == {}


# --- place_lines_by_words: each line where OCR found its own words --------

from app.services.ocr_align import line_words, place_lines_by_words  # noqa: E402


def _row(y, texts, slope=0.0, x0=100, step=200, h=40):
    """One handwritten row of OCR words at height y (their top), left to
    right; with `slope`, each word lower by slope * its x."""
    words = []
    for i, text in enumerate(texts.split()):
        x = x0 + i * step
        top = y + slope * x
        words.append(OcrWordLike(text=text, bbox={"vertices": [{"x": x, "y": top}, {"x": x + 150, "y": top}, {"x": x + 150, "y": top + h}, {"x": x, "y": top + h}]}))
    return words


def test_place_lines_puts_each_line_at_its_own_words_row():
    lines = ["Once again a full day", "liking the feeling of learning", "our room woke up with a bang"]
    words = _row(300, "Once again full day") + _row(400, "liking the feeling learning") + _row(500, "our room woke with bang")
    centers, spacing = place_lines_by_words(lines, words)
    assert centers == [320, 420, 520]  # the middle of each row's words (top + 20)
    assert spacing == 100


def test_place_lines_ignores_rows_nothing_in_the_transcript_matches():
    # Writing showing through from the back fills the empty lower half;
    # counting rows stretched every line down the page (626fcd61).
    lines = ["Anyway a great satisfying day", "going to keep working hard"]
    words = (
        _row(300, "Anyway great satisfying day")
        + _row(400, "going keep working hard")
        + _row(500, "qwxz plmb rtvz")
        + _row(600, "zzkq bnmw xxtr")
        + _row(700, "93")
    )
    centers, _ = place_lines_by_words(lines, words)
    assert centers == [320, 420]


def test_place_lines_skips_a_blank_row_without_shifting_the_lines_after_it():
    # 204c2521: a blank row before a new day's date moved every later line.
    lines = ["of the English bubble satisfied", "Marco 2011 Wednesday", "Well the day was good"]
    words = _row(300, "the English bubble satisfied") + _row(500, "Marco 2011 Wednesday") + _row(600, "Well day was good")
    centers, _ = place_lines_by_words(lines, words)
    assert centers == [320, 520, 620]


def test_place_lines_reads_through_accents_capitals_and_a_misread_letter():
    lines = ["2 Março 2011 Quarta", "INVESTIGATORS came today"]
    words = _row(300, "Marco 2011 quarta") + _row(400, "investigafors came today")
    centers, _ = place_lines_by_words(lines, words)
    assert centers == [320, 420]


def test_place_lines_keeps_lines_in_order_when_a_word_turns_up_on_another_row():
    # "class" is also on the row two below; line 1 must not jump there.
    lines = ["during Ramon class today", "sister instructor came watched", "another class was there"]
    words = (
        _row(300, "during Ramon class today")
        + _row(400, "sister instructor came watched")
        + _row(500, "another class was there")
    )
    centers, _ = place_lines_by_words(lines, words)
    assert centers == [320, 420, 520]


def test_place_lines_leaves_a_line_of_only_common_words_to_be_filled_in():
    # "the" and "and" are in every line: on their own they can't say where.
    lines = ["the river ran and the", "the and the and", "and the mountain rose"]
    words = _row(300, "the river ran and the") + _row(400, "the and the and") + _row(500, "and the mountain rose")
    centers, _ = place_lines_by_words(lines, words)
    assert centers[0] == 320 and centers[2] == 520
    assert centers[1] is None


def test_place_lines_leaves_a_line_ocr_could_not_read():
    lines = ["First line here today", "xyjklmq qzvwxpt", "Last line there tomorrow"]
    words = _row(300, "First line here today") + _row(400, "garbled nonsense") + _row(500, "Last line there tomorrow")
    centers, _ = place_lines_by_words(lines, words)
    assert centers == [320, None, 520]


def test_place_lines_reads_a_sloping_row_at_the_middle_of_the_page():
    # The writing climbs: one line found only by its left-hand words and
    # the next only by its right-hand words must still be a row apart.
    slope = -0.1  # 80 px higher at the right end of an 800 px row
    lines = ["alpha bravo charlie delta", "echo foxtrot golf hotel"]
    words = _row(400, "alpha bravo xxxx yyyy", slope=slope) + _row(500, "zzzz wwww golf hotel", slope=slope)
    centers, spacing = place_lines_by_words(lines, words)
    assert centers[1] - centers[0] == pytest.approx(100, abs=1)


def test_place_lines_gives_two_lines_with_the_same_words_a_row_each():
    lines = ["We went home tired", "We went home tired"]
    words = _row(300, "We went home tired") + _row(400, "We went home tired")
    centers, _ = place_lines_by_words(lines, words)
    assert centers == [320, 420]


def test_place_lines_needs_some_ocr_words():
    assert place_lines_by_words(["Hello there friend"], []) == ([None], None)
    assert place_lines_by_words(["", ""], _row(300, "Hello there")) == ([None, None], None)


def test_line_words_are_what_a_line_can_be_recognized_by():
    assert line_words("2 Março, 2011 -- I'm TIRED!") == ["marco", "2011", "tired"]


def test_place_lines_finds_a_line_by_a_word_ocr_misread_by_a_letter():
    lines = ["Investigators", "came home today", "and went out again"]
    words = _row(300, "investigafors") + _row(400, "came home today") + _row(500, "and went out again")
    centers, _ = place_lines_by_words(lines, words)
    assert centers[0] == 320


def test_place_lines_allows_no_misread_letter_in_a_short_word_and_one_in_a_middling_one():
    # "cat" read as "cot", and "garden" (6 letters) read with two letters
    # wrong, are other words, not misreadings.
    lines = ["cat", "garden", "came home today", "and went out again"]
    words = _row(300, "cot") + _row(400, "gxrdxn") + _row(500, "came home today") + _row(600, "and went out again")
    centers, _ = place_lines_by_words(lines, words)
    assert centers[:2] == [None, None]
    assert centers[2:] == [520, 620]
