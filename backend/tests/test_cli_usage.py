"""Covers app/services/cli_usage.py -- the hard, tracked (not estimated)
ceilings on real claude -p calls, and their wiring into
submit_ready_pages_via_cli. The 5-hour window is a fixed grid anchored at
local midnight (00:00, 05:00, 10:00, 15:00, 20:00), not a rolling
trailing-5-hours window -- see cli_usage.py's module docstring.
"""
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from app.timeutil import utcnow
from app.config import Settings
from app.models import CliCallLog
from app.services.cli_usage import check_cli_usage_caps, get_cli_usage_summary, record_cli_call
from tests.conftest import TEST_CROP, add_user, write_test_original


def _settings(**overrides):
    return Settings(cli_timezone="UTC", cli_week_reset_day="monday", cli_week_reset_time="00:00", **overrides)


def test_no_caps_configured_never_blocks(db_session):
    for _ in range(50):
        record_cli_call(db_session, "owner-a")
    assert check_cli_usage_caps(db_session, "owner-a", _settings()) is None


def test_daily_cap_blocks_once_reached_and_is_scoped_per_owner(db_session):
    settings = _settings(cli_max_calls_per_day=2)
    record_cli_call(db_session, "owner-a")
    assert check_cli_usage_caps(db_session, "owner-a", settings) is None
    record_cli_call(db_session, "owner-a")
    reason = check_cli_usage_caps(db_session, "owner-a", settings)
    assert reason is not None
    assert "daily" in reason

    # A different owner's calls don't count against owner-a's cap.
    for _ in range(5):
        record_cli_call(db_session, "owner-b")
    assert check_cli_usage_caps(db_session, "owner-b", settings) is not None  # owner-b hit its own cap
    assert check_cli_usage_caps(db_session, "owner-a", settings) is not None  # still blocked, unaffected by owner-b


def test_daily_cap_resets_at_local_midnight(db_session):
    settings = _settings(cli_max_calls_per_day=1)
    yesterday = utcnow() - timedelta(days=1)
    db_session.add(CliCallLog(owner_id="owner-a", called_at=yesterday))
    db_session.commit()
    # Yesterday's call shouldn't count against today's fresh daily window.
    assert check_cli_usage_caps(db_session, "owner-a", settings) is None


def test_five_hour_cap_resets_on_the_fixed_grid_not_a_rolling_window(db_session):
    settings = _settings(cli_max_calls_per_5h=1)
    now_utc = datetime.now(ZoneInfo("UTC"))
    # A call from 4 hours ago, in a *different* 5-hour grid block, should
    # not count against the current block even though it's within a
    # rolling trailing-5-hours window.
    midnight = now_utc.replace(hour=0, minute=0, second=0, microsecond=0)
    current_block_start = midnight + ((now_utc - midnight) // timedelta(hours=5)) * timedelta(hours=5)
    if current_block_start == midnight:
        # Can't construct a "previous block" call before midnight -- skip
        # the edge-of-day case rather than asserting something false.
        return
    previous_block_call = current_block_start - timedelta(minutes=1)
    db_session.add(CliCallLog(owner_id="owner-a", called_at=previous_block_call.astimezone(ZoneInfo("UTC")).replace(tzinfo=None)))
    db_session.commit()
    assert check_cli_usage_caps(db_session, "owner-a", settings) is None


def test_weekly_cap_uses_the_configured_reset_day_and_time(db_session):
    settings = _settings(cli_max_calls_per_week=1)
    now_utc = datetime.now(ZoneInfo("UTC"))
    days_since_monday = now_utc.weekday()
    this_weeks_reset = (now_utc - timedelta(days=days_since_monday)).replace(hour=0, minute=0, second=0, microsecond=0)
    before_reset = (this_weeks_reset - timedelta(minutes=1)).replace(tzinfo=None)
    db_session.add(CliCallLog(owner_id="owner-a", called_at=before_reset))
    db_session.commit()
    # A call from before this week's reset instant shouldn't count
    # against this week's fresh cap.
    assert check_cli_usage_caps(db_session, "owner-a", settings) is None

    record_cli_call(db_session, "owner-a")
    assert check_cli_usage_caps(db_session, "owner-a", settings) is not None


def test_submit_via_cli_stops_cleanly_when_the_daily_cap_is_already_reached(db_session, tmp_path, monkeypatch):
    from app.models import Notebook, Page, Project, Scan
    from app.services.batch_submit import submit_ready_pages_via_cli

    project = Project(name="p", source_type="local", source_path_or_folder_id=str(tmp_path), credential_owner_id=add_user(db_session, "owner-a").id)
    db_session.add(project)
    db_session.flush()
    notebook = Notebook(project_id=project.id, label="nb", sort_key="nb")
    db_session.add(notebook)
    db_session.flush()
    img_path = tmp_path / "p0.jpg"
    write_test_original(img_path)
    scan = Scan(notebook_id=notebook.id, filename="p0.jpg", source_ref=str(img_path), file_hash="h0", human_reviewed=True)
    db_session.add(scan)
    db_session.flush()
    page = Page(scan_id=scan.id, notebook_id=notebook.id, seq=0, side="single", crop=TEST_CROP, status="ready")
    db_session.add(page)
    db_session.commit()

    (tmp_path / "claude_creds.json").write_text("{}")
    fake_settings = lambda user_id=None: Settings(  # noqa: E731
        transcription_enabled=True,
        batch_min_pages=1,
        claude_credentials_file=str(tmp_path / "claude_creds.json"),
        cli_max_calls_per_day=0,
    )
    monkeypatch.setattr("app.services.batch_submit.get_settings", fake_settings)
    monkeypatch.setattr("app.services.transcribe.get_settings", fake_settings)
    called = []
    monkeypatch.setattr(
        "app.services.transcribe.CliEngine.transcribe_one",
        lambda self, page_input, model=None: called.append(page_input.page_id),
    )

    result = submit_ready_pages_via_cli(db_session, project)

    assert called == []  # never even attempted -- the cap was already at 0
    assert result["done"] == 0
    assert result["cap_hit"] is not None and "daily" in result["cap_hit"]
    db_session.refresh(page)
    assert page.status == "ready"


def test_usage_summary_reflects_real_counts_and_configured_maxes(db_session):
    settings = _settings(cli_max_calls_per_5h=10, cli_max_calls_per_day=50, cli_max_calls_per_week=None)
    for _ in range(3):
        record_cli_call(db_session, "owner-a")
    record_cli_call(db_session, "owner-b")  # different owner, shouldn't count

    summary = {row["window"]: row for row in get_cli_usage_summary(db_session, "owner-a", settings)}

    assert summary["5h"]["used"] == 3
    assert summary["5h"]["max"] == 10
    assert summary["day"]["used"] == 3
    assert summary["day"]["max"] == 50
    assert summary["week"]["used"] == 3
    assert summary["week"]["max"] is None  # uncapped window still reported, not omitted
    for row in summary.values():
        assert row["resets_at"]  # a real ISO timestamp, not None


def test_usage_summary_resets_at_moves_to_the_next_boundary_once_the_current_one_passes(db_session):
    settings = _settings(cli_max_calls_per_5h=10)
    now = datetime.now(ZoneInfo("UTC"))
    summary = {row["window"]: row for row in get_cli_usage_summary(db_session, "owner-a", settings)}
    resets_at = datetime.fromisoformat(summary["5h"]["resets_at"])
    assert resets_at > now
    assert resets_at - now <= timedelta(hours=5)
