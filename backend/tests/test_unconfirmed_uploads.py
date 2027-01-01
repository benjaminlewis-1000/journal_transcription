"""Batch API uploads that never got an answer (app/services/
batch_uploads.py, audit #26): written down before they're sent, held
while it's unknown whether they arrived, then settled by asking Anthropic
-- never sent twice on their own. Every engine and client here is a
stand-in: no real Anthropic call is ever made."""
import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import anthropic
import httpx2
import pytest

from app.timeutil import utcnow
from app.config import Settings
from app.models import Batch, Notebook, Page, PageText, Project, Run, Scan
from app.services import batch_collect, batch_submit, batch_uploads, transcribe
from app.services.batch_uploads import (
    CHECK_AFTER,
    GIVE_UP_AFTER,
    RECHECK_EVERY,
    RESEND_AFTER,
    RESENT_NOTE_FOR,
    check_unconfirmed_uploads,
    key_fingerprint,
)
from app.services.setup_check import _check_uploads
from app.services.transcribe import UploadUnconfirmed
from app.worker import worker
from tests.conftest import TEST_CROP, auth_headers, write_test_original
from tests.test_double_fire import GOOD, _at_once, _sessions, settings  # noqa: F401 -- `settings` is a fixture
from tests.test_worker_batch_auto_submit import _make_project_with_ready_pages


class FakeAnthropic:
    """What Anthropic has on record for the key, answering BatchEngine's
    two lookups. Counts how often each is used."""

    def __init__(self):
        self.batches = []
        self.listings = 0
        self.downloads = []
        self.failure = None

    def add(self, api_id, created_at, page_ids, ended=True, archived=False):
        self.batches.append(dict(id=api_id, created_at=created_at, ids=set(page_ids), ended=ended, archived=archived))

    def batches_created_since(self, since):
        self.listings += 1
        if self.failure:
            raise self.failure
        newest_first = sorted(self.batches, key=lambda b: b["created_at"], reverse=True)
        return [
            {"id": b["id"], "created_at": b["created_at"], "ended": b["ended"], "archived": b["archived"], "requests": len(b["ids"])}
            for b in newest_first
            if b["created_at"] >= since
        ]

    def result_ids(self, api_id):
        self.downloads.append(api_id)
        return next(set(b["ids"]) for b in self.batches if b["id"] == api_id)


@pytest.fixture
def anthropic_side(monkeypatch):
    fake = FakeAnthropic()
    monkeypatch.setattr(batch_uploads, "BatchEngine", lambda owner_id=None: fake)
    return fake


class Recorder:
    """An upload Anthropic accepts. Records what was sent."""

    sent: list = []

    def __init__(self, owner_id=None):
        pass

    def submit(self, pages, model):
        Recorder.sent.append(sorted(p.page_id for p in pages))
        return f"api-sent-{len(Recorder.sent)}"


def _engine_that(monkeypatch, does):
    class Engine:
        def __init__(self, owner_id=None):
            pass

        def submit(self, pages, model):
            return does(pages)

    monkeypatch.setattr(batch_submit, "BatchEngine", Engine)


def _no_answer(pages):
    raise UploadUnconfirmed("ReadTimeout: timed out")


def _unanswered(db, monkeypatch, project):
    """Submits the project's ready pages to an upload that gets no answer."""
    _engine_that(monkeypatch, _no_answer)
    with pytest.raises(UploadUnconfirmed):
        batch_submit.submit_ready_pages(db, project, force=True)
    batch = db.query(Batch).filter_by(project_id=project.id, status="sending").order_by(Batch.submitted_at.desc()).first()
    return batch, {run.page_id for run in batch.runs}


def _add_ready_pages(db, tmp_path, project, count, start):
    notebook = db.query(Notebook).filter_by(project_id=project.id).one()
    for i in range(start, start + count):
        img = tmp_path / f"extra{i}.jpg"
        write_test_original(img)
        scan = Scan(notebook_id=notebook.id, filename=f"extra{i}.jpg", source_ref=str(img), file_hash=f"x{i}", human_reviewed=True)
        db.add(scan)
        db.flush()
        db.add(Page(scan_id=scan.id, notebook_id=notebook.id, seq=i, side="single", crop=TEST_CROP, status="ready"))
    db.commit()


def _later(batch, minutes=31):
    return batch.submitted_at + timedelta(minutes=minutes)


