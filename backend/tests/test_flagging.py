from app.services.flagging import (
    check_weekday,
    collect_flags,
    flags_from_disagreement,
    flags_from_model_output,
    flags_from_vision,
)


def test_check_weekday_matches_real_calendar():
    # 2010-03-25 was actually a Thursday.
    assert check_weekday("2010-03-25", "Thursday") is None


def test_check_weekday_flags_mismatch():
    flag = check_weekday("2010-03-25", "Friday")
    assert flag is not None
    assert "Thursday" in flag.reason


def test_check_weekday_flags_unparseable_date():
    flag = check_weekday("not-a-date", "Thursday")
    assert flag is not None


def test_check_weekday_ignores_missing_fields():
    assert check_weekday(None, "Thursday") is None
    assert check_weekday("2010-03-25", None) is None


def test_flags_from_model_output_reads_uncertain_list():
    page_json = {"uncertain": [{"line": 14, "text": "Danni", "alts": ["Dani"], "reason": "unclear"}]}
    flags = flags_from_model_output(page_json)
    assert len(flags) == 1
    assert flags[0].alts == ["Dani"]


def test_flags_from_model_output_reads_strikethrough_list():
    # TRANSCRIPTION_PROMPT has always asked for this, but it was
    # silently discarded here -- never turned into a span, so a
    # struck-through word never surfaced anywhere in the review UI.
    # No "lines" in page_json here, so there's no inline placeholder to
    # find -- falls back to the description itself, same as before this
    # anchor fix existed.
    page_json = {"strikethrough": [{"line": 7, "text": "went to the store"}]}
    flags = flags_from_model_output(page_json)
    assert len(flags) == 1
    assert flags[0].line == 7
    assert flags[0].text == "went to the store"
    assert flags[0].kind == "struck"
    assert flags[0].alts == []


def test_flags_from_model_output_anchors_struck_flag_to_the_inline_placeholder():
    # Reproduces a real page (7fff4d83): the model writes a literal
    # "[struck]" token inline in the line's own text to mark *where* the
    # strikethrough is, but describes *what it probably said* separately
    # in strikethrough[].text -- these were never meant to be the same
    # string. Using the description as the span's anchor meant it could
    # never be found in the line, so "Remove" was a silent no-op.
    page_json = {
        "lines": [{"n": 14, "text": "and I glory in it. I [struck] do not glory", "new_paragraph": True}],
        "strikethrough": [{"line": 14, "text": '[illegible word, possibly "glory"]'}],
    }
    flags = flags_from_model_output(page_json)
    assert len(flags) == 1
    assert flags[0].text == "[struck]"
    assert "glory" in flags[0].reason


def test_flags_from_model_output_anchors_to_a_scribbled_out_placeholder_too():
    page_json = {
        "lines": [{"n": 5, "text": "it was 2 for [scribbled out]", "new_paragraph": False}],
        "strikethrough": [{"line": 5, "text": "something else entirely"}],
    }
    flags = flags_from_model_output(page_json)
    assert flags[0].text == "[scribbled out]"


def test_flags_from_model_output_matches_multiple_strikethroughs_on_one_line_in_order():
    page_json = {
        "lines": [{"n": 1, "text": "the [struck] fox [struck word] jumped", "new_paragraph": True}],
        "strikethrough": [
            {"line": 1, "text": "[illegible]"},
            {"line": 1, "text": "[short illegible word]"},
        ],
    }
    flags = flags_from_model_output(page_json)
    assert [f.text for f in flags] == ["[struck]", "[struck word]"]


def test_flags_from_model_output_falls_back_to_the_description_when_no_placeholder_is_found():
    page_json = {
        "lines": [{"n": 1, "text": "no bracketed marker here at all", "new_paragraph": True}],
        "strikethrough": [{"line": 1, "text": "some struck phrase"}],
    }
    flags = flags_from_model_output(page_json)
    assert flags[0].text == "some struck phrase"


def test_flags_from_model_output_reads_non_english_list():
    # TRANSCRIPTION_PROMPT has always asked for this and the model
    # populates it, but nothing downstream ever read it -- same
    # previously-discarded-signal pattern as strikethrough was.
    page_json = {"non_english": [{"line": 20, "text": "Paulo César", "lang": "pt"}]}
    flags = flags_from_model_output(page_json)
    assert len(flags) == 1
    assert flags[0].line == 20
    assert flags[0].text == "Paulo César"
    assert flags[0].kind == "non_english"
    assert flags[0].lang == "pt"


def test_flags_from_disagreement_catches_differing_lines():
    lines_a = [{"n": 1, "text": "called Danni"}, {"n": 2, "text": "unchanged line"}]
    lines_b = [{"n": 1, "text": "called Dani"}, {"n": 2, "text": "unchanged line"}]
    flags = flags_from_disagreement(lines_a, lines_b)
    assert [f.line for f in flags] == [1]


def test_flags_from_vision_only_flags_low_confidence():
    words = [{"line": 1, "text": "ok", "confidence": 0.95}, {"line": 2, "text": "bad", "confidence": 0.4}]
    flags = flags_from_vision(words)
    assert len(flags) == 1
    assert flags[0].text == "bad"


def test_flags_from_vision_threshold_is_exclusive():
    # Exactly at the threshold is NOT flagged (`confidence < threshold`);
    # anything even slightly below is.
    from app.services.flagging import VISION_CONFIDENCE_THRESHOLD

    words = [
        {"line": 1, "text": "at_threshold", "confidence": VISION_CONFIDENCE_THRESHOLD},
        {"line": 2, "text": "just_below", "confidence": VISION_CONFIDENCE_THRESHOLD - 0.01},
    ]
    flags = flags_from_vision(words)
    assert [f.text for f in flags] == ["just_below"]


def test_flags_from_vision_defaults_missing_confidence_to_fully_trusted():
    # A word dict with no `confidence` key at all should not be flagged.
    flags = flags_from_vision([{"line": 1, "text": "no_confidence_field"}])
    assert flags == []


def test_collect_flags_combines_all_sources():
    page_json = {
        "uncertain": [{"line": 1, "text": "x", "alts": [], "reason": "unclear"}],
        "date_header": {"iso": "2010-03-25", "weekday": "Monday"},  # wrong on purpose
        "lines": [{"n": 2, "text": "a"}],
    }
    disagreement = {"lines": [{"n": 2, "text": "b"}]}
    flags = collect_flags(page_json, disagreement)
    reasons = [f.reason for f in flags]
    assert any("unclear" in r for r in reasons)
    assert any("disagreement" in r for r in reasons)
    assert any("Thursday" in r for r in reasons)
