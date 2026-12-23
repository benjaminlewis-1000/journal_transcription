from datetime import datetime, timedelta

from app.config import Settings
from app.models import Batch, Notebook, Page, Project, Scan
from app.services.transcribe import UsageLimitError
from app.worker import worker
from tests.conftest import TEST_CROP, add_user, write_test_original

OWNER = "admin-a"


class _FakeBatchEngine:
    def __init__(self, owner_id=None):
        pass

    def submit(self, pages, model):
        return "fake-batch-id"


class _FakeCliEngine:
    def __init__(self, owner_id=None):
        pass

    def transcribe_one(self, page, model=None):
        return {"lines": [{"n": 1, "text": "ok", "new_paragraph": True}], "uncertain": []}


class _FakeCliEngineBadCredential:
    def __init__(self, owner_id=None):
        pass

    def transcribe_one(self, page, model=None):
        raise RuntimeError("claude -p failed: Not logged in · Please run /login")


class _FakeCliEngineUsageLimit:
    def __init__(self, owner_id=None):
        pass

    def transcribe_one(self, page, model=None):
        raise UsageLimitError("You have hit your usage limit. Try again later.")


def _make_project_with_ready_pages(db, tmp_path, count, created_at=None, human_reviewed=True):
    project = Project(name="p", source_type="local", source_path_or_folder_id=str(tmp_path), credential_owner_id=add_user(db, OWNER).id)
    db.add(project)
    db.flush()
    notebook = Notebook(project_id=project.id, label="nb", sort_key="nb")
    db.add(notebook)
    db.flush()
    for i in range(count):
        img_path = tmp_path / f"p{i}.jpg"
        write_test_original(img_path)
        scan = Scan(notebook_id=notebook.id, filename=f"p{i}.jpg", source_ref=str(img_path), file_hash=f"h{i}", human_reviewed=human_reviewed)
        db.add(scan)
        db.flush()
        page = Page(scan_id=scan.id, notebook_id=notebook.id, seq=i, side="single", crop=TEST_CROP, status="ready")
        if created_at:
            page.created_at = created_at
        db.add(page)
    db.commit()
    return project


def _mock_settings(monkeypatch, **overrides):
    monkeypatch.setattr("app.services.batch_submit.get_settings", lambda user_id=None: Settings(**overrides))
    monkeypatch.setattr("app.services.transcribe.get_settings", lambda user_id=None: Settings(**overrides))
    # run_batch_auto_submit's own engine-selection read (distinct from the
    # two above, which the functions it calls use internally).
    monkeypatch.setattr("app.config.get_settings", lambda user_id=None: Settings(**overrides))
    # Real write_overrides would try to write under the real
    # journal_data_dir -- a safe no-op default for tests that don't care
    # about the cli_credential_error persistence itself; tests that do
    # care monkeypatch this again afterwards with a recorder.
    monkeypatch.setattr("app.config.write_overrides", lambda *a, **k: None)


def test_auto_submit_is_silently_skipped_while_transcription_is_disabled(db_session, tmp_path, monkeypatch):
    monkeypatch.setattr("app.services.batch_submit.BatchEngine", _FakeBatchEngine)
    _mock_settings(monkeypatch, transcription_enabled=False)
    _make_project_with_ready_pages(db_session, tmp_path, count=25)

    worker.run_batch_auto_submit(db_session)  # must not raise

    assert db_session.query(Page).filter_by(status="submitted").count() == 0


def test_auto_submit_fires_once_the_threshold_is_met(db_session, tmp_path, monkeypatch):
    monkeypatch.setattr("app.services.batch_submit.BatchEngine", _FakeBatchEngine)
    _mock_settings(monkeypatch, transcription_enabled=True, batch_min_pages=20)
    _make_project_with_ready_pages(db_session, tmp_path, count=25)

    worker.run_batch_auto_submit(db_session)

    assert db_session.query(Page).filter_by(status="submitted").count() == 25
    assert db_session.query(Batch).count() == 1