def _statuses(db, page_ids):
    return {db.get(Page, pid, populate_existing=True).status for pid in page_ids}


# --- sending: written down first ------------------------------------------


def test_an_upload_is_written_down_and_its_pages_held_before_it_is_sent(db_session, tmp_path, monkeypatch, settings):
    project = _make_project_with_ready_pages(db_session, tmp_path, count=2)
    Session = _sessions(db_session)
    seen_while_sending = {}

    def look(pages):
        other = Session()  # another connection: only what's committed
        seen_while_sending["batch"] = other.query(Batch.status, Batch.api_batch_id).one()
        seen_while_sending["pages"] = {p.status for p in other.query(Page).all()}
        other.close()
        return "api-1"

    _engine_that(monkeypatch, look)
    result = batch_submit.submit_ready_pages(db_session, project, force=True)

    assert seen_while_sending == {"batch": ("sending", None), "pages": {"submitted"}}
    batch = db_session.get(Batch, result["batches"][0])
    assert (batch.status, batch.api_batch_id, batch.error) == ("submitted", "api-1", None)


def test_no_answer_holds_the_pages_and_nothing_sends_them_again(db_session, tmp_path, monkeypatch, settings):
    project = _make_project_with_ready_pages(db_session, tmp_path, count=2)

    _engine_that(monkeypatch, _no_answer)
    with pytest.raises(UploadUnconfirmed, match="held, not sent again"):
        batch_submit.submit_ready_pages(db_session, project, force=True)

    batch = db_session.query(Batch).one()
    assert batch.status == "sending" and "timed out" in batch.error
    page_ids = {run.page_id for run in batch.runs}
    assert len(page_ids) == 2 and _statuses(db_session, page_ids) == {"submitted"}
    Recorder.sent = []
    monkeypatch.setattr(batch_submit, "BatchEngine", Recorder)
    batch_submit.submit_ready_pages(db_session, project, force=True)  # the next tick
    assert Recorder.sent == []


def test_an_upload_anthropic_refused_puts_the_pages_back(db_session, tmp_path, monkeypatch, settings):
    project = _make_project_with_ready_pages(db_session, tmp_path, count=2)

    def refuse(pages):
        raise RuntimeError("400: invalid request")

    _engine_that(monkeypatch, refuse)
    with pytest.raises(RuntimeError, match="invalid request"):
        batch_submit.submit_ready_pages(db_session, project, force=True)

    batch = db_session.query(Batch).one()
    assert batch.status == "not_sent"
    assert db_session.query(Run).count() == 0
    assert {p.status for p in db_session.query(Page).all()} == {"ready"}


def test_a_crash_mid_upload_leaves_it_written_down(db_session, tmp_path, monkeypatch, settings):
    project = _make_project_with_ready_pages(db_session, tmp_path, count=2)

    def crash(pages):
        raise KeyboardInterrupt  # the process being stopped, as a restart does

    _engine_that(monkeypatch, crash)
    with pytest.raises(KeyboardInterrupt):
        batch_submit.submit_ready_pages(db_session, project, force=True)

    other = _sessions(db_session)()
    assert other.query(Batch.status).one() == ("sending",)
    assert {p.status for p in other.query(Page).all()} == {"submitted"}
    other.close()


def test_the_submit_button_says_the_pages_are_held(client, db_session, tmp_path, monkeypatch, settings):
    project = _make_project_with_ready_pages(db_session, tmp_path, count=2)
    project.credential_owner_id = None
    db_session.commit()
    _engine_that(monkeypatch, _no_answer)

    resp = client.post(f"/projects/{project.id}/batches/submit?force=true", headers=auth_headers("root", "journal-admins"))

    assert resp.status_code == 502
    assert "held, not sent again" in resp.json()["detail"]


# --- BatchEngine: telling "no" apart from "don't know" ----------------------


def _engine_with(monkeypatch, client):
    monkeypatch.setattr(transcribe.anthropic, "Anthropic", lambda **kwargs: client)
    monkeypatch.setattr(transcribe, "get_settings", lambda user_id=None: Settings(anthropic_api_key="test"))
    monkeypatch.setattr(transcribe, "_build_request", lambda page, model: {"custom_id": page.page_id})
    return transcribe.BatchEngine()


