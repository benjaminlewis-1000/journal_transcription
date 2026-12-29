"""Tracks and enforces real, hard ceilings on claude -p calls -- not an
estimate of Anthropic's own Pro/Max usage limits (this app has no API
visibility into those), but this app's own separately configured caps,
counted from CliCallLog (see app/models.py), one row per actual call
attempt. Three independent windows -- 5-hour, daily, weekly -- each with
its own optional max (None = uncapped) in app/config.py's Settings.

Used by submit_ready_pages_via_cli (app/services/batch_submit.py): check
before every call, record right after every call attempt (success,
skip, or failure alike -- a failed call still used a real turn).
"""
from __future__ import annotations

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import func
from sqlalchemy.orm import Session

from app.timeutil import utcnow
from app.models import CliCallLog

_WEEKDAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]


def record_cli_call(db: Session, owner_id: str) -> None:
    db.add(CliCallLog(owner_id=owner_id, called_at=utcnow()))
    db.commit()


def _count_since(db: Session, owner_id: str, since_utc: datetime) -> int:
    return (
        db.query(func.count(CliCallLog.id))
        .filter(CliCallLog.owner_id == owner_id, CliCallLog.called_at >= since_utc)
        .scalar()
        or 0
    )


def _five_hour_window_start_local(now_local: datetime) -> datetime:
    """The current fixed 5-hour block's start, still in `now_local`'s own
    tz -- a grid anchored at local midnight (00:00, 05:00, 10:00, 15:00,
    20:00), not a rolling trailing-5-hours window. Chosen to match how
    the daily boundary already anchors at midnight, with no separate
    input needed for where the 5-hour grid itself starts.
    """
    midnight = now_local.replace(hour=0, minute=0, second=0, microsecond=0)
    block_index = (now_local - midnight) // timedelta(hours=5)
    return midnight + block_index * timedelta(hours=5)


def _week_reset_instant_utc(now_local: datetime, reset_day: str, reset_time: str, tz: ZoneInfo) -> datetime:
    """The most recent weekly reset instant at or before `now_local`,
    converted back to UTC. `reset_day` is a weekday name
    ("monday".."sunday"); `reset_time` is "HH:MM" local to `tz`.
    """
    reset_weekday = _WEEKDAYS.index(reset_day.lower())
    hour, minute = (int(part) for part in reset_time.split(":"))
    days_since_reset_day = (now_local.weekday() - reset_weekday) % 7
    candidate = (now_local - timedelta(days=days_since_reset_day)).replace(hour=hour, minute=minute, second=0, microsecond=0)
    if candidate > now_local:
        candidate -= timedelta(days=7)
    return candidate.astimezone(ZoneInfo("UTC")).replace(tzinfo=None)


def check_cli_usage_caps(db: Session, owner_id: str, settings) -> str | None:
    """Returns a human-readable reason to stop if any configured cap is
    already met or exceeded as of right now, else None. Doesn't itself
    record anything -- call record_cli_call separately once the call
    actually happens.
    """
    tz = ZoneInfo(settings.cli_timezone)
    now_local = datetime.now(tz)

    checks = [
        ("cli_max_calls_per_5h", _five_hour_window_start_local(now_local).astimezone(ZoneInfo("UTC")).replace(tzinfo=None), "5-hour"),
        (
            "cli_max_calls_per_day",
            now_local.replace(hour=0, minute=0, second=0, microsecond=0).astimezone(ZoneInfo("UTC")).replace(tzinfo=None),
            "daily",
        ),
        (
            "cli_max_calls_per_week",
            _week_reset_instant_utc(now_local, settings.cli_week_reset_day, settings.cli_week_reset_time, tz),
            "weekly",
        ),
    ]
    for field, window_start_utc, label in checks:
        max_calls = getattr(settings, field)
        if max_calls is None:
            continue
        count = _count_since(db, owner_id, window_start_utc)
        if count >= max_calls:
            return f"{label} claude -p cap reached ({count}/{max_calls}) -- resumes after the {label} window resets"
    return None


def get_cli_usage_summary(db: Session, owner_id: str, settings) -> list[dict]:
    """Current used/max and next-reset instant for each configured
    window, for the Settings page -- so "it's capped" shows the same
    numbers check_cli_usage_caps is actually enforcing, not a separate
    guess. A window with no configured max is still included (used
    count, max: None) rather than omitted, so the page can still show
    "12 calls this week" even uncapped.
    """
    tz = ZoneInfo(settings.cli_timezone)
    now_local = datetime.now(tz)

    windows = [
        ("5h", "cli_max_calls_per_5h", _five_hour_window_start_local(now_local), timedelta(hours=5)),
        (
            "day",
            "cli_max_calls_per_day",
            now_local.replace(hour=0, minute=0, second=0, microsecond=0),
            timedelta(days=1),
        ),
    ]
    week_start_local = _week_reset_instant_utc(now_local, settings.cli_week_reset_day, settings.cli_week_reset_time, tz)
    week_start_local = week_start_local.replace(tzinfo=ZoneInfo("UTC")).astimezone(tz)
    windows.append(("week", "cli_max_calls_per_week", week_start_local, timedelta(weeks=1)))

    summary = []
    for label, field, window_start_local, window_length in windows:
        window_start_utc = window_start_local.astimezone(ZoneInfo("UTC")).replace(tzinfo=None)
        summary.append(
            {
                "window": label,
                "used": _count_since(db, owner_id, window_start_utc),
                "max": getattr(settings, field),
                "resets_at": (window_start_local + window_length).isoformat(),
            }
        )
    return summary