def test_auto_submit_never_touches_a_deferred_page(db_session, tmp_path, monkeypatch):
    # A deferred page (a cover/doodle a human marked "don't transcribe",
    # see Page.deferred) stays "ready" forever -- it must never match
    # the submittable-pages query just because of that status, or it'd
    # get sent for real transcription spend nobody asked for.
    monkeypatch.setattr("app.services.batch_submit.BatchEngine", _FakeBatchEngine)
    _mock_settings(monkeypatch, transcription_enabled=True, batch_min_pages=1)
    project = _make_project_with_ready_pages(db_session, tmp_path, count=2)
    pages = db_session.query(Page).join(Notebook).filter(Notebook.project_id == project.id).all()
    pages[0].deferred = True
    db_session.commit()

    worker.run_batch_auto_submit(db_session)

    db_session.refresh(pages[0])
    db_session.refresh(pages[1])
    assert pages[0].status == "ready"
    assert pages[1].status == "submitted"


def test_auto_submit_holds_a_small_fresh_batch(db_session, tmp_path, monkeypatch):
    monkeypatch.setattr("app.services.batch_submit.BatchEngine", _FakeBatchEngine)
    _mock_settings(monkeypatch, transcription_enabled=True, batch_min_pages=20)
    _make_project_with_ready_pages(db_session, tmp_path, count=3)

    worker.run_batch_auto_submit(db_session)

    assert db_session.query(Page).filter_by(status="submitted").count() == 0


def test_auto_submit_fires_for_a_small_batch_once_it_has_aged_past_24h(db_session, tmp_path, monkeypatch):
    monkeypatch.setattr("app.services.batch_submit.BatchEngine", _FakeBatchEngine)
    _mock_settings(monkeypatch, transcription_enabled=True, batch_min_pages=20)
    old = datetime.utcnow() - timedelta(hours=25)
    _make_project_with_ready_pages(db_session, tmp_path, count=3, created_at=old)

    worker.run_batch_auto_submit(db_session)

    assert db_session.query(Page).filter_by(status="submitted").count() == 3


def test_auto_submit_never_touches_pages_whose_scan_is_not_human_reviewed(db_session, tmp_path, monkeypatch):
    """The actual incident this guards against: enabling
    transcription_enabled must not be enough on its own to spend real
    money on a page nobody has actually looked at -- not even with
    force, not even aged past the hold window. See Scan.human_reviewed.
    """
    monkeypatch.setattr("app.services.batch_submit.BatchEngine", _FakeBatchEngine)
    _mock_settings(monkeypatch, transcription_enabled=True, batch_min_pages=1)
    old = datetime.utcnow() - timedelta(hours=25)
    _make_project_with_ready_pages(db_session, tmp_path, count=25, created_at=old, human_reviewed=False)

    worker.run_batch_auto_submit(db_session)

    assert db_session.query(Page).filter_by(status="submitted").count() == 0
    assert db_session.query(Page).filter_by(status="ready").count() == 25
    assert db_session.query(Batch).count() == 0


def test_auto_submit_only_touches_the_reviewed_subset_in_a_mixed_project(db_session, tmp_path, monkeypatch):
    monkeypatch.setattr("app.services.batch_submit.BatchEngine", _FakeBatchEngine)
    _mock_settings(monkeypatch, transcription_enabled=True, batch_min_pages=1)
    project = _make_project_with_ready_pages(db_session, tmp_path, count=5, human_reviewed=True)
    # Same project, same notebook structure, more pages added unreviewed.
    from app.models import Notebook as NotebookModel

    notebook = db_session.query(NotebookModel).filter_by(project_id=project.id).one()
    for i in range(5, 10):
        img_path = tmp_path / f"p{i}.jpg"
        write_test_original(img_path)
        scan = Scan(notebook_id=notebook.id, filename=f"p{i}.jpg", source_ref=str(img_path), file_hash=f"h{i}", human_reviewed=False)
        db_session.add(scan)
        db_session.flush()
        db_session.add(Page(scan_id=scan.id, notebook_id=notebook.id, seq=i, side="single", crop=TEST_CROP, status="ready"))
    db_session.commit()

    worker.run_batch_auto_submit(db_session)

    assert db_session.query(Page).filter_by(status="submitted").count() == 5
    assert db_session.query(Page).filter_by(status="ready").count() == 5