class FakeClient:
    def __init__(self, create=None, listing=(), results=()):
        self._create, self._listing, self._results = create, listing, results

    def with_options(self, **options):
        return self

    @property
    def messages(self):
        return self

    @property
    def batches(self):
        return self

    def create(self, requests):
        return self._create()

    def list(self, limit):
        return iter(self._listing)

    def results(self, api_id):
        return iter(self._results)


_REQUEST = httpx2.Request("POST", "https://api.anthropic.com/v1/messages/batches")


def _status(code):
    return anthropic.APIStatusError(f"status {code}", response=httpx2.Response(code, request=_REQUEST), body=None)


@pytest.mark.parametrize(
    "error, unconfirmed",
    [
        (_status(400), False),  # Anthropic said no: nothing was created
        (_status(401), False),
        (_status(413), False),
        (_status(429), False),
        (_status(408), True),  # Anthropic's own timeout: may have been created
        (_status(500), True),
        (_status(529), True),
        (anthropic.APITimeoutError(request=_REQUEST), True),
        (anthropic.APIConnectionError(request=_REQUEST), True),
        (ValueError("the answer couldn't be read"), True),
    ],
)
def test_the_engine_says_when_an_uploads_outcome_isnt_known(monkeypatch, error, unconfirmed):
    def fail():
        raise error

    engine = _engine_with(monkeypatch, FakeClient(create=fail))
    page = transcribe.PageInput(page_id="p1", jpeg=b"x", languages=[])

    with pytest.raises(UploadUnconfirmed if unconfirmed else type(error)) as raised:
        engine.submit([page], "m")
    assert isinstance(raised.value, UploadUnconfirmed) == unconfirmed


def test_failing_to_build_the_requests_is_never_unconfirmed(monkeypatch):
    engine = _engine_with(monkeypatch, FakeClient(create=lambda: pytest.fail("must not be sent")))

    def broken(page, model):
        raise OSError("picture unreadable")

    monkeypatch.setattr(transcribe, "_build_request", broken)
    with pytest.raises(OSError):
        engine.submit([transcribe.PageInput(page_id="p1", jpeg=b"x", languages=[])], "m")


def _listed(api_id, created, requests=(1, 0, 0, 0, 0), status="ended", archived=None):
    processing, succeeded, errored, canceled, expired = requests
    counts = SimpleNamespace(processing=processing, succeeded=succeeded, errored=errored, canceled=canceled, expired=expired)
    return SimpleNamespace(id=api_id, created_at=created, request_counts=counts, processing_status=status, archived_at=archived)


def test_the_listing_stops_at_the_first_batch_older_than_asked(monkeypatch):
    since = datetime(2026, 12, 22, 12, 0)

    def newest_first():
        yield _listed("b3", datetime(2026, 12, 22, 14, 30, tzinfo=timezone(timedelta(hours=2))), requests=(3, 0, 0, 0, 0), status="in_progress")
        yield _listed("b2", datetime(2026, 12, 22, 12, 5, tzinfo=timezone.utc), requests=(0, 2, 1, 1, 1), archived=datetime(2026, 12, 23, tzinfo=timezone.utc))
        yield _listed("b1", datetime(2026, 12, 22, 11, 59, tzinfo=timezone.utc))
        raise AssertionError("read past the time asked for")

    engine = _engine_with(monkeypatch, FakeClient(listing=newest_first()))

    assert engine.batches_created_since(since) == [
        {"id": "b3", "created_at": datetime(2026, 12, 22, 12, 30), "ended": False, "archived": False, "requests": 3},
        {"id": "b2", "created_at": datetime(2026, 12, 22, 12, 5), "ended": True, "archived": True, "requests": 5},
    ]


def test_result_ids_are_the_page_ids_in_the_results(monkeypatch):
    engine = _engine_with(monkeypatch, FakeClient(results=[SimpleNamespace(custom_id="p2"), SimpleNamespace(custom_id="p1")]))

    assert engine.result_ids("b1") == {"p1", "p2"}


# --- checking with Anthropic -------------------------------------------------


def test_it_isnt_checked_while_the_upload_could_still_be_under_way(db_session, tmp_path, monkeypatch, settings, anthropic_side):
    batch, _ = _unanswered(db_session, monkeypatch, _make_project_with_ready_pages(db_session, tmp_path, count=2))

    check_unconfirmed_uploads(db_session, now=_later(batch, minutes=29))

    assert anthropic_side.listings == 0 and batch.status == "sending"


