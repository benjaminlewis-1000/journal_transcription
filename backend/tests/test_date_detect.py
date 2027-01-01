from app.services.date_detect import detect_date_candidates


def test_detects_iso_style_date_mid_line():
    lines = [{"n": 1, "text": "entry starts 2008-10-27 and continues"}]
    candidates = detect_date_candidates(lines, ["en"])
    assert any(c.iso == "2008-10-27" and c.confidence == "high" for c in candidates)


def test_detects_us_style_numeric_date_unambiguous():
    lines = [{"n": 1, "text": "10/27/2008"}]
    candidates = detect_date_candidates(lines, ["en"])
    assert any(c.iso == "2008-10-27" for c in candidates)


def test_flags_ambiguous_numeric_date_when_both_readings_are_valid():
    lines = [{"n": 1, "text": "03/04/2010"}]
    candidates = detect_date_candidates(lines, ["en"])
    assert len(candidates) == 1
    c = candidates[0]
    assert c.confidence == "ambiguous"
    assert c.iso is None
    assert set(c.ambiguous_isos) == {"2010-03-04", "2010-04-03"}


def test_detects_english_month_name_day_year():
    lines = [{"n": 1, "text": "October 27, 2008 -- started the trip today"}]
    candidates = detect_date_candidates(lines, ["en"])
    assert any(c.iso == "2008-10-27" and c.confidence == "high" for c in candidates)


def test_detects_portuguese_month_name_with_accents_and_de_markers():
    lines = [{"n": 1, "text": "25 de Marco de 2010"}]
    candidates = detect_date_candidates(lines, ["pt"])
    assert any(c.iso == "2010-03-25" for c in candidates)

    # Real scans often have the accented form too.
    lines_accented = [{"n": 1, "text": "25 de Março de 2010"}]
    candidates_accented = detect_date_candidates(lines_accented, ["pt"])
    assert any(c.iso == "2010-03-25" for c in candidates_accented)


def test_scans_every_line_not_just_the_first(db_session=None):
    lines = [
        {"n": 1, "text": "Dear diary,"},
        {"n": 2, "text": "Today, March 26 2010, was eventful."},
        {"n": 3, "text": "We also later got news of April 1 2010."},
    ]
    candidates = detect_date_candidates(lines, ["en"])
    isos = {c.iso for c in candidates}
    assert "2010-03-26" in isos
    assert "2010-04-01" in isos
    line_ns = {c.line_n for c in candidates}
    assert line_ns == {2, 3}


def test_skips_a_language_with_no_month_table_falling_back_to_english():
    lines = [{"n": 1, "text": "October 27, 2008"}]
    candidates = detect_date_candidates(lines, ["xx"])  # unknown/unsupported code
    assert any(c.iso == "2008-10-27" for c in candidates)


def test_flags_a_weekday_that_does_not_match_the_calendar():
    # 2010-03-25 was actually a Thursday, not a Friday.
    lines = [{"n": 1, "text": "25 March 2010 Friday"}]
    candidates = detect_date_candidates(lines, ["en"])
    c = next(c for c in candidates if c.iso == "2010-03-25")
    assert c.confidence == "high"  # the date reading itself isn't in doubt
    assert c.weekday_note is not None
    assert "Thursday" in c.weekday_note
    assert "Friday" in c.weekday_note


def test_does_not_flag_a_weekday_that_matches_the_calendar():
    lines = [{"n": 1, "text": "25 March 2010 Thursday"}]
    candidates = detect_date_candidates(lines, ["en"])
    c = next(c for c in candidates if c.iso == "2010-03-25")
    assert c.weekday_note is None


def test_weekday_resolves_an_ambiguous_numeric_date():
    # 03/04/2010 is ambiguous (March 4 or April 3) -- 2010-03-04 was a
    # Thursday and 2010-04-03 was a Saturday, so "Thursday" on the same
    # line should resolve it to the March 4 reading.
    lines = [{"n": 1, "text": "03/04/2010, Thursday"}]
    candidates = detect_date_candidates(lines, ["en"])
    assert len(candidates) == 1
    c = candidates[0]
    assert c.confidence == "high"
    assert c.iso == "2010-03-04"
    assert c.ambiguous_isos is None


def test_reads_a_full_stop_after_the_day():
    # As a transcription can write it: "14." for the 14th, dots before
    # the weekday. 2010-09-14 was a Tuesday.
    for text in ("14. Setembro 2010 .. Tuesday", "14.Setembro 2010", "14. de Setembro de 2010"):
        candidates = detect_date_candidates([{"n": 5, "text": text}], ["en", "pt"])
        assert [(c.line_n, c.iso, c.confidence) for c in candidates] == [(5, "2010-09-14", "high")], text
    c = detect_date_candidates([{"n": 5, "text": "14. Setembro 2010 .. Tuesday"}], ["en", "pt"])[0]
    assert c.raw == "14. Setembro"
    assert c.weekday_note is None


def test_reads_a_full_stop_after_a_short_month_name():
    for text, iso, raw in (
        ("Tuesday, Sept. 14, 2010", "2010-09-14", "Sept. 14"),
        ("Sept. 14 2010", "2010-09-14", "Sept. 14"),
        ("14 Sept. 2010", "2010-09-14", "14 Sept"),
        ("Sat. 2 Out. 2010", "2010-10-02", "2 Out"),
    ):
        candidates = detect_date_candidates([{"n": 1, "text": text}], ["en", "pt"])
        assert [(c.iso, c.raw) for c in candidates] == [(iso, raw)], text
    c = detect_date_candidates([{"n": 1, "text": "Tuesday, Sept. 14, 2010"}], ["en"])[0]
    assert c.weekday_note is None


def test_the_matched_text_takes_in_a_day_after_the_month():
    # Shown as 'Detected from "..."' and kept as the date's raw_text.
    c = detect_date_candidates([{"n": 1, "text": "October 27, 2008 -- started the trip today"}], ["en"])[0]
    assert c.raw == "October 27"
    c = detect_date_candidates([{"n": 1, "text": "Dia 25 de Marco de 2010"}], ["pt"])[0]
    assert c.raw == "25 de Marco"


def test_a_full_stop_is_not_a_day_by_itself():
    # Still needs a day number: a month and a year alone aren't a date.
    for text in ("Sept. 2010", "in Sept. of 2010", "The 2010. Setembro"):
        assert detect_date_candidates([{"n": 1, "text": text}], ["en", "pt"]) == [], text


def test_portuguese_weekday_name_is_recognized():
    lines = [{"n": 1, "text": "25 de Marco de 2010, quinta-feira"}]
    candidates = detect_date_candidates(lines, ["pt"])
    c = next(c for c in candidates if c.iso == "2010-03-25")
    assert c.weekday_note is None  # 2010-03-25 really was a Thursday (quinta-feira)
