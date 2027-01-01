"""Audit 2026-12-15 #26: things a double-click (or a second tab, or the
worker's own tick) could do twice, and making sure nothing hangs for good
or fails quietly. Every engine here is a stand-in -- no real Anthropic,
Vision or claude -p call is ever made."""
import json
import threading
import time
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy.orm import sessionmaker

from app.timeutil import utcnow
from app.config import Settings
from app.models import Batch, DateMarker, IngestRun, Notebook, Page, PageText, Project, Run, Scan, Span
from app.services import batch_collect, batch_submit
from app.services.batch_submit import SubmitBusy
from tests.conftest import TEST_CROP, auth_headers, local_scans_folder
from tests.test_worker_batch_auto_submit import _make_project_with_ready_pages

GOOD = {"lines": [{"n": 1, "text": "ok", "new_paragraph": True}], "uncertain": []}


@pytest.fixture
def settings(monkeypatch):
    def make(**extra):
        values = dict(transcription_enabled=True, batch_min_pages=1, journal_default_engine="batch")
        values.update(extra)
        fake = lambda user_id=None: Settings(**values)  # noqa: E731
        for where in ("app.services.batch_submit.get_settings", "app.services.transcribe.get_settings", "app.services.batch_uploads.get_settings", "app.config.get_settings", "app.routers.batches.get_settings"):
            monkeypatch.setattr(where, fake)
        monkeypatch.setattr("app.config.write_overrides", lambda *a, **k: None)

    make()
    return make


def _sessions(db):
    return sessionmaker(bind=db.get_bind(), autoflush=False)