def test_an_upload_that_never_arrived_is_sent_again(db_session, tmp_path, monkeypatch, settings, anthropic_side):
    project = _make_project_with_ready_pages(db_session, tmp_path, count=2)
    batch, ours = _unanswered(db_session, monkeypatch, project)

    check_unconfirmed_uploads(db_session, now=_later(batch))

    db_session.refresh(batch)
    assert batch.status == "not_sent" and "never reached Anthropic" in batch.error
    assert _statuses(db_session, ours) == {"ready"}
    assert db_session.query(Run).filter_by(batch_id=batch.id).count() == 0
    Recorder.sent = []
    monkeypatch.setattr(batch_submit, "BatchEngine", Recorder)
    batch_submit.submit_ready_pages(db_session, project, force=True)
    assert Recorder.sent == [sorted(ours)]  # sent once more, normally
    assert _check_uploads(db_session, [project]) == []


def test_an_upload_that_arrived_after_all_is_collected_not_sent_again(db_session, tmp_path, monkeypatch, settings, anthropic_side):
    project = _make_project_with_ready_pages(db_session, tmp_path, count=2)
    batch, ours = _unanswered(db_session, monkeypatch, project)
    anthropic_side.add("api-ours", batch.submitted_at + timedelta(minutes=9), ours)

    class Collect:
        def __init__(self, owner_id=None):
            pass

        def poll(self, api_id):
            return "ended"

        def collect(self, api_id):
            assert api_id == "api-ours"
            return [
                {"custom_id": pid, "status": "succeeded", "transcription": GOOD, "tokens_in": 1, "tokens_out": 1, "tokens_cache_write": 0, "tokens_cache_read": 0}
                for pid in ours
            ]

    monkeypatch.setattr(batch_collect, "BatchEngine", Collect)
    check_unconfirmed_uploads(db_session, now=_later(batch))
    worker.poll_batches(db_session)

    db_session.refresh(batch)
    assert (batch.status, batch.api_batch_id) == ("collected", "api-ours")
    assert db_session.query(PageText).count() == 2
    assert "submitted" not in _statuses(db_session, ours)


def test_other_batches_from_that_time_are_not_taken_for_it(db_session, tmp_path, monkeypatch, settings, anthropic_side):
    project = _make_project_with_ready_pages(db_session, tmp_path, count=2)
    batch, ours = _unanswered(db_session, monkeypatch, project)
    at = batch.submitted_at
    # Already this app's own: even with these pages, it isn't this upload.
    db_session.add(Batch(project_id=project.id, api_batch_id="api-recorded", model="m", status="collected"))
    db_session.commit()
    anthropic_side.add("api-recorded", at + timedelta(minutes=1), ours)
    anthropic_side.add("api-three", at + timedelta(minutes=2), ["a", "b", "c"])  # a different number of pages
    anthropic_side.add("api-two-others", at + timedelta(minutes=3), ["a", "b"])  # same number, other pages
    anthropic_side.add("api-too-late", at + timedelta(hours=2), ours)  # made after this upload could have arrived
    anthropic_side.add("api-too-early", at - timedelta(hours=1), ours)  # made before it started

    check_unconfirmed_uploads(db_session, now=_later(batch, minutes=150))

    db_session.refresh(batch)
    assert batch.status == "not_sent"
    assert anthropic_side.downloads == ["api-two-others"]  # only the one that could have been it was read


def test_it_waits_for_a_batch_that_may_be_it_and_reads_each_only_once(db_session, tmp_path, monkeypatch, settings, anthropic_side):
    project = _make_project_with_ready_pages(db_session, tmp_path, count=2)
    batch, ours = _unanswered(db_session, monkeypatch, project)
    # Newer than ours, so it's listed first both times.
    anthropic_side.add("api-others", batch.submitted_at + timedelta(minutes=3), ["a", "b"])
    anthropic_side.add("api-ours", batch.submitted_at + timedelta(minutes=2), ours, ended=False)

    check_unconfirmed_uploads(db_session, now=_later(batch))
    db_session.refresh(batch)
    assert batch.status == "sending" and "once they finish" in batch.error
    assert _statuses(db_session, ours) == {"submitted"}
    assert "Checking whether 2 pages" in _check_uploads(db_session, [project])[0].title

    anthropic_side.batches[1]["ended"] = True
    check_unconfirmed_uploads(db_session, now=_later(batch, minutes=90))

    db_session.refresh(batch)
    assert (batch.status, batch.api_batch_id) == ("submitted", "api-ours")
    assert anthropic_side.downloads == ["api-others", "api-ours"]  # "api-others" wasn't read twice


