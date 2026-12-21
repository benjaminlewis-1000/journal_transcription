"""How claude -p failures are counted, so none of them can use calls over
and over (audit 2026-12-15 #9). See batch_submit.submit_ready_pages_via_cli."""
import httpx
import pytest
from sqlalchemy.exc import OperationalError

from app.config import Settings
from app.models import CliCallLog, Page
from app.services import batch_submit
from app.services.transcribe import CliCallError, CliUnreachableError, PageInput
from app.worker import worker
from tests.test_worker_batch_auto_submit import OWNER, _make_project_with_ready_pages

GOOD = {"lines": [{"n": 1, "text": "ok", "new_paragraph": True}], "uncertain": []}


@pytest.fixture
def store(monkeypatch):
    """Per-admin settings that remember what's written to them, as the
    real overrides file does between ticks."""
    saved: dict = {}

    def settings(user_id=None):
        return Settings(transcription_enabled=True, batch_min_pages=1, journal_default_engine="cli", **saved)

    for where in ("app.services.batch_submit.get_settings", "app.services.transcribe.get_settings", "app.config.get_settings"):
        monkeypatch.setattr(where, settings)
    monkeypatch.setattr("app.config.write_overrides", lambda updates, owner_id=None: saved.update(updates))
    return saved


def _engine(monkeypatch, outcomes):
    """A CliEngine whose calls go as `outcomes` says, in order (an
    exception is raised, anything else returned); the last one repeats."""
    calls = []

    class Engine:
        def __init__(self, owner_id=None):
            pass

        def transcribe_one(self, page_input, model=None):
            calls.append(page_input.page_id)
            outcome = outcomes[min(len(calls), len(outcomes)) - 1]
            if isinstance(outcome, Exception):
                raise outcome
            return outcome

    monkeypatch.setattr("app.services.batch_submit.CliEngine", Engine)
    return calls


def _pages(db):
    return db.query(Page).order_by(Page.seq).all()


def test_an_unreachable_claude_cli_costs_the_page_nothing(db_session, tmp_path, monkeypatch, store):
    project = _make_project_with_ready_pages(db_session, tmp_path, count=3)
    calls = _engine(monkeypatch, [CliUnreachableError("connection refused")])

    result = batch_submit.submit_ready_pages_via_cli(db_session, project, max_pages=3)

    assert len(calls) == 1  # stopped at the first: every page would fail the same way
    assert result["unreachable"] and not result["credential_error"]
    assert all(p.transcription_attempts == 0 and p.status == "ready" for p in _pages(db_session))
    assert db_session.query(CliCallLog).count() == 0  # nothing was sent, so no call is counted
    assert store.get("cli_failures_in_a_row", 0) == 0


@pytest.mark.parametrize(
    "error",
    [
        CliCallError("claude_cli answered 500"),
        CliCallError("claude -p failed for p: Not logged in"),
        TypeError("an answer nobody expected"),
        KeyError("lines"),
    ],
)
def test_a_failed_call_counts_against_its_page(db_session, tmp_path, monkeypatch, store, error):
    project = _make_project_with_ready_pages(db_session, tmp_path, count=2)
    _engine(monkeypatch, [error, GOOD])

    result = batch_submit.submit_ready_pages_via_cli(db_session, project, max_pages=2)

    first, second = _pages(db_session)
    assert (first.status, first.transcription_attempts) == ("ready", 1)
    assert first.last_transcription_error
    assert second.status == "transcribed"  # the run went on past it
    assert result["done"] == 1 and result["skipped"] == 1
    assert db_session.query(CliCallLog).count() == 2  # both went out
    assert store["cli_failures_in_a_row"] == 0  # the page that worked reset it


def test_a_page_that_failed_goes_to_the_back_of_the_line(db_session, tmp_path, monkeypatch, store):
    project = _make_project_with_ready_pages(db_session, tmp_path, count=2)
    first, second = _pages(db_session)
    first.transcription_attempts = 1
    db_session.commit()
    calls = _engine(monkeypatch, [GOOD])

    batch_submit.submit_ready_pages_via_cli(db_session, project, max_pages=1)

    assert calls == [second.id]


def test_waste_is_capped_when_every_call_fails(db_session, tmp_path, monkeypatch, store):
    """The cost guarantee: 3 failed calls, then a pause; once a check
    lifts the pause, one more failure pauses again."""
    _make_project_with_ready_pages(db_session, tmp_path, count=10)
    calls = _engine(monkeypatch, [CliCallError("claude_cli answered 500")])

    worker.run_batch_auto_submit(db_session)
    assert len(calls) == 3
    assert "3 times in a row" in store["cli_credential_error"]

    for _ in range(5):  # paused: nothing goes out
        worker.run_batch_auto_submit(db_session)
    assert len(calls) == 3

    store["cli_credential_error"] = None  # the daily check or "Check it works" succeeded
    worker.run_batch_auto_submit(db_session)
    assert len(calls) == 4
    assert store["cli_credential_error"]
    assert max(p.transcription_attempts for p in _pages(db_session)) == 1  # spread over pages, none parked


