"""Covers the real Anthropic SDK response shape for Batch results --
previously untested, which is how a type-confusion bug (treating the
typed SDK result as a plain dict, and the message content list as a
ready-made JSON dict) went unnoticed. See BatchEngine.collect and
collect_batch_results.
"""
from types import SimpleNamespace

from app.models import Batch, Notebook, Page, PageText, Project, Run, Scan
from app.services.batch_collect import collect_batch_results
from app.services.transcribe import BatchEngine

OWNER = "admin-a"


def _text_block(text):
    return SimpleNamespace(type="text", text=text)


def _succeeded_entry(custom_id, text, input_tokens=100, output_tokens=50, cache_write=0, cache_read=0):
    return SimpleNamespace(
        custom_id=custom_id,
        result=SimpleNamespace(
            type="succeeded",
            message=SimpleNamespace(
                content=[_text_block(text)],
                usage=SimpleNamespace(
                    input_tokens=input_tokens,
                    output_tokens=output_tokens,
                    cache_creation_input_tokens=cache_write,
                    cache_read_input_tokens=cache_read,
                ),
            ),
        ),
    )


def _errored_entry(custom_id):
    return SimpleNamespace(custom_id=custom_id, result=SimpleNamespace(type="errored"))


class _FakeSDKBatches:
    def __init__(self, entries):
        self._entries = entries

    def results(self, api_batch_id):
        return iter(self._entries)


def test_collect_unwraps_real_sdk_result_shape_including_json_fence():
    engine = BatchEngine.__new__(BatchEngine)
    engine._client = SimpleNamespace(messages=SimpleNamespace(batches=_FakeSDKBatches([
        _succeeded_entry("page-1", '```json\n{"lines": [{"n": 1, "text": "hello"}]}\n```'),
        _errored_entry("page-2"),
    ])))

    results = engine.collect("fake-batch-id")

    assert results[0] == {
        "custom_id": "page-1",
        "status": "succeeded",
        "transcription": {"lines": [{"n": 1, "text": "hello"}]},
        "error": None,
        "tokens_in": 100,
        "tokens_out": 50,
        "tokens_cache_write": 0,
        "tokens_cache_read": 0,
    }
    assert results[1]["status"] == "errored"
    assert results[1]["transcription"] is None


def test_collect_captures_the_per_request_error_message():
    # Previously discarded entirely -- a failed request just reset its
    # page to "ready" with nothing recorded about why.
    engine = BatchEngine.__new__(BatchEngine)
    entry = SimpleNamespace(
        custom_id="page-2",
        result=SimpleNamespace(type="errored", error=SimpleNamespace(message="overloaded_error: rate limited")),
    )
    engine._client = SimpleNamespace(messages=SimpleNamespace(batches=_FakeSDKBatches([entry])))

    results = engine.collect("fake-batch-id")

    assert results[0]["error"] == "overloaded_error: rate limited"


def test_collect_treats_unparseable_text_as_no_transcription():
    engine = BatchEngine.__new__(BatchEngine)
    engine._client = SimpleNamespace(messages=SimpleNamespace(batches=_FakeSDKBatches([
        _succeeded_entry("page-1", "not json at all"),
    ])))

    results = engine.collect("fake-batch-id")

    assert results[0]["transcription"] is None


class _FakeBatchEngine:
    def __init__(self, collect_results, owner_id=None):
        self._collect_results = collect_results

    def poll(self, api_batch_id):
        return "ended"

    def collect(self, api_batch_id):
        return self._collect_results