def test_two_uploads_from_the_same_minutes_each_find_their_own(db_session, tmp_path, monkeypatch, settings, anthropic_side):
    project = _make_project_with_ready_pages(db_session, tmp_path, count=2)
    first, first_pages = _unanswered(db_session, monkeypatch, project)
    _add_ready_pages(db_session, tmp_path, project, count=2, start=2)
    second, second_pages = _unanswered(db_session, monkeypatch, project)
    anthropic_side.add("api-second", first.submitted_at + timedelta(minutes=2), second_pages)
    anthropic_side.add("api-first", first.submitted_at + timedelta(minutes=1), first_pages)

    check_unconfirmed_uploads(db_session, now=_later(second))

    db_session.refresh(first)
    db_session.refresh(second)
    assert (first.api_batch_id, second.api_batch_id) == ("api-first", "api-second")


def test_when_a_batch_that_may_be_it_cant_be_read_the_admin_decides(client, db_session, tmp_path, monkeypatch, settings, anthropic_side):
    project = _make_project_with_ready_pages(db_session, tmp_path, count=2)
    project.credential_owner_id = None
    db_session.commit()
    batch, ours = _unanswered(db_session, monkeypatch, project)
    anthropic_side.add("api-gone", batch.submitted_at + timedelta(minutes=3), ["x", "y"], archived=True)

    check_unconfirmed_uploads(db_session, now=_later(batch))

    db_session.refresh(batch)
    assert batch.status == "unconfirmed" and "no longer available" in batch.error
    assert _statuses(db_session, ours) == {"submitted"}  # still held: not sent twice on its own
    [issue] = _check_uploads(db_session, [project])
    assert issue.severity == "error" and "Can't tell whether 2 pages" in issue.title
    assert issue.action["label"] == "Send them again" and "paying for them twice" in issue.action["confirm"]

    headers = auth_headers("root", "journal-admins")
    resp = client.post(issue.action["post"], headers=headers)
    assert resp.status_code == 200 and resp.json() == {"pages": 2}
    assert _statuses(db_session, ours) == {"ready"}
    assert _check_uploads(db_session, [project]) == []
    assert client.post(issue.action["post"], headers=headers).status_code == 409  # a second click


def test_send_them_again_only_works_from_its_own_project(client, db_session, tmp_path, monkeypatch, settings, anthropic_side):
    project = _make_project_with_ready_pages(db_session, tmp_path, count=2)
    batch, _ = _unanswered(db_session, monkeypatch, project)
    other = Project(name="other", source_type="local", source_path_or_folder_id="/x")
    db_session.add(other)
    db_session.commit()

    resp = client.post(f"/projects/{other.id}/batches/{batch.id}/resend", headers=auth_headers("root", "journal-admins"))

    assert resp.status_code == 404


def test_send_them_again_twice_at_once_sends_once(db_session, tmp_path, monkeypatch, settings, anthropic_side):
    project = _make_project_with_ready_pages(db_session, tmp_path, count=2)
    batch, _ = _unanswered(db_session, monkeypatch, project)
    batch.status = "unconfirmed"
    db_session.commit()
    Session = _sessions(db_session)
    batch_id = batch.id  # read here, not in the threads (see _at_once)
    answers = []

    def click():
        db = Session()
        try:
            answers.append(batch_uploads.resend_unconfirmed(db, db.get(Batch, batch_id)))
        finally:
            db.close()

    assert _at_once(click, click) == [None, None]
    assert sorted(answers, key=str) == [2, None]


def test_failed_checks_keep_trying_then_hand_it_to_the_admin(db_session, tmp_path, monkeypatch, settings, anthropic_side):
    project = _make_project_with_ready_pages(db_session, tmp_path, count=2)
    batch, ours = _unanswered(db_session, monkeypatch, project)
    anthropic_side.failure = RuntimeError("401: invalid x-api-key")

    check_unconfirmed_uploads(db_session, now=_later(batch))
    db_session.refresh(batch)
    assert batch.status == "sending" and "invalid x-api-key" in batch.error
    assert "invalid x-api-key" in _check_uploads(db_session, [project])[0].detail

    check_unconfirmed_uploads(db_session, now=batch.submitted_at + GIVE_UP_AFTER + timedelta(minutes=1))
    db_session.refresh(batch)
    assert batch.status == "unconfirmed" and "Every check with Anthropic failed" in batch.error
    assert _statuses(db_session, ours) == {"submitted"}


