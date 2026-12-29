"""The one way to say "now" in this app: naive UTC, as every datetime
column stores it. `datetime.utcnow()` gives the same value but is
deprecated on Python 3.12 (audit #51), and an aware datetime would break
every comparison with a value read from the database."""
from datetime import datetime, timezone


def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)