def test_auto_submit_routes_to_cli_engine_and_drips_slowly_when_thats_the_default(db_session, tmp_path, monkeypatch):
    # The actual bug this guards against: an admin's "claude -p" default
    # engine setting used to be completely ignored here -- this tick
    # always used the Batch API regardless, spending real API credit an
    # admin had explicitly chosen not to spend (see commit history/the
    # session that found this live). Also covers the "slow, steady
    # drip" requirement: claude -p rides on a Pro/Max usage budget much
    # smaller than real API rate limits, so one tick must not try to
    # process the whole backlog at once.
    from app.services import batch_submit

    monkeypatch.setattr("app.services.batch_submit.CliEngine", _FakeCliEngine)
    _mock_settings(monkeypatch, transcription_enabled=True, batch_min_pages=1, journal_default_engine="cli")
    _make_project_with_ready_pages(db_session, tmp_path, count=10)

    worker.run_batch_auto_submit(db_session)

    assert db_session.query(Page).filter_by(status="transcribed").count() == batch_submit.CLI_AUTO_SUBMIT_MAX_PAGES_PER_TICK
    assert db_session.query(Page).filter_by(status="ready").count() == 10 - batch_submit.CLI_AUTO_SUBMIT_MAX_PAGES_PER_TICK
    # Never touched the Batch API path at all.
    assert db_session.query(Batch).count() == 0


def test_auto_submit_withholds_batch_api_during_the_one_minute_arm_delay(db_session, tmp_path, monkeypatch):
    """The Batch API spends real money the instant a submit fires -- an
    admin who flips transcription_enabled on and immediately catches a
    mistake (wrong project, wrong moment) should have a window to undo
    it before the worker's own tick acts on it.
    """
    monkeypatch.setattr("app.services.batch_submit.BatchEngine", _FakeBatchEngine)
    recently_armed = datetime.utcnow().isoformat()
    _mock_settings(monkeypatch, transcription_enabled=True, batch_min_pages=20, batch_auto_submit_armed_at=recently_armed)
    _make_project_with_ready_pages(db_session, tmp_path, count=25)

    worker.run_batch_auto_submit(db_session)

    assert db_session.query(Page).filter_by(status="submitted").count() == 0
    assert db_session.query(Batch).count() == 0


def test_auto_submit_proceeds_once_the_arm_delay_has_elapsed(db_session, tmp_path, monkeypatch):
    monkeypatch.setattr("app.services.batch_submit.BatchEngine", _FakeBatchEngine)
    armed_a_while_ago = (datetime.utcnow() - timedelta(minutes=5)).isoformat()
    _mock_settings(monkeypatch, transcription_enabled=True, batch_min_pages=20, batch_auto_submit_armed_at=armed_a_while_ago)
    _make_project_with_ready_pages(db_session, tmp_path, count=25)

    worker.run_batch_auto_submit(db_session)

    assert db_session.query(Page).filter_by(status="submitted").count() == 25


def test_auto_submit_withholds_batch_api_while_split_review_is_active(db_session, tmp_path, monkeypatch):
    """Even above batch_min_pages, an active split-review session
    shouldn't get sliced into multiple separately-submitted batches.
    """
    monkeypatch.setattr("app.services.batch_submit.BatchEngine", _FakeBatchEngine)
    _mock_settings(monkeypatch, transcription_enabled=True, batch_min_pages=20)
    project = _make_project_with_ready_pages(db_session, tmp_path, count=25)
    project.last_split_activity_at = datetime.utcnow()
    db_session.commit()

    worker.run_batch_auto_submit(db_session)

    assert db_session.query(Page).filter_by(status="submitted").count() == 0
    assert db_session.query(Batch).count() == 0


def test_auto_submit_proceeds_once_split_activity_has_cooled_down(db_session, tmp_path, monkeypatch):
    monkeypatch.setattr("app.services.batch_submit.BatchEngine", _FakeBatchEngine)
    _mock_settings(monkeypatch, transcription_enabled=True, batch_min_pages=20)
    project = _make_project_with_ready_pages(db_session, tmp_path, count=25)
    project.last_split_activity_at = datetime.utcnow() - timedelta(minutes=10)
    db_session.commit()

    worker.run_batch_auto_submit(db_session)

    assert db_session.query(Page).filter_by(status="submitted").count() == 25


def test_auto_submit_proceeds_when_split_activity_was_never_recorded(db_session, tmp_path, monkeypatch):
    monkeypatch.setattr("app.services.batch_submit.BatchEngine", _FakeBatchEngine)
    _mock_settings(monkeypatch, transcription_enabled=True, batch_min_pages=20)
    project = _make_project_with_ready_pages(db_session, tmp_path, count=25)
    assert project.last_split_activity_at is None

    worker.run_batch_auto_submit(db_session)

    assert db_session.query(Page).filter_by(status="submitted").count() == 25