def test_a_batch_that_may_be_it_and_never_finishes_is_handed_to_the_admin(db_session, tmp_path, monkeypatch, settings, anthropic_side):
    project = _make_project_with_ready_pages(db_session, tmp_path, count=2)
    batch, ours = _unanswered(db_session, monkeypatch, project)
    anthropic_side.add("api-stuck", batch.submitted_at + timedelta(minutes=1), ["p", "q"], ended=False)

    check_unconfirmed_uploads(db_session, now=batch.submitted_at + GIVE_UP_AFTER + timedelta(minutes=1))

    db_session.refresh(batch)
    assert batch.status == "unconfirmed" and "haven't finished" in batch.error


def test_an_answer_that_comes_after_it_was_settled_changes_nothing(db_session, tmp_path, monkeypatch, settings, anthropic_side):
    project = _make_project_with_ready_pages(db_session, tmp_path, count=2)
    batch, ours = _unanswered(db_session, monkeypatch, project)
    check_unconfirmed_uploads(db_session, now=_later(batch))  # never arrived: pages back to ready

    assert batch_uploads.confirm_upload(db_session, batch, "api-late") is False

    db_session.refresh(batch)
    assert (batch.status, batch.api_batch_id) == ("not_sent", None)


# --- unconfirmed: checked again every hour, sent again after 29 days --------


def _unconfirmed(db, monkeypatch, project, anthropic_side):
    """An upload there's no telling about: every check failed for a day.
    Anthropic answers again from then on."""
    batch, ours = _unanswered(db, monkeypatch, project)
    anthropic_side.failure = RuntimeError("503: overloaded")
    at = batch.submitted_at + GIVE_UP_AFTER + timedelta(minutes=1)
    check_unconfirmed_uploads(db, now=at)
    db.refresh(batch)
    assert batch.status == "unconfirmed"
    anthropic_side.failure = None
    return batch, ours, at


def test_an_unconfirmed_upload_is_checked_again_every_hour_and_collected_once_found(db_session, tmp_path, monkeypatch, settings, anthropic_side):
    project = _make_project_with_ready_pages(db_session, tmp_path, count=2)
    batch, ours, at = _unconfirmed(db_session, monkeypatch, project, anthropic_side)
    anthropic_side.add("api-ours", batch.submitted_at + timedelta(minutes=4), ours)
    listed = anthropic_side.listings

    check_unconfirmed_uploads(db_session, now=at + RECHECK_EVERY - timedelta(minutes=1))
    db_session.refresh(batch)
    assert anthropic_side.listings == listed and batch.status == "unconfirmed"  # not an hour yet

    check_unconfirmed_uploads(db_session, now=at + RECHECK_EVERY)
    db_session.refresh(batch)
    assert (batch.status, batch.api_batch_id, batch.error) == ("submitted", "api-ours", None)
    assert _statuses(db_session, ours) == {"submitted"}  # held for collecting, not sent again
    assert _check_uploads(db_session, [project]) == []


def test_an_unconfirmed_upload_found_never_to_have_arrived_is_sent_again(db_session, tmp_path, monkeypatch, settings, anthropic_side):
    project = _make_project_with_ready_pages(db_session, tmp_path, count=2)
    batch, ours, at = _unconfirmed(db_session, monkeypatch, project, anthropic_side)

    check_unconfirmed_uploads(db_session, now=at + RECHECK_EVERY)

    db_session.refresh(batch)
    assert batch.status == "not_sent" and "never reached Anthropic" in batch.error
    assert _statuses(db_session, ours) == {"ready"}
    assert _check_uploads(db_session, [project]) == []


