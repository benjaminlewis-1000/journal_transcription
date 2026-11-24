from app.services.pricing import compute_cost


def test_standard_sonnet_pricing():
    cost = compute_cost("claude-sonnet-5-5", input_tokens=1_000_000, output_tokens=1_000_000)
    assert cost == 12.00  # $2 input + $10 output


def test_batch_pricing_is_half_standard():
    standard = compute_cost("claude-sonnet-5-5", input_tokens=1_000_000, output_tokens=1_000_000, batch=False)
    batch = compute_cost("claude-sonnet-5-5", input_tokens=1_000_000, output_tokens=1_000_000, batch=True)
    assert batch == standard / 2


def test_cache_read_and_write_priced_separately_from_input():
    cost = compute_cost(
        "claude-sonnet-5-5",
        input_tokens=0,
        output_tokens=0,
        cache_write_tokens=1_000_000,
        cache_read_tokens=1_000_000,
    )
    assert cost == 2.50 + 0.20


def test_unknown_model_returns_none_rather_than_guessing():
    assert compute_cost("some-future-model", input_tokens=1000, output_tokens=1000) is None