def _make_project_with_submitted_page(db, tmp_path):
    project = Project(name="p", source_type="local", source_path_or_folder_id=str(tmp_path), credential_owner_id=OWNER)
    db.add(project)
    db.flush()
    notebook = Notebook(project_id=project.id, label="nb", sort_key="nb")
    db.add(notebook)
    db.flush()
    img_path = tmp_path / "p0.jpg"
    img_path.write_bytes(b"fake-jpeg-bytes")
    scan = Scan(notebook_id=notebook.id, filename="p0.jpg", source_ref=str(img_path), file_hash="h0")
    db.add(scan)
    db.flush()
    page = Page(scan_id=scan.id, notebook_id=notebook.id, seq=0, side="single", image_path=str(img_path), status="submitted")
    db.add(page)
    db.flush()
    batch = Batch(project_id=project.id, api_batch_id="api-batch-1", model="claude-sonnet-5-5", status="submitted")
    db.add(batch)
    db.flush()
    run = Run(page_id=page.id, batch_id=batch.id, engine="batch", model="claude-sonnet-5-5")
    db.add(run)
    db.commit()
    return project, page, batch


def test_collect_batch_results_populates_page_text_from_real_shaped_result(db_session, tmp_path, monkeypatch):
    project, page, batch = _make_project_with_submitted_page(db_session, tmp_path)
    fake_engine = _FakeBatchEngine([
        {
            "custom_id": page.id,
            "status": "succeeded",
            "transcription": {"lines": [{"n": 1, "text": "Dear diary"}]},
            "tokens_in": 1_000_000,
            "tokens_out": 1_000_000,
            "tokens_cache_write": 0,
            "tokens_cache_read": 0,
        }
    ])
    monkeypatch.setattr("app.services.batch_collect.BatchEngine", lambda owner_id=None: fake_engine)

    result = collect_batch_results(db_session, batch)

    assert result == {"status": "ended", "collected": 1, "skipped": 0, "total_cost": 6.00}  # (2+10)/2 batch-discounted
    db_session.refresh(page)
    assert page.status == "transcribed"
    page_text = db_session.query(PageText).filter_by(page_id=page.id).one()
    assert page_text.text == "Dear diary"
    run = db_session.query(Run).filter_by(page_id=page.id).one()
    assert run.cost == 6.00
    assert run.tokens_cache_write == 0
    assert run.tokens_cache_read == 0


def test_collect_batch_results_resets_page_to_ready_on_unparseable_result(db_session, tmp_path, monkeypatch):
    project, page, batch = _make_project_with_submitted_page(db_session, tmp_path)
    fake_engine = _FakeBatchEngine([
        {
            "custom_id": page.id,
            "status": "succeeded",
            "transcription": None,
            "tokens_in": None,
            "tokens_out": None,
            "tokens_cache_write": None,
            "tokens_cache_read": None,
        }
    ])
    monkeypatch.setattr("app.services.batch_collect.BatchEngine", lambda owner_id=None: fake_engine)

    result = collect_batch_results(db_session, batch)

    assert result == {"status": "ended", "collected": 0, "skipped": 0, "total_cost": 0}
    db_session.refresh(page)
    assert page.status == "ready"


# --- Audit 2026-12-15 #1: re-collecting must never undo anything ---------

def _succeeded(page_id, text="machine text"):
    return {
        "custom_id": page_id,
        "status": "succeeded",
        "transcription": {"lines": [{"n": 1, "text": text}], "uncertain": [{"line": 1, "text": "machine", "alts": ["marine"]}]},
        "error": None,
        "tokens_in": 1,
        "tokens_out": 1,
        "tokens_cache_write": 0,
        "tokens_cache_read": 0,
    }


def test_a_result_is_skipped_once_its_page_has_moved_on_even_if_the_batch_is_still_submitted(db_session, tmp_path, monkeypatch):
    """The worker used to commit a half-finished collect and leave the
    batch "submitted", so the next tick applied those results again --
    by then the page may already have been reviewed."""
    from app.models import Span

    _project, page, batch = _make_project_with_submitted_page(db_session, tmp_path)
    monkeypatch.setattr("app.services.batch_collect.BatchEngine", lambda owner_id=None: _FakeBatchEngine([_succeeded(page.id)]))
    collect_batch_results(db_session, batch)

    page.text.text = "HUMAN EDIT"
    page.text.edited_by_human = True
    page.status = "reviewed"
    batch.status = "submitted"  # as a committed half-collect left it
    db_session.commit()

    result = collect_batch_results(db_session, batch)

    db_session.refresh(page)
    assert (result["collected"], result["skipped"]) == (0, 1)
    assert (page.text.text, page.status, db_session.query(Span).count()) == ("HUMAN EDIT", "reviewed", 1)