def test_an_unconfirmed_upload_still_unclear_stays_held_and_says_why(db_session, tmp_path, monkeypatch, settings, anthropic_side):
    project = _make_project_with_ready_pages(db_session, tmp_path, count=2)
    batch, ours, at = _unconfirmed(db_session, monkeypatch, project, anthropic_side)
    anthropic_side.add("api-gone", batch.submitted_at + timedelta(minutes=3), ["x", "y"], archived=True)

    check_unconfirmed_uploads(db_session, now=at + RECHECK_EVERY)
    db_session.refresh(batch)
    assert batch.status == "unconfirmed" and "no longer available" in batch.error
    assert _statuses(db_session, ours) == {"submitted"}
    assert "no longer available" in _check_uploads(db_session, [project])[0].detail

    anthropic_side.failure = RuntimeError("401: invalid x-api-key")
    check_unconfirmed_uploads(db_session, now=at + 2 * RECHECK_EVERY)
    db_session.refresh(batch)
    assert batch.status == "unconfirmed" and "The last check with Anthropic failed" in batch.error
    assert _statuses(db_session, ours) == {"submitted"}

    listed = anthropic_side.listings
    check_unconfirmed_uploads(db_session, now=at + 2 * RECHECK_EVERY + timedelta(minutes=5))
    assert anthropic_side.listings == listed  # a failed check waits the hour too


def test_after_29_days_the_pages_are_sent_again_by_themselves(db_session, tmp_path, monkeypatch, settings, anthropic_side):
    project = _make_project_with_ready_pages(db_session, tmp_path, count=2)
    batch, ours, _ = _unconfirmed(db_session, monkeypatch, project, anthropic_side)
    anthropic_side.add("api-gone", batch.submitted_at + timedelta(minutes=3), ["x", "y"], archived=True)

    check_unconfirmed_uploads(db_session, now=batch.submitted_at + RESEND_AFTER - timedelta(minutes=1))
    db_session.refresh(batch)
    assert batch.status == "unconfirmed"  # a minute short of it: still held

    resent_at = batch.submitted_at + RESEND_AFTER + RECHECK_EVERY  # a check is due as well
    listed = anthropic_side.listings
    check_unconfirmed_uploads(db_session, now=resent_at)

    db_session.refresh(batch)
    assert batch.status == "not_sent" and "29 days" in batch.error
    assert anthropic_side.listings == listed  # nothing left to check by then
    assert _statuses(db_session, ours) == {"ready"}
    assert db_session.query(Run).filter_by(batch_id=batch.id).count() == 0
    [issue] = _check_uploads(db_session, [project], now=resent_at + RESENT_NOTE_FOR - timedelta(minutes=1))
    assert issue.severity == "warning" and issue.action is None
    assert "2 pages" in issue.title and "sent again after 29 days" in issue.title
    assert "paid for twice" in issue.detail
    assert _check_uploads(db_session, [project], now=resent_at + RESENT_NOTE_FOR) == []

    Recorder.sent = []
    monkeypatch.setattr(batch_submit, "BatchEngine", Recorder)
    batch_submit.submit_ready_pages(db_session, project, force=True)
    assert Recorder.sent == [sorted(ours)]  # sent the usual way, once


def test_the_banner_says_when_it_will_send_them_by_itself(db_session, tmp_path, monkeypatch, settings, anthropic_side):
    project = _make_project_with_ready_pages(db_session, tmp_path, count=2)
    batch, _, _ = _unconfirmed(db_session, monkeypatch, project, anthropic_side)

    [issue] = _check_uploads(db_session, [project])

    assert f"by {batch.submitted_at + RESEND_AFTER:%Y-%m-%d}" in " ".join(issue.steps)


def test_sending_again_by_itself_and_by_hand_at_once_sends_once(db_session, tmp_path, monkeypatch, settings, anthropic_side):
    project = _make_project_with_ready_pages(db_session, tmp_path, count=2)
    batch, ours, _ = _unconfirmed(db_session, monkeypatch, project, anthropic_side)
    Session = _sessions(db_session)
    batch_id, resend_at = batch.id, batch.submitted_at + RESEND_AFTER  # read here, not in the threads (see _at_once)
    clicked = []

    def worker_check():
        db = Session()
        try:
            check_unconfirmed_uploads(db, now=resend_at)
        finally:
            db.close()

    def click():
        db = Session()
        try:
            clicked.append(batch_uploads.resend_unconfirmed(db, db.get(Batch, batch_id)))
        finally:
            db.close()

    assert _at_once(worker_check, click) == [None, None]

    db_session.refresh(batch)
    by_hand = clicked == [2]
    assert clicked in ([2], [None])
    assert batch.status == "not_sent" and ("by hand" in batch.error) == by_hand
    assert (batch_uploads.resent_by_itself(batch) is None) == by_hand
    assert _statuses(db_session, ours) == {"ready"}