def test_auto_submit_proceeds_when_armed_at_was_never_recorded(db_session, tmp_path, monkeypatch):
    """A project already enabled before this field existed (or never
    toggled since) has armed_at=None -- treated as already armed, not
    blocked forever.
    """
    monkeypatch.setattr("app.services.batch_submit.BatchEngine", _FakeBatchEngine)
    _mock_settings(monkeypatch, transcription_enabled=True, batch_min_pages=20, batch_auto_submit_armed_at=None)
    _make_project_with_ready_pages(db_session, tmp_path, count=25)

    worker.run_batch_auto_submit(db_session)

    assert db_session.query(Page).filter_by(status="submitted").count() == 25


def test_auto_submit_records_cli_credential_error_on_a_real_cli_failure(db_session, tmp_path, monkeypatch):
    monkeypatch.setattr("app.services.batch_submit.CliEngine", _FakeCliEngineBadCredential)
    _mock_settings(monkeypatch, transcription_enabled=True, batch_min_pages=1, journal_default_engine="cli")
    _make_project_with_ready_pages(db_session, tmp_path, count=3)

    recorded: dict = {}
    monkeypatch.setattr(
        "app.config.write_overrides", lambda updates, owner_id=None: recorded.update(updates) or recorded.setdefault("_owner", owner_id)
    )

    worker.run_batch_auto_submit(db_session)

    assert "Not logged in" in recorded["cli_credential_error"]
    assert recorded["_owner"] == OWNER
    assert db_session.query(Page).filter_by(status="submitted").count() == 0


def test_auto_submit_never_falls_back_to_batch_when_cli_credential_is_known_inactive(db_session, tmp_path, monkeypatch):
    """Batch API spend is explicit-opt-in-only, in every case -- a dead
    claude -p credential must never be a trigger for the worker to
    start spending real per-token API credit on an admin's behalf, even
    with an Anthropic key configured. Ready pages just wait for the
    credential to be fixed; see run_cli_credential_heartbeat for how
    that recovery is actually detected.
    """
    monkeypatch.setattr("app.services.batch_submit.BatchEngine", _FakeBatchEngine)
    monkeypatch.setattr("app.services.batch_submit.CliEngine", _FakeCliEngineBadCredential)
    _mock_settings(
        monkeypatch,
        transcription_enabled=True,
        batch_min_pages=1,
        journal_default_engine="cli",
        cli_credential_error="claude -p failed: Not logged in",
        anthropic_api_key="sk-present-but-must-not-be-used-automatically",
    )
    _make_project_with_ready_pages(db_session, tmp_path, count=5)

    worker.run_batch_auto_submit(db_session)

    assert db_session.query(Page).filter_by(status="submitted").count() == 0
    assert db_session.query(Batch).count() == 0
    assert db_session.query(Page).filter_by(status="ready").count() == 5


def test_auto_submit_records_a_cooldown_on_a_real_usage_limit_hit(db_session, tmp_path, monkeypatch):
    """Distinct from a broken credential (see
    test_auto_submit_records_cli_credential_error_on_a_real_cli_failure):
    claude -p's own Pro/Max 5-hour usage limit is certain to clear on
    its own, so it must record cli_usage_limit_hit_at, NOT
    cli_credential_error -- otherwise it'd trigger the same indefinite,
    admin-fixable-only pause a real credential problem does.
    """
    monkeypatch.setattr("app.services.batch_submit.CliEngine", _FakeCliEngineUsageLimit)
    _mock_settings(monkeypatch, transcription_enabled=True, batch_min_pages=1, journal_default_engine="cli")
    _make_project_with_ready_pages(db_session, tmp_path, count=3)

    recorded: dict = {}
    monkeypatch.setattr("app.config.write_overrides", lambda updates, owner_id=None: recorded.update(updates))

    worker.run_batch_auto_submit(db_session)

    assert recorded.get("cli_usage_limit_hit_at") is not None
    assert "cli_credential_error" not in recorded
    assert db_session.query(Page).filter_by(status="submitted").count() == 0
    assert db_session.query(Page).filter_by(status="ready").count() == 3


