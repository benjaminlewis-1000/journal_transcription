from app.services.benchmark import flagged_recall, word_error_rate


def test_word_error_rate_zero_for_exact_match():
    assert word_error_rate("called Danni home", "called Danni home") == 0.0


def test_word_error_rate_counts_substitutions():
    # one word differs out of three reference words
    wer = word_error_rate("called Dani home", "called Danni home")
    assert wer == round(1 / 3, 4)


def test_word_error_rate_handles_empty_reference():
    assert word_error_rate("anything", "") == 0.0


def test_flagged_recall_full_when_no_errors():
    assert flagged_recall("same text here", "same text here", []) == 1.0


def test_flagged_recall_credits_only_words_that_were_flagged():
    # "Dani" is wrong (reference says "Danni") and was flagged; nothing else is wrong.
    recall = flagged_recall("called Dani home", "called Danni home", ["Dani"])
    assert recall == 1.0


def test_flagged_recall_zero_when_wrong_word_was_not_flagged():
    recall = flagged_recall("called Dani home", "called Danni home", [])
    assert recall == 0.0