# --- the API key changing ------------------------------------------------------


def _new_key(monkeypatch, key="test-key-new"):
    monkeypatch.setattr(batch_uploads, "get_settings", lambda user_id=None: Settings(anthropic_api_key=key))


def test_the_upload_notes_its_key_without_keeping_it(db_session, tmp_path, monkeypatch, settings, anthropic_side):
    _new_key(monkeypatch, "test-key-SECRET")
    batch, _ = _unanswered(db_session, monkeypatch, _make_project_with_ready_pages(db_session, tmp_path, count=2))

    assert batch.settings["key"] == key_fingerprint(None)
    assert "SECRET" not in json.dumps(batch.settings)


def test_a_new_key_that_doesnt_see_the_upload_doesnt_mean_it_never_arrived(db_session, tmp_path, monkeypatch, settings, anthropic_side):
    project = _make_project_with_ready_pages(db_session, tmp_path, count=2)
    batch, ours = _unanswered(db_session, monkeypatch, project)
    _new_key(monkeypatch)  # perhaps for another workspace, which can't see this one's batches

    check_unconfirmed_uploads(db_session, now=_later(batch))
    db_session.refresh(batch)
    assert batch.status == "unconfirmed" and "key has changed" in batch.error
    assert _statuses(db_session, ours) == {"submitted"}

    # It's the same workspace after all, and the batch is there: found and collected.
    anthropic_side.add("api-ours", batch.submitted_at + timedelta(minutes=2), ours)
    check_unconfirmed_uploads(db_session, now=_later(batch) + RECHECK_EVERY)
    db_session.refresh(batch)
    assert (batch.status, batch.api_batch_id) == ("submitted", "api-ours")


def test_an_upload_with_no_key_noted_isnt_taken_for_never_arrived(db_session, tmp_path, monkeypatch, settings, anthropic_side):
    project = _make_project_with_ready_pages(db_session, tmp_path, count=2)
    batch, ours = _unanswered(db_session, monkeypatch, project)
    batch.settings = {}  # recorded before keys were noted
    db_session.commit()

    check_unconfirmed_uploads(db_session, now=_later(batch))

    db_session.refresh(batch)
    assert batch.status == "unconfirmed" and _statuses(db_session, ours) == {"submitted"}


# --- the banner --------------------------------------------------------------


def test_the_banner_is_quiet_while_an_upload_is_simply_under_way(db_session, tmp_path, monkeypatch, settings):
    project = _make_project_with_ready_pages(db_session, tmp_path, count=2)
    db_session.add(Batch(project_id=project.id, model="m", status="sending", submitted_at=utcnow()))
    db_session.commit()

    assert _check_uploads(db_session, [project]) == []


def test_the_banner_says_at_once_when_an_upload_got_no_answer(db_session, tmp_path, monkeypatch, settings):
    project = _make_project_with_ready_pages(db_session, tmp_path, count=2)
    _unanswered(db_session, monkeypatch, project)

    [issue] = _check_uploads(db_session, [project])

    assert issue.severity == "warning" and issue.action is None
    assert "timed out" in issue.detail and "held, not sent again" in issue.detail


def test_the_worker_checks_uploads_before_it_collects(monkeypatch):
    calls = []
    for name in ("run_originals_check", "run_auto_discovery", "check_unconfirmed_uploads", "poll_batches", "run_cli_credential_heartbeat", "run_batch_auto_submit", "run_vision_ocr_pending"):
        monkeypatch.setattr(worker, name, lambda db, name=name: calls.append(name))
    monkeypatch.setattr(worker, "SessionLocal", lambda: SimpleNamespace(close=lambda: None))
    monkeypatch.setattr(worker, "_record_heartbeat", lambda: None)

    worker.tick()

    assert calls.index("check_unconfirmed_uploads") == calls.index("poll_batches") - 1


def test_check_after_outlasts_the_upload_timeout():
    assert CHECK_AFTER > timedelta(seconds=transcribe.BatchEngine.SUBMIT_TIMEOUT_SECONDS) * 2


def test_it_waits_until_anthropic_would_have_deleted_the_results():
    assert RESEND_AFTER >= timedelta(days=29) + CHECK_AFTER