def test_auto_submit_does_not_retry_within_the_5h_cooldown(db_session, tmp_path, monkeypatch):
    just_hit = datetime.utcnow().isoformat()
    monkeypatch.setattr("app.services.batch_submit.CliEngine", _FakeCliEngineUsageLimit)
    _mock_settings(
        monkeypatch, transcription_enabled=True, batch_min_pages=1, journal_default_engine="cli", cli_usage_limit_hit_at=just_hit
    )
    _make_project_with_ready_pages(db_session, tmp_path, count=3)

    calls = {"n": 0}
    from app.services import batch_submit as _batch_submit_module

    orig_submit = _batch_submit_module.submit_ready_pages_via_cli

    def _counting_submit(*a, **k):
        calls["n"] += 1
        return orig_submit(*a, **k)

    monkeypatch.setattr("app.services.batch_submit.submit_ready_pages_via_cli", _counting_submit)

    worker.run_batch_auto_submit(db_session)

    assert calls["n"] == 0
    assert db_session.query(Page).filter_by(status="ready").count() == 3


def test_auto_submit_probes_a_single_page_once_the_cooldown_elapses_and_clears_on_success(db_session, tmp_path, monkeypatch):
    long_ago = (datetime.utcnow() - timedelta(hours=6)).isoformat()
    monkeypatch.setattr("app.services.batch_submit.CliEngine", _FakeCliEngine)
    _mock_settings(
        monkeypatch, transcription_enabled=True, batch_min_pages=1, journal_default_engine="cli", cli_usage_limit_hit_at=long_ago
    )
    _make_project_with_ready_pages(db_session, tmp_path, count=10)

    recorded: dict = {}
    monkeypatch.setattr("app.config.write_overrides", lambda updates, owner_id=None: recorded.update(updates))

    worker.run_batch_auto_submit(db_session)

    # Cleared, and the rest of the normal per-tick budget ran in the same tick.
    assert recorded.get("cli_usage_limit_hit_at") is None
    assert "cli_usage_limit_hit_at" in recorded
    from app.services import batch_submit

    assert db_session.query(Page).filter_by(status="transcribed").count() == batch_submit.CLI_AUTO_SUBMIT_MAX_PAGES_PER_TICK


def test_auto_submit_resets_the_cooldown_if_the_probe_still_hits_the_usage_limit(db_session, tmp_path, monkeypatch):
    long_ago = (datetime.utcnow() - timedelta(hours=6)).isoformat()
    monkeypatch.setattr("app.services.batch_submit.CliEngine", _FakeCliEngineUsageLimit)
    _mock_settings(
        monkeypatch, transcription_enabled=True, batch_min_pages=1, journal_default_engine="cli", cli_usage_limit_hit_at=long_ago
    )
    _make_project_with_ready_pages(db_session, tmp_path, count=3)

    recorded: dict = {}
    monkeypatch.setattr("app.config.write_overrides", lambda updates, owner_id=None: recorded.update(updates))

    worker.run_batch_auto_submit(db_session)

    new_hit_at = datetime.fromisoformat(recorded["cli_usage_limit_hit_at"])
    assert new_hit_at > datetime.fromisoformat(long_ago)
    assert db_session.query(Page).filter_by(status="submitted").count() == 0


def test_auto_submit_never_probes_when_the_5h_cap_is_explicitly_zero(db_session, tmp_path, monkeypatch):
    long_ago = (datetime.utcnow() - timedelta(hours=6)).isoformat()
    monkeypatch.setattr("app.services.batch_submit.CliEngine", _FakeCliEngine)
    _mock_settings(
        monkeypatch,
        transcription_enabled=True,
        batch_min_pages=1,
        journal_default_engine="cli",
        cli_usage_limit_hit_at=long_ago,
        cli_max_calls_per_5h=0,
    )
    _make_project_with_ready_pages(db_session, tmp_path, count=3)

    calls = {"n": 0}
    from app.services import batch_submit as _batch_submit_module

    orig_submit = _batch_submit_module.submit_ready_pages_via_cli

    def _counting_submit(*a, **k):
        calls["n"] += 1
        return orig_submit(*a, **k)

    monkeypatch.setattr("app.services.batch_submit.submit_ready_pages_via_cli", _counting_submit)

    worker.run_batch_auto_submit(db_session)

    assert calls["n"] == 0
    assert db_session.query(Page).filter_by(status="ready").count() == 3