def test_one_bad_page_does_not_pause_everything(db_session, tmp_path, monkeypatch, store):
    project = _make_project_with_ready_pages(db_session, tmp_path, count=4)
    bad = _pages(db_session)[0].id

    class Engine:
        def __init__(self, owner_id=None):
            pass

        def transcribe_one(self, page_input, model=None):
            if page_input.page_id == bad:
                raise CliCallError("claude_cli answered 500")
            return GOOD

    monkeypatch.setattr("app.services.batch_submit.CliEngine", Engine)
    for _ in range(4):
        result = batch_submit.submit_ready_pages_via_cli(db_session, project, max_pages=3)
        assert not result.get("credential_error")

    statuses = {p.id: (p.status, p.transcription_attempts) for p in _pages(db_session)}
    assert statuses.pop(bad) == ("errored", 3)
    assert all(status == "transcribed" for status, _ in statuses.values())


def test_a_busy_database_gets_a_second_try_before_the_answer_is_lost(db_session, tmp_path, monkeypatch, store):
    project = _make_project_with_ready_pages(db_session, tmp_path, count=1)
    calls = _engine(monkeypatch, [GOOD])
    monkeypatch.setattr(batch_submit, "SAVE_RETRY_SECONDS", 0)
    from app.services import transcription_results

    real_attach = transcription_results.attach_transcription
    tries = []

    def attach(*args):
        tries.append(1)
        if len(tries) == 1:
            raise OperationalError("UPDATE", {}, Exception("database is locked"))
        return real_attach(*args)

    monkeypatch.setattr(transcription_results, "attach_transcription", attach)
    result = batch_submit.submit_ready_pages_via_cli(db_session, project, max_pages=1)

    (page,) = _pages(db_session)
    assert len(calls) == 1 and result["done"] == 1
    assert (page.status, page.transcription_attempts) == ("transcribed", 0)
    assert db_session.query(CliCallLog).count() == 1


def test_an_answer_that_cannot_be_saved_counts_as_a_failed_call(db_session, tmp_path, monkeypatch, store):
    project = _make_project_with_ready_pages(db_session, tmp_path, count=1)
    _engine(monkeypatch, [GOOD])
    monkeypatch.setattr(batch_submit, "SAVE_RETRY_SECONDS", 0)

    def attach(*args):
        raise OperationalError("UPDATE", {}, Exception("database is locked"))

    monkeypatch.setattr("app.services.transcription_results.attach_transcription", attach)
    result = batch_submit.submit_ready_pages_via_cli(db_session, project, max_pages=1)

    (page,) = _pages(db_session)
    assert result["done"] == 0
    assert (page.status, page.transcription_attempts) == ("ready", 1)
    assert "saving the answer failed" in page.last_transcription_error
    assert store["cli_failures_in_a_row"] == 1


@pytest.mark.parametrize(
    "raised, expected",
    [
        (httpx.ConnectError("refused"), CliUnreachableError),
        (httpx.ConnectTimeout("slow"), CliUnreachableError),
        (httpx.ReadTimeout("no answer"), CliCallError),
        (httpx.RemoteProtocolError("dropped"), CliCallError),
    ],
)
def test_transcribe_one_says_whether_anything_was_sent(monkeypatch, tmp_path, raised, expected):
    from tests.test_cli_engine import _engine as cli_engine

    engine = cli_engine(monkeypatch, tmp_path)

    def post(*args, **kwargs):
        raise raised

    monkeypatch.setattr("app.services.transcribe.httpx.post", post)
    with pytest.raises(expected):
        engine.transcribe_one(PageInput(page_id="p1", jpeg=b"jpeg-bytes", languages=[]))


def test_transcribe_one_treats_a_claude_cli_500_as_a_failed_call(monkeypatch, tmp_path):
    from types import SimpleNamespace

    from tests.test_cli_engine import _engine as cli_engine

    engine = cli_engine(monkeypatch, tmp_path)
    monkeypatch.setattr(
        "app.services.transcribe.httpx.post", lambda *a, **k: SimpleNamespace(status_code=500, text="Internal Server Error")
    )
    with pytest.raises(CliCallError, match="500"):
        engine.transcribe_one(PageInput(page_id="p1", jpeg=b"jpeg-bytes", languages=[]))
