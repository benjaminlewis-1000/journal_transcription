from app.services.flagging import (
    collect_flags,
    flags_from_disagreement,
    flags_from_model_output,
    flags_from_vision,
)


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
        "lines": [{"n": 1, "text": "x"}, {"n": 2, "text": "a"}],
    }
    disagreement = {"lines": [{"n": 2, "text": "b"}]}
    flags = collect_flags(page_json, disagreement)
    reasons = [f.reason for f in flags]
    assert any("unclear" in r for r in reasons)
    assert any("disagreement" in r for r in reasons)


def test_collect_flags_splits_a_phrase_that_straddles_a_line_break():
    # Reproduces the real page's exact failure: the model flagged "he
    # was cutting much" as one span anchored to line 5, but "much" is
    # actually the first word of line 6 -- "he was cutting much" is
    # never a substring of either line alone, so it couldn't be located
    # at all. Splitting it in two ("he was cutting" on line 5, "much" on
    # line 6) gives each half real, line-local, verbatim text.
    page_json = {
        "uncertain": [{"line": 5, "text": "he was cutting much", "alts": ["he was cutting mulch"], "reason": "unclear"}],
        "lines": [
            {"n": 5, "text": "Grandpa said he was cutting"},
            {"n": 6, "text": "much of the lawn that day"},
        ],
    }
    flags = collect_flags(page_json)
    assert len(flags) == 2
    by_line = {f.line: f.text for f in flags}
    assert by_line[5] == "he was cutting"
    assert by_line[6] == "much"
    # Both halves keep the original reason/alts -- the human still sees
    # why this was flagged and what the model's alternative reading was.
    assert all(f.alts == ["he was cutting mulch"] for f in flags)


def test_collect_flags_splits_a_phrase_anchored_to_the_later_of_its_two_lines():
    # Reproduces the real page's second failure mode (95ed77af): the
    # model anchored "the field is white there" to line 6, but "the" is
    # actually the last word of line 5 -- the opposite direction from
    # the "he was cutting much" case (anchored to the *earlier* line).
    page_json = {
        "uncertain": [{"line": 6, "text": "the field is white there", "alts": [], "reason": "unclear"}],
        "lines": [
            {"n": 5, "text": "~6 months ago. He says the"},
            {"n": 6, "text": "field is white there, by the way."},
        ],
    }
    flags = collect_flags(page_json)
    assert len(flags) == 2
    by_line = {f.line: f.text for f in flags}
    assert by_line[5] == "the"
    assert by_line[6] == "field is white there"


def test_collect_flags_leaves_a_normal_single_line_flag_alone():
    page_json = {
        "uncertain": [{"line": 1, "text": "Danni", "alts": ["Dani"], "reason": "unclear"}],
        "lines": [{"n": 1, "text": "My cousin Danni came over"}, {"n": 2, "text": "and we played cards"}],
    }
    flags = collect_flags(page_json)
    assert len(flags) == 1
    assert flags[0].line == 1
    assert flags[0].text == "Danni"


def test_collect_flags_does_not_split_a_struck_through_flag():
    # A struck-through flag's text is already an inline placeholder
    # token guaranteed to be found within its own line -- never a
    # cross-line phrase, so it's left alone even if it can't be found
    # on the (nonexistent, in this fixture) next line either.
    page_json = {
        "strikethrough": [{"line": 3, "text": "went to the store"}],
        "lines": [{"n": 3, "text": "I [struck] went home instead"}],
    }
    flags = collect_flags(page_json)
    assert len(flags) == 1
    assert flags[0].kind == "struck"
