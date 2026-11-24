"""Real per-model Claude API pricing, cached 2026-10-06 (checked against
the claude-api skill's pricing table) -- verify before trusting this
for a model not listed here or if it's been a while. The Batch API is
a flat 50% off every standard-pricing tier (base input, output, cache
write, cache read) -- not a separate rate card.

cache_write assumes the default 5-minute ephemeral TTL (the standard
1.25x-of-base-input rate); a 1-hour TTL cache write is priced higher
and isn't covered here since nothing in this app requests one.
"""
from __future__ import annotations

# USD per million tokens, at STANDARD (non-batch) rates.
_PRICING = {
    "claude-sonnet-5-5": {"input": 2.00, "output": 10.00, "cache_write": 2.50, "cache_read": 0.20},
    "claude-sonnet-5": {"input": 2.00, "output": 10.00, "cache_write": 2.50, "cache_read": 0.20},
    "claude-haiku-5-5": {"input": 0.10, "output": 0.50, "cache_write": 0.125, "cache_read": 0.01},
    "claude-opus-5-5": {"input": 4.00, "output": 20.00, "cache_write": 5.00, "cache_read": 0.20},
}

BATCH_DISCOUNT = 0.5


def compute_cost(
    model: str,
    input_tokens: int = 0,
    output_tokens: int = 0,
    cache_write_tokens: int = 0,
    cache_read_tokens: int = 0,
    batch: bool = False,
) -> float | None:
    """Returns None for a model not in _PRICING rather than guessing a
    number -- the caller decides whether an unpriced model is worth
    surfacing as a gap (it shouldn't silently show as $0).
    """
    prices = _PRICING.get(model)
    if prices is None:
        return None
    discount = BATCH_DISCOUNT if batch else 1.0
    cost = (
        input_tokens * prices["input"]
        + output_tokens * prices["output"]
        + cache_write_tokens * prices["cache_write"]
        + cache_read_tokens * prices["cache_read"]
    ) / 1_000_000 * discount
    return round(cost, 6)