def _at_once(*actions):
    """Runs the actions in parallel threads; returns what each raised (or None).
    The actions mustn't read anything through the test's own session, its
    objects included: after a commit, reading even `project.id` queries the
    database through that session, and a session used by two threads at
    once fails at random (seen on Python 3.12: IndexError,
    ObjectDeletedError). Read the ids they need before starting them."""
    raised = [None] * len(actions)

    def run(i, action):
        try:
            action()
        except Exception as exc:  # noqa: BLE001 -- reported back to the test
            raised[i] = exc

    threads = [threading.Thread(target=run, args=(i, a)) for i, a in enumerate(actions)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    return raised


class SlowBatchEngine:
    """Anthropic taking a moment to accept a batch. Records what was sent."""

    sent: list = []

    def __init__(self, owner_id=None):
        pass

    def submit(self, pages, model):
        SlowBatchEngine.sent.append(sorted(p.page_id for p in pages))
        time.sleep(0.4)
        return f"api-{len(SlowBatchEngine.sent)}"


class SlowCli:
    calls: list = []

    def __init__(self, owner_id=None):
        pass

    def transcribe_one(self, page_input, model=None):
        SlowCli.calls.append(page_input.page_id)
        time.sleep(0.2)
        return GOOD


# --- one submission at a time ----------------------------------------------


def test_two_batch_api_submits_at_once_send_each_page_once(db_session, tmp_path, monkeypatch, settings):
    project = _make_project_with_ready_pages(db_session, tmp_path, count=4)
    SlowBatchEngine.sent = []
    monkeypatch.setattr(batch_submit, "BatchEngine", SlowBatchEngine)
    Session = _sessions(db_session)
    project_id = project.id  # read here, not in the threads (see _at_once)

    def click():
        db = Session()
        try:
            batch_submit.submit_ready_pages(db, db.get(Project, project_id), force=True)
        finally:
            db.close()

    raised = _at_once(click, click)

    assert len(SlowBatchEngine.sent) == 1 and len(SlowBatchEngine.sent[0]) == 4  # before: two batches of the same 4
    assert db_session.query(Batch).count() == 1
    assert sorted(type(e).__name__ for e in raised if e) == ["SubmitBusy"]


def test_two_claude_submits_at_once_transcribe_each_page_once(db_session, tmp_path, monkeypatch, settings):
    settings(journal_default_engine="cli")
    project = _make_project_with_ready_pages(db_session, tmp_path, count=3)
    SlowCli.calls = []
    monkeypatch.setattr(batch_submit, "CliEngine", SlowCli)
    Session = _sessions(db_session)
    project_id = project.id  # read here, not in the threads (see _at_once)

    def click():
        db = Session()
        try:
            batch_submit.submit_ready_pages_via_cli(db, db.get(Project, project_id))
        finally:
            db.close()

    _at_once(click, click)

    assert sorted(SlowCli.calls) == sorted(p.id for p in db_session.query(Page).all())  # before: 6 calls for 3 pages
    assert db_session.query(Run).filter_by(engine="cli").count() == 3


def test_a_submit_that_waited_looks_again_before_sending(db_session, tmp_path, monkeypatch, settings):
    # B looks (4 ready), then A runs start to finish and sends them, then B
    # gets the mark: B must look again, not send what it saw earlier.
    project = _make_project_with_ready_pages(db_session, tmp_path, count=4)
    SlowBatchEngine.sent = []
    monkeypatch.setattr(batch_submit, "BatchEngine", SlowBatchEngine)
    real_gather = batch_submit._gather_submittable_pages
    other = _sessions(db_session)()
    looks = []

    def gather(db, *args, **kwargs):
        found = real_gather(db, *args, **kwargs)
        looks.append(len(found[0]))
        if len(looks) == 1:  # right after B's first look, A does the whole thing
            monkeypatch.setattr(batch_submit, "_gather_submittable_pages", real_gather)
            batch_submit.submit_ready_pages(other, other.get(Project, project.id), force=True)
            monkeypatch.setattr(batch_submit, "_gather_submittable_pages", gather)
        return found

    monkeypatch.setattr(batch_submit, "_gather_submittable_pages", gather)
    result = batch_submit.submit_ready_pages(db_session, project, force=True)

    assert len(SlowBatchEngine.sent) == 1  # A's batch only
    assert result["batches"] == [] and looks == [4, 0]
    other.close()


def test_a_submission_still_running_refuses_another(db_session, tmp_path, monkeypatch, settings):
    project = _make_project_with_ready_pages(db_session, tmp_path, count=2)
    project.submit_lease_token, project.submit_lease_until = "someone-else", utcnow() + timedelta(minutes=5)
    db_session.commit()
    SlowBatchEngine.sent = []
    monkeypatch.setattr(batch_submit, "BatchEngine", SlowBatchEngine)

    with pytest.raises(SubmitBusy, match="already running"):
        batch_submit.submit_ready_pages(db_session, project, force=True)
    assert SlowBatchEngine.sent == []


def test_a_crashed_submission_frees_itself_and_is_reported(db_session, tmp_path, monkeypatch, settings):
    # The server died mid-submit: its mark was never cleared, only ran out.
    project = _make_project_with_ready_pages(db_session, tmp_path, count=2)
    project.submit_lease_token, project.submit_lease_until = "died", utcnow() - timedelta(minutes=1)
    db_session.commit()
    SlowBatchEngine.sent = []
    monkeypatch.setattr(batch_submit, "BatchEngine", SlowBatchEngine)

    batch_submit.submit_ready_pages(db_session, project, force=True)

    db_session.refresh(project)
    assert len(SlowBatchEngine.sent) == 1  # taken over and sent
    assert project.submit_interrupted_at is not None  # and said so (admin banner)
    assert (project.submit_lease_token, project.submit_lease_until) == (None, None)  # released at the end


def test_a_submission_that_stalled_past_its_mark_stops_instead_of_carrying_on(db_session, tmp_path, monkeypatch, settings):
    settings(journal_default_engine="cli")
    project = _make_project_with_ready_pages(db_session, tmp_path, count=3)
    calls = []
    other = _sessions(db_session)()

    class StallsThenWakes:
        def __init__(self, owner_id=None):
            pass

        def transcribe_one(self, page_input, model=None):
            calls.append(page_input.page_id)
            # While this one was "stuck", its mark ran out and another took over.
            taker = other.get(Project, project.id)
            taker.submit_lease_token, taker.submit_lease_until = "new-owner", utcnow() + timedelta(minutes=5)
            other.commit()
            return GOOD

    monkeypatch.setattr(batch_submit, "CliEngine", StallsThenWakes)

    result = batch_submit.submit_ready_pages_via_cli(db_session, project)

    assert len(calls) == 1 and result["taken_over"]
    db_session.refresh(project)
    assert project.submit_lease_token == "new-owner"  # left to its new owner
    other.close()


def test_the_mark_is_cleared_even_when_a_submit_fails(db_session, tmp_path, monkeypatch, settings):
    project = _make_project_with_ready_pages(db_session, tmp_path, count=2)

    class Fails:
        def __init__(self, owner_id=None):
            pass

        def submit(self, pages, model):
            raise RuntimeError("Anthropic said no")

    monkeypatch.setattr(batch_submit, "BatchEngine", Fails)
    with pytest.raises(RuntimeError, match="said no"):
        batch_submit.submit_ready_pages(db_session, project, force=True)

    db_session.refresh(project)
    assert (project.submit_lease_token, project.submit_lease_until) == (None, None)
    assert all(p.status == "ready" for p in db_session.query(Page).all())


def test_an_idle_tick_never_touches_the_mark(db_session, tmp_path, monkeypatch, settings):
    # Nothing ready: no write at all, so even another submission's live mark doesn't get in the way.
    project = _make_project_with_ready_pages(db_session, tmp_path, count=0)
    project.submit_lease_token, project.submit_lease_until = "someone-else", utcnow() + timedelta(minutes=5)
    db_session.commit()

    assert batch_submit.submit_ready_pages(db_session, project, force=True)["batches"] == []
    db_session.refresh(project)
    assert project.submit_lease_token == "someone-else"


def test_submit_from_the_app_while_one_is_running_says_so(client, db_session, tmp_path, monkeypatch, settings):
    project = _make_project_with_ready_pages(db_session, tmp_path, count=2)
    project.credential_owner_id = None  # any admin may submit for it
    project.submit_lease_token, project.submit_lease_until = "someone-else", utcnow() + timedelta(minutes=5)
    db_session.commit()

    resp = client.post(f"/projects/{project.id}/batches/submit?force=true", headers=auth_headers("root", "journal-admins"))

    assert resp.status_code == 409
    assert "already running" in resp.json()["detail"]


def test_the_worker_waits_its_turn_and_reports_real_failures(db_session, tmp_path, monkeypatch, settings, caplog):
    from app.worker import worker

    project = _make_project_with_ready_pages(db_session, tmp_path, count=2)
    project.submit_lease_token, project.submit_lease_until = "someone-else", utcnow() + timedelta(minutes=5)
    db_session.commit()
    with caplog.at_level("INFO", logger="journal.worker"):
        worker.run_batch_auto_submit(db_session)
    db_session.refresh(project)
    assert "already running" in caplog.text and project.last_submit_error is None  # busy isn't a failure

    project.submit_lease_token = project.submit_lease_until = None
    db_session.commit()

    class Fails:
        def __init__(self, owner_id=None):
            pass

        def submit(self, pages, model):
            raise RuntimeError("Anthropic: credit balance too low")

    monkeypatch.setattr(batch_submit, "BatchEngine", Fails)
    worker.run_batch_auto_submit(db_session)
    db_session.refresh(project)
    assert project.last_submit_error == "Anthropic: credit balance too low"  # on the admin banner

    SlowBatchEngine.sent = []
    monkeypatch.setattr(batch_submit, "BatchEngine", SlowBatchEngine)
    worker.run_batch_auto_submit(db_session)
    db_session.refresh(project)
    assert project.last_submit_error is None  # cleared once one goes through


def test_a_batch_upload_is_never_retried_by_the_client_library(monkeypatch, tmp_path):
    # A timed-out upload Anthropic had already accepted, retried, would be a
    # second batch -- every page paid for twice.
    from app.services import transcribe

    seen = {}

    class FakeClient:
        def __init__(self, **kwargs):
            pass

        def with_options(self, **options):
            seen.update(options)
            return self

        @property
        def messages(self):
            return self

        @property
        def batches(self):
            return self

        def create(self, requests):
            return type("B", (), {"id": "api-1"})()

    monkeypatch.setattr(transcribe.anthropic, "Anthropic", FakeClient)
    monkeypatch.setattr(transcribe, "get_settings", lambda user_id=None: Settings(anthropic_api_key="test"))
    monkeypatch.setattr(transcribe, "_build_request", lambda page, model: {"custom_id": page.page_id})
    engine = transcribe.BatchEngine()

    assert engine.submit([transcribe.PageInput(page_id="p1", jpeg=b"x", languages=[])], "m") == "api-1"
    assert seen == {"max_retries": 0, "timeout": transcribe.BatchEngine.SUBMIT_TIMEOUT_SECONDS}
    assert transcribe.BatchEngine.SUBMIT_TIMEOUT_SECONDS * 1.2 < batch_submit.BATCH_STEP_LEASE.total_seconds()  # times out before its mark runs out


def test_every_step_times_out_before_its_mark_runs_out():
    from app.services import vision_ocr

    assert 130 * 1.5 < batch_submit.CLI_STEP_LEASE.total_seconds()  # claude_cli's own 130 s request timeout
    assert vision_ocr.VISION_TIMEOUT_SECONDS == 120


def test_vision_is_called_with_its_timeout(db_session, monkeypatch):
    from types import SimpleNamespace

    from app.services import vision_ocr

    project = Project(name="p", source_type="local", source_path_or_folder_id="/x")
    db_session.add(project)
    db_session.flush()
    nb = Notebook(project_id=project.id, label="nb", sort_key="nb")
    db_session.add(nb)
    db_session.flush()
    scan = Scan(notebook_id=nb.id, filename="a.jpg", source_ref="/x", file_hash="h")
    db_session.add(scan)
    db_session.flush()
    page = Page(scan_id=scan.id, notebook_id=nb.id, seq=0, crop=TEST_CROP, status="transcribed")
    db_session.add(page)
    db_session.commit()
    seen = {}
    response = SimpleNamespace(error=SimpleNamespace(message=""), full_text_annotation=SimpleNamespace(pages=[]))
    monkeypatch.setattr(vision_ocr, "get_settings", lambda user_id=None: Settings(google_vision_enabled=True))
    monkeypatch.setattr(vision_ocr, "page_jpeg", lambda page: b"jpeg")
    monkeypatch.setattr(vision_ocr, "_vision_client", lambda owner: SimpleNamespace(document_text_detection=lambda image, retry, timeout: seen.update(retry=retry, timeout=timeout) or response))

    vision_ocr.run_vision_ocr(db_session, page, None)

    # A timeout, and retry=None said outright (no default here): the library
    # never retries a paid call by itself (audit #51).
    assert seen == {"retry": None, "timeout": 120}


# --- collecting a batch once ---------------------------------------------------


@pytest.mark.parametrize("already_transcribed", [False, True])
def test_two_collects_at_once_apply_the_results_once(db_session, monkeypatch, already_transcribed):
    # already_transcribed: a page being re-transcribed has text already, so
    # the second collect wouldn't trip over creating it -- it would add every
    # flag again.
    project = Project(name="p", source_type="local", source_path_or_folder_id="/x")
    db_session.add(project)
    db_session.flush()
    nb = Notebook(project_id=project.id, label="nb", sort_key="nb")
    db_session.add(nb)
    db_session.flush()
    scan = Scan(notebook_id=nb.id, filename="a.jpg", source_ref="/x", file_hash="h")
    db_session.add(scan)
    db_session.flush()
    page = Page(scan_id=scan.id, notebook_id=nb.id, seq=0, crop=TEST_CROP, status="submitted")
    db_session.add(page)
    db_session.flush()
    if already_transcribed:
        old = Run(page_id=page.id, engine="cli", model="m", raw_json={"lines": []}, created_at=utcnow() - timedelta(days=1))
        db_session.add(old)
        db_session.flush()
        db_session.add(PageText(page_id=page.id, run_id=old.id, text="old"))
    batch = Batch(project_id=project.id, api_batch_id="api-1", model="m", status="submitted")
    db_session.add(batch)
    db_session.flush()
    db_session.add(Run(page_id=page.id, batch_id=batch.id, engine="batch", model="m", raw_json={}))
    db_session.commit()
    page_id, batch_id = page.id, batch.id  # read here, not in the threads (see _at_once)
    result = {"lines": [{"n": 1, "text": "Hello wrld", "new_paragraph": True}], "uncertain": [{"line": 1, "text": "wrld", "alts": ["world"], "reason": "unclear"}]}

    class SlowEngine:
        def __init__(self, owner_id=None):
            pass

        def poll(self, api_id):
            return "ended"

        def collect(self, api_id):
            time.sleep(0.3)  # downloading the results
            return [{"custom_id": page_id, "status": "succeeded", "transcription": result, "tokens_in": 1, "tokens_out": 1, "tokens_cache_write": 0, "tokens_cache_read": 0}]

    monkeypatch.setattr(batch_collect, "BatchEngine", SlowEngine)
    Session = _sessions(db_session)

    def collect():
        db = Session()
        try:
            batch_collect.collect_batch_results(db, db.get(Batch, batch_id))
        finally:
            db.close()

    raised = _at_once(collect, collect)

    assert raised == [None, None]  # before: the second one crashed
    assert db_session.query(Span).count() == 1  # one flag, not two
    db_session.refresh(batch)
    assert batch.status == "collected"


# --- flags and date markers ------------------------------------------------------


def _reviewed_page(client, db_session, tmp_path, monkeypatch):
    monkeypatch.setattr("app.config._base_settings", lambda: Settings(journal_data_dir=str(tmp_path)))
    headers = auth_headers("root", "journal-admins")
    project_id = client.post(
        "/projects", json={"name": "M", "source_type": "local", "source_path_or_folder_id": str(local_scans_folder(tmp_path)), "languages": ["en"]}, headers=headers
    ).json()["id"]
    nb = Notebook(project_id=project_id, label="nb", sort_key="nb")
    db_session.add(nb)
    db_session.flush()
    scan = Scan(notebook_id=nb.id, filename="a.jpg", source_ref="/x", file_hash="h")
    db_session.add(scan)
    db_session.flush()
    page = Page(scan_id=scan.id, notebook_id=nb.id, seq=0, crop=TEST_CROP, status="transcribed")
    db_session.add(page)
    db_session.flush()
    run = Run(page_id=page.id, engine="cli", model="m", raw_json={"lines": [{"n": 1, "text": "Bom dia amigo"}, {"n": 2, "text": "Sun, 3/5/12"}]})
    db_session.add(run)
    db_session.flush()
    db_session.add(PageText(page_id=page.id, run_id=run.id, text="Bom dia amigo Sun, 3/5/12"))
    db_session.commit()
    return project_id, page, run, headers


def test_tagging_the_same_words_twice_makes_one_flag(client, db_session, tmp_path, monkeypatch):
    project_id, page, run, headers = _reviewed_page(client, db_session, tmp_path, monkeypatch)
    url = f"/projects/{project_id}/pages/{page.id}/flags/non-english"

    first = client.post(url, json={"line": 1, "text": "Bom dia", "lang": "pt"}, headers=headers).json()
    second = client.post(url, json={"line": 1, "text": "Bom dia", "lang": "pt"}, headers=headers).json()
    retagged = client.post(url, json={"line": 1, "text": "Bom dia", "lang": "es"}, headers=headers).json()

    assert first["id"] == second["id"] == retagged["id"]
    assert db_session.query(Span).filter_by(run_id=run.id).count() == 1  # before: two
    assert retagged["lang"] == "es"


def test_confirming_the_same_date_twice_makes_one_marker(client, db_session, tmp_path, monkeypatch):
    project_id, page, run, headers = _reviewed_page(client, db_session, tmp_path, monkeypatch)
    url = f"/projects/{project_id}/pages/{page.id}/date-markers"

    codes = [client.post(url, json={"line_n": 2, "date": "2012-03-05", "raw_text": "Sun, 3/5/12"}, headers=headers).status_code for _ in range(2)]

    assert codes == [200, 200]
    assert db_session.query(DateMarker).filter_by(page_id=page.id).count() == 1


# --- one ingest at a time, and none "running" forever ----------------------------


def test_starting_an_ingest_twice_returns_the_one_already_running(client, db_session, tmp_path, monkeypatch):
    monkeypatch.setattr("app.config._base_settings", lambda: Settings(journal_data_dir=str(tmp_path)))
    monkeypatch.setattr("app.routers.projects.run_ingest_tracked", lambda project_id, run_id: None)  # stays "running"
    headers = auth_headers("root", "journal-admins")
    project_id = client.post(
        "/projects", json={"name": "M", "source_type": "local", "source_path_or_folder_id": str(local_scans_folder(tmp_path)), "languages": ["en"]}, headers=headers
    ).json()["id"]

    first = client.post(f"/projects/{project_id}/ingest", headers=headers).json()
    second = client.post(f"/projects/{project_id}/ingest", headers=headers).json()

    assert second == {"ingest_run_id": first["ingest_run_id"], "already_running": True}
    assert db_session.query(IngestRun).count() == 1


def test_an_ingest_that_stopped_partway_shows_as_failed_and_a_new_one_can_start(client, db_session, tmp_path, monkeypatch):
    monkeypatch.setattr("app.config._base_settings", lambda: Settings(journal_data_dir=str(tmp_path)))
    monkeypatch.setattr("app.routers.projects.run_ingest_tracked", lambda project_id, run_id: None)
    headers = auth_headers("root", "journal-admins")
    project_id = client.post(
        "/projects", json={"name": "M", "source_type": "local", "source_path_or_folder_id": str(local_scans_folder(tmp_path)), "languages": ["en"]}, headers=headers
    ).json()["id"]
    stuck = IngestRun(project_id=project_id, started_at=utcnow() - timedelta(hours=1), last_progress_at=utcnow() - timedelta(minutes=11))
    db_session.add(stuck)
    db_session.commit()

    status = client.get(f"/projects/{project_id}/ingest-status", headers=headers).json()
    assert status["status"] == "failed" and "Stopped partway" in status["error"]  # not "running" forever

    started = client.post(f"/projects/{project_id}/ingest", headers=headers).json()
    assert started["ingest_run_id"] != stuck.id and "already_running" not in started


def test_a_running_ingest_records_its_progress(db_session, tmp_path, monkeypatch):
    from app.services import ingest_run
    from app.services.ingest import IngestOutcome, IngestProgress

    project = Project(name="p", source_type="local", source_path_or_folder_id=str(tmp_path))
    db_session.add(project)
    db_session.flush()
    run = IngestRun(project_id=project.id, last_progress_at=utcnow() - timedelta(hours=1))
    db_session.add(run)
    db_session.commit()
    seen = []

    def fake_ingest(db, proj, on_progress=None):
        on_progress(IngestProgress(phase="adding", total_files=2, processed_files=1))
        seen.append(db.get(IngestRun, run.id).last_progress_at)
        return IngestOutcome(new_scans=[], changed_files=[])

    monkeypatch.setattr(ingest_run, "ingest_project", fake_ingest)
    monkeypatch.setattr(ingest_run, "SessionLocal", _sessions(db_session))

    ingest_run.run_ingest_tracked(project.id, run.id)

    assert utcnow() - seen[0] < timedelta(minutes=1)


# --- failing loudly -----------------------------------------------------------------


def test_the_worker_records_each_finished_pass(db_session, tmp_path, monkeypatch):
    from app.worker import worker

    monkeypatch.setattr(worker, "SessionLocal", _sessions(db_session))
    monkeypatch.setattr(worker, "get_settings", lambda user_id=None: Settings(journal_data_dir=str(tmp_path)))
    for name in ("run_originals_check", "run_auto_discovery", "poll_batches", "run_cli_credential_heartbeat", "run_batch_auto_submit", "run_vision_ocr_pending"):
        monkeypatch.setattr(worker, name, lambda db: None)
    monkeypatch.setattr(worker, "run_auto_discovery", lambda db: 1 / 0)  # a failing phase doesn't stop the record

    worker.tick()

    finished = datetime.fromisoformat(json.loads((tmp_path / "worker_heartbeat.json").read_text())["finished_at"])
    assert datetime.now(timezone.utc) - finished < timedelta(minutes=1)


@pytest.mark.parametrize("minutes_ago, stalled", [(2, False), (20, True), (None, True)])
def test_the_banner_says_when_the_worker_has_stalled(tmp_path, minutes_ago, stalled):
    from app.services.setup_check import _check_worker

    if minutes_ago is not None:
        at = (datetime.now(timezone.utc) - timedelta(minutes=minutes_ago)).isoformat()
        (tmp_path / "worker_heartbeat.json").write_text(json.dumps({"finished_at": at}))

    issues = _check_worker(Settings(journal_data_dir=str(tmp_path)))

    assert [i.id for i in issues] == (["worker_stalled"] if stalled else [])


def test_the_banner_shows_failing_and_interrupted_submissions(db_session):
    from app.services.setup_check import _check_submissions

    failing = Project(name="A", source_type="local", source_path_or_folder_id="/a", last_submit_error="Anthropic: credit balance too low")
    cut_off = Project(name="B", source_type="local", source_path_or_folder_id="/b", submit_interrupted_at=utcnow() - timedelta(hours=2))
    long_ago = Project(name="C", source_type="local", source_path_or_folder_id="/c", submit_interrupted_at=utcnow() - timedelta(days=2))
    db_session.add_all([failing, cut_off, long_ago])
    db_session.commit()

    issues = {i.id: i for i in _check_submissions([failing, cut_off, long_ago])}

    assert issues[f"submit_error_{failing.id}"].detail == "Anthropic: credit balance too low"
    assert f"submit_interrupted_{cut_off.id}" in issues
    assert f"submit_interrupted_{long_ago.id}" not in issues  # shown for a day


def _two_page_batch(db_session):
    project = Project(name="p", source_type="local", source_path_or_folder_id="/x")
    db_session.add(project)
    db_session.flush()
    nb = Notebook(project_id=project.id, label="nb", sort_key="nb")
    db_session.add(nb)
    db_session.flush()
    batch = Batch(project_id=project.id, api_batch_id="api-1", model="m", status="submitted")
    db_session.add(batch)
    db_session.flush()
    pages = []
    for i in range(2):
        scan = Scan(notebook_id=nb.id, filename=f"{i}.jpg", source_ref="/x", file_hash=f"h{i}")
        db_session.add(scan)
        db_session.flush()
        page = Page(scan_id=scan.id, notebook_id=nb.id, seq=i, crop=TEST_CROP, status="submitted")
        db_session.add(page)
        db_session.flush()
        db_session.add(Run(page_id=page.id, batch_id=batch.id, engine="batch", model="m", raw_json={}))
        pages.append(page)
    db_session.commit()
    return batch, pages


def _results_for(pages):
    flagged = {"lines": [{"n": 1, "text": "Hello wrld", "new_paragraph": True}], "uncertain": [{"line": 1, "text": "wrld", "alts": [], "reason": "unclear"}]}
    return [{"custom_id": p.id, "status": "succeeded", "transcription": flagged, "tokens_in": 1, "tokens_out": 1, "tokens_cache_write": 0, "tokens_cache_read": 0} for p in pages]


def test_a_long_lived_session_with_an_old_copy_of_the_batch_applies_nothing_twice(db_session, monkeypatch):
    # The worker keeps one session for a whole pass, so it may hold an
    # old copy of a batch someone else has since collected.
    batch, pages = _two_page_batch(db_session)

    class Engine:
        def __init__(self, owner_id=None):
            pass

        def poll(self, api_id):
            return "ended"

        def collect(self, api_id):
            return _results_for(pages)

    monkeypatch.setattr(batch_collect, "BatchEngine", Engine)
    Session = _sessions(db_session)
    worker_db = Session()
    old_batch = worker_db.get(Batch, batch.id)  # loaded early: still "submitted" in this session
    old_pages = [worker_db.get(Page, page.id) for page in pages]  # held, so the session keeps these copies
    other = Session()
    batch_collect.collect_batch_results(other, other.get(Batch, batch.id))  # someone else collects it
    other.close()

    result = batch_collect.collect_batch_results(worker_db, old_batch)

    assert result["status"] == "collected" and result["collected"] == 0
    assert db_session.query(Span).count() == 2  # one flag per page, not two
    assert len(old_pages) == 2
    worker_db.close()


def test_after_an_incomplete_download_an_old_copy_of_a_page_isnt_applied_again(db_session, monkeypatch):
    # Another collect got page 1 but not page 2, so the batch stays open
    # for another try. This collect, holding an old copy of page 1, must
    # fill in page 2 only.
    batch, pages = _two_page_batch(db_session)
    downloads = [_results_for(pages[:1]), _results_for(pages)]

    class Engine:
        def __init__(self, owner_id=None):
            pass

        def poll(self, api_id):
            return "ended"

        def collect(self, api_id):
            return downloads.pop(0)

    monkeypatch.setattr(batch_collect, "BatchEngine", Engine)
    Session = _sessions(db_session)
    worker_db = Session()
    old_batch = worker_db.get(Batch, batch.id)
    old_page = worker_db.get(Page, pages[0].id)  # an old copy, "submitted" -- held, so the session keeps it
    other = Session()
    assert batch_collect.collect_batch_results(other, other.get(Batch, batch.id))["status"] == "incomplete"
    other.close()

    result = batch_collect.collect_batch_results(worker_db, old_batch)

    assert (result["collected"], result["skipped"]) == (1, 1)
    assert db_session.query(Span).count() == 2  # page 1's flag once, page 2's once
    assert old_page.status == "transcribed"  # and the old copy was brought up to date
    worker_db.close()