def test_an_old_batchs_result_is_skipped_for_a_page_resubmitted_since(db_session, tmp_path, monkeypatch):
    from datetime import datetime, timedelta

    _project, page, old_batch = _make_project_with_submitted_page(db_session, tmp_path)
    new_batch = Batch(project_id=old_batch.project_id, api_batch_id="api-batch-2", model="claude-sonnet-5-5", status="submitted")
    db_session.add(new_batch)
    db_session.flush()
    db_session.add(Run(page_id=page.id, batch_id=new_batch.id, engine="batch", model="claude-sonnet-5-5", created_at=datetime.utcnow() + timedelta(seconds=1)))
    db_session.commit()
    errored = {"custom_id": page.id, "status": "errored", "transcription": None, "error": "overloaded",
               "tokens_in": None, "tokens_out": None, "tokens_cache_write": None, "tokens_cache_read": None}
    monkeypatch.setattr("app.services.batch_collect.BatchEngine", lambda owner_id=None: _FakeBatchEngine([errored]))

    result = collect_batch_results(db_session, old_batch)

    db_session.refresh(page)
    assert result["skipped"] == 1
    # Still waiting on the newer batch, not knocked back to "ready".
    assert (page.status, page.transcription_attempts) == ("submitted", 0)


def test_a_batch_that_is_no_longer_submitted_is_left_alone(db_session, tmp_path, monkeypatch):
    _project, page, batch = _make_project_with_submitted_page(db_session, tmp_path)
    batch.status = "collected"
    db_session.commit()
    monkeypatch.setattr("app.services.batch_collect.BatchEngine", lambda owner_id=None: _FakeBatchEngine([_succeeded(page.id)]))

    assert collect_batch_results(db_session, batch) == {"status": "collected", "collected": 0, "skipped": 0}
    db_session.refresh(page)
    assert page.status == "submitted" and page.text is None


def test_attach_transcription_never_overwrites_human_edited_text(db_session, tmp_path):
    from app.models import Span
    from app.services.transcription_results import attach_transcription

    _project, page, _batch = _make_project_with_submitted_page(db_session, tmp_path)
    first_run = page.runs[0]
    db_session.add(PageText(page_id=page.id, run_id=first_run.id, text="HUMAN EDIT", edited_by_human=True))
    second_run = Run(page_id=page.id, engine="cli", model="m", raw_json={})
    db_session.add(second_run)
    db_session.commit()

    attach_transcription(db_session, page, second_run, _succeeded(page.id)["transcription"])
    db_session.commit()

    db_session.refresh(page)
    assert (page.text.text, page.text.run_id) == ("HUMAN EDIT", first_run.id)
    assert db_session.query(Span).count() == 0
    assert page.status == "transcribed"  # not stranded at "submitted"


def test_the_collect_route_refuses_a_batch_already_collected(client, db_session, tmp_path, monkeypatch):
    from tests.conftest import auth_headers

    project, page, batch = _make_project_with_submitted_page(db_session, tmp_path)
    project.credential_owner_id = None  # legacy/unowned: any admin passes the owner check
    batch.status = "collected"
    db_session.commit()
    calls = []
    monkeypatch.setattr("app.routers.batches.collect_batch_results", lambda db, b: calls.append(b.id))

    r = client.post(f"/projects/{project.id}/batches/{batch.id}/collect", headers=auth_headers("root", "journal-admins"))

    assert r.status_code == 409
    assert "already collected" in r.json()["detail"]
    assert calls == []
