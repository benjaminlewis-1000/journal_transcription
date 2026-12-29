from datetime import datetime, timedelta

from app.timeutil import utcnow
from app.models import Batch, Notebook, Page, Project, Run, Scan
from app.worker import worker
from tests.conftest import TEST_CROP, add_user, write_test_original

OWNER = "admin-a"


def _make_batch_with_page(db, tmp_path, submitted_at=None, poll_failures=0):
    project = Project(name="p", source_type="local", source_path_or_folder_id=str(tmp_path), credential_owner_id=add_user(db, OWNER).id)
    db.add(project)
    db.flush()
    notebook = Notebook(project_id=project.id, label="nb", sort_key="nb")
    db.add(notebook)
    db.flush()
    img_path = tmp_path / "p0.jpg"
    write_test_original(img_path)
    scan = Scan(notebook_id=notebook.id, filename="p0.jpg", source_ref=str(img_path), file_hash="h0")
    db.add(scan)
    db.flush()
    page = Page(scan_id=scan.id, notebook_id=notebook.id, seq=0, crop=TEST_CROP, status="submitted")
    db.add(page)
    db.flush()
    batch = Batch(
        project_id=project.id,
        api_batch_id="api-batch-1",
        model="claude-sonnet-5-5",
        status="submitted",
        submitted_at=submitted_at,
        poll_failures=poll_failures,
    )
    db.add(batch)
    db.flush()
    run = Run(page_id=page.id, batch_id=batch.id, engine="batch", model="claude-sonnet-5-5", raw_json={})
    db.add(run)
    db.commit()
    return page, batch


def test_poll_batches_gives_up_after_repeated_exceptions(db_session, tmp_path, monkeypatch):
    def _raise(db, batch):
        raise RuntimeError("expired batch, no longer retrievable")

    monkeypatch.setattr("app.services.batch_collect.collect_batch_results", _raise)
    page, batch = _make_batch_with_page(db_session, tmp_path, poll_failures=worker.MAX_BATCH_POLL_FAILURES - 1)

    worker.poll_batches(db_session)

    db_session.refresh(batch)
    db_session.refresh(page)
    assert batch.status == "failed"
    assert batch.error == "repeated poll/collect failures -- see worker logs"
    assert page.status == "ready"  # under MAX_TRANSCRIPTION_ATTEMPTS, so sent back for retry
    assert page.transcription_attempts == 1


def test_poll_batches_keeps_trying_below_the_failure_threshold(db_session, tmp_path, monkeypatch):
    def _raise(db, batch):
        raise RuntimeError("transient network error")

    monkeypatch.setattr("app.services.batch_collect.collect_batch_results", _raise)
    page, batch = _make_batch_with_page(db_session, tmp_path, poll_failures=0)

    worker.poll_batches(db_session)

    db_session.refresh(batch)
    db_session.refresh(page)
    assert batch.status == "submitted"  # not given up on yet
    assert batch.poll_failures == 1
    assert page.status == "submitted"  # untouched


def test_poll_batches_gives_up_on_a_stale_batch_even_without_exceptions(db_session, tmp_path, monkeypatch):
    monkeypatch.setattr(
        "app.services.batch_collect.collect_batch_results", lambda db, batch: {"status": "in_progress", "collected": 0}
    )
    stale_time = utcnow() - timedelta(hours=worker.BATCH_STALE_HOURS + 1)
    page, batch = _make_batch_with_page(db_session, tmp_path, submitted_at=stale_time)

    worker.poll_batches(db_session)

    db_session.refresh(batch)
    db_session.refresh(page)
    assert batch.status == "failed"
    assert "still 'in_progress'" in batch.error
    assert page.status == "ready"


def test_poll_batches_leaves_a_fresh_in_progress_batch_alone(db_session, tmp_path, monkeypatch):
    monkeypatch.setattr(
        "app.services.batch_collect.collect_batch_results", lambda db, batch: {"status": "in_progress", "collected": 0}
    )
    page, batch = _make_batch_with_page(db_session, tmp_path, submitted_at=utcnow())

    worker.poll_batches(db_session)

    db_session.refresh(batch)
    db_session.refresh(page)
    assert batch.status == "submitted"
    assert page.status == "submitted"


def _attach_then_fail(db_session, tmp_path, monkeypatch, error):
    """Collects a one-page batch whose result fails to apply halfway (after
    attach_transcription has written the page's text), with `error`."""
    from app.services import batch_collect
    from app.services.transcription_results import attach_transcription

    page, batch = _make_batch_with_page(db_session, tmp_path)

    class Engine:
        def __init__(self, owner_id=None):
            pass

        def poll(self, _):
            return "ended"

        def collect(self, _):
            return [{"custom_id": page.id, "status": "succeeded", "transcription": {"lines": [{"n": 1, "text": "x"}]},
                     "error": None, "tokens_in": 1, "tokens_out": 1, "tokens_cache_write": 0, "tokens_cache_read": 0}]

    def attach_then_fail(db, pg, run, page_json):
        attach_transcription(db, pg, run, page_json)
        raise error

    monkeypatch.setattr(batch_collect, "BatchEngine", Engine)
    monkeypatch.setattr(batch_collect, "attach_transcription", attach_then_fail)
    worker.poll_batches(db_session)
    db_session.expire_all()
    return page, batch


def test_a_database_error_while_collecting_commits_none_of_it(db_session, tmp_path, monkeypatch):
    """Audit 2026-12-15 #1: the error handler used to commit whatever the
    collect had got through, leaving those pages transcribed under a batch
    still "submitted" -- for the next tick to apply all over again. A
    database error still fails the whole collect (audit #32 changed this
    only for a result that can't be applied)."""
    from sqlalchemy.exc import OperationalError

    page, batch = _attach_then_fail(db_session, tmp_path, monkeypatch, OperationalError("UPDATE", {}, Exception("database is locked")))
    assert (page.status, page.text, batch.status, batch.poll_failures) == ("submitted", None, "submitted", 1)


def test_a_result_that_fails_to_apply_costs_only_its_page_with_nothing_half_applied(db_session, tmp_path, monkeypatch):
    """Audit #32: anything else that goes wrong applying a result is that
    result's problem. Its page counts a failure and goes back to be sent
    again, nothing it wrote is kept, and the batch is done, so nothing is
    applied twice."""
    page, batch = _attach_then_fail(db_session, tmp_path, monkeypatch, RuntimeError("boom, halfway through"))
    assert (page.status, page.text, page.transcription_attempts, batch.status, batch.poll_failures) == ("ready", None, 1, "collected", 0)


def test_pages_still_missing_after_repeated_downloads_are_sent_back_to_be_resubmitted(db_session, tmp_path, monkeypatch):
    from app.services import batch_collect

    page, batch = _make_batch_with_page(db_session, tmp_path)

    class Engine:
        def __init__(self, owner_id=None):
            pass

        def poll(self, _):
            return "ended"

        def collect(self, _):
            return []  # the page never shows up in the download

    monkeypatch.setattr(batch_collect, "BatchEngine", Engine)

    for _ in range(worker.MAX_BATCH_POLL_FAILURES - 1):
        worker.poll_batches(db_session)
    db_session.expire_all()
    assert (batch.status, page.status) == ("submitted", "submitted")  # still re-downloading

    worker.poll_batches(db_session)

    db_session.expire_all()
    assert batch.status == "failed"
    assert "missing 1 page(s)" in batch.error
    assert page.status == "ready"  # back in line to be resubmitted
