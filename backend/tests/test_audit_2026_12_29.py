"""Reproductions for open findings in docs/AUDIT_2026-12-29.md.

Same convention as test_audit_2026_12_15.py: each test asserts the CORRECT
behaviour and is marked strict-xfail while its finding is open, so the
suite stays green. A fix makes its test pass, strict xfail turns that into
a failure, and that's the cue to delete the test's marker (it stays as a
normal regression test) and tick the box in the doc.

Checks that a test's own setup worked use `_setup` (pytest.fail), not
`assert`: an xfail marker expecting AssertionError would hide a broken
setup as "still failing as expected".
"""
import io
import json
import multiprocessing
import os
import time
import zipfile
from datetime import date
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from PIL import Image
from sqlalchemy import event

from app.config import Settings
from app.models import Batch, DateMarker, Entry, Notebook, NotebookPage, Page, PageText, Project, ProjectMember, Run, Scan, Span, User
from tests.conftest import TEST_CROP, add_user, auth_headers, write_test_original

ADMIN = auth_headers("root", "journal-admins")


def audit(item: str):
    return pytest.mark.xfail(strict=True, raises=AssertionError, reason=f"open audit finding {item} -- see docs/AUDIT_2026-12-29.md")


def _setup(ok: bool, what: str) -> None:
    if not ok:
        pytest.fail(f"test setup didn't work: {what}")


def _data_dir(tmp_path, monkeypatch):
    data = tmp_path / "data"
    data.mkdir(exist_ok=True)
    settings = Settings(journal_data_dir=str(data))  # built once, as the real (cached) one is
    monkeypatch.setattr("app.config._base_settings", lambda: settings)
    return data


def _project(db, name="Mission", owner="root", source_type="local", source="/elsewhere/scans"):
    project = Project(name=name, source_type=source_type, source_path_or_folder_id=source, languages=["en"], credential_owner_id=add_user(db, owner).id)
    db.add(project)
    db.flush()
    db.add(ProjectMember(project_id=project.id, user_id=owner, role="owner"))
    db.flush()
    return project


def _member(db, project, subject, role):
    user = db.query(User).filter_by(auth_subject=subject).one_or_none()
    if user is None:
        user = User(auth_subject=subject, display_name=subject)
        db.add(user)
        db.flush()
    db.add(ProjectMember(project_id=project.id, user_id=user.id, role=role))
    db.flush()
    return user


def _notebook(db, project, label="nb"):
    notebook = Notebook(project_id=project.id, label=label, sort_key=label)
    db.add(notebook)
    db.flush()
    return notebook


def _page(db, notebook, seq, text="A line.", status="reviewed", original=None, **fields):
    """A page with one transcribed line (its accepted run and page text)."""
    scan = Scan(
        notebook_id=notebook.id,
        filename=f"s{seq}.jpg",
        source_ref=str(original) if original else f"/x/{notebook.id}/s{seq}.jpg",
        file_hash=f"{notebook.id}-{seq}",
        human_reviewed=True,
    )
    db.add(scan)
    db.flush()
    page = Page(scan_id=scan.id, notebook_id=notebook.id, seq=seq, side="single", crop=TEST_CROP, status=status, **fields)
    db.add(page)
    db.flush()
    lines = [{"n": 1, "text": text, "new_paragraph": True}]
    run = Run(page_id=page.id, engine="batch", model="test", raw_json={"lines": lines})
    db.add(run)
    db.flush()
    db.add(PageText(page_id=page.id, run_id=run.id, text=text, lines_json=lines))
    db.flush()
    return page


def _ready_page(db, notebook, seq, original):
    scan = Scan(notebook_id=notebook.id, filename=f"s{seq}.jpg", source_ref=str(original), file_hash=f"ready-{seq}", human_reviewed=True)
    db.add(scan)
    db.flush()
    page = Page(scan_id=scan.id, notebook_id=notebook.id, seq=seq, side="single", crop=TEST_CROP, status="ready")
    db.add(page)
    db.flush()
    return page


def _count_selects(db, fn) -> int:
    """How many SELECTs `fn` sends: what grows when something is loaded one
    row at a time."""
    engine = db.get_bind()
    count = [0]

    def seen(_conn, _cursor, statement, *_args):
        if statement.lstrip().upper().startswith("SELECT"):
            count[0] += 1

    event.listen(engine, "before_cursor_execute", seen)
    try:
        fn()
    finally:
        event.remove(engine, "before_cursor_execute", seen)
    return count[0]


# -- A. Can lose settings or money ---------------------------------------

SETTINGS_USER = "admin-1"


def _settings_in(tmp_path, monkeypatch):
    from app import config

    _data_dir(tmp_path, monkeypatch)
    monkeypatch.setattr(config, "_overrides_caches", {})
    return config


def test_settings_survive_two_processes_saving_at_once(tmp_path, monkeypatch):
    """The worker and the api save one admin's settings file from separate
    processes (failure counts, heartbeats, the settings page). Every read
    meanwhile must see the admin's whole settings, and no key may be lost."""
    config = _settings_in(tmp_path, monkeypatch)
    keep = {"journal_default_model": "model-x", "journal_default_engine": "cli", "anthropic_api_key": "sk-test-not-real"}
    config.write_overrides(keep, SETTINGS_USER)
    forked = multiprocessing.get_context("fork")
    stop = forked.Event()

    def keep_saving(key):
        n = 0
        while not stop.is_set():
            config.write_overrides({key: n % 5 if key == "cli_failures_in_a_row" else str(n)}, SETTINGS_USER)
            n += 1

    writers = [forked.Process(target=keep_saving, args=(key,)) for key in ("cli_failures_in_a_row", "cli_last_heartbeat_at")]
    for writer in writers:
        writer.start()
    reads = wrong = 0
    deadline = time.monotonic() + 1.5
    try:
        while time.monotonic() < deadline:
            reads += 1
            # Each read as a process just started would make it, with no
            # good copy kept from before to fall back on.
            config._overrides_caches.clear()
            if config.get_settings(SETTINGS_USER).journal_default_model != "model-x":
                wrong += 1
    finally:
        stop.set()
        for writer in writers:
            writer.join(10)
    saved = json.loads(config._per_admin_overrides_path(SETTINGS_USER).read_text())
    lost = sorted({*keep, "cli_failures_in_a_row", "cli_last_heartbeat_at"} - saved.keys())
    assert (wrong, lost) == (0, []), f"{wrong} of {reads} reads saw the settings missing; lost from the file: {lost}"


def test_two_saves_at_once_keep_both_changes(tmp_path, monkeypatch):
    """Each save reads the file, changes its own key and writes it back; a
    second save mustn't undo the first. Made certain by holding each save
    just after its read until the other has read too, or for half a second,
    which is what happens once saves take turns."""
    import threading

    config = _settings_in(tmp_path, monkeypatch)
    config.write_overrides({"journal_default_model": "model-x"}, SETTINGS_USER)
    both_read = threading.Barrier(2, timeout=0.5)
    real_read = config._read_overrides_for_update

    def read_then_wait(path):
        data = real_read(path)
        try:
            both_read.wait()
        except threading.BrokenBarrierError:
            pass
        return data

    monkeypatch.setattr(config, "_read_overrides_for_update", read_then_wait)
    keys = ("cli_last_heartbeat_at", "cli_credential_error")
    savers = [threading.Thread(target=config.write_overrides, args=({key: "set"}, SETTINGS_USER)) for key in keys]
    for saver in savers:
        saver.start()
    for saver in savers:
        saver.join(10)
    saved = json.loads(config._per_admin_overrides_path(SETTINGS_USER).read_text())
    assert sorted(k for k in keys if k not in saved) == [], saved


def test_a_settings_file_caught_half_written_is_read_again(tmp_path, monkeypatch):
    """A reader that catches the file half-written mustn't keep that copy.
    The finished file can carry the same modified time (the clock moves
    every few milliseconds), and caching by modified time kept the empty
    copy until the next save."""
    config = _settings_in(tmp_path, monkeypatch)
    config.write_overrides({"journal_default_model": "model-x"}, SETTINGS_USER)
    path = config._per_admin_overrides_path(SETTINGS_USER)
    whole = path.read_bytes()
    stamp = path.stat().st_mtime_ns
    config._overrides_caches.clear()  # the reader is another process: it hasn't read this file yet
    path.write_bytes(whole[: len(whole) // 2])
    os.utime(path, ns=(stamp, stamp))
    config.get_settings(SETTINGS_USER)
    path.write_bytes(whole)
    os.utime(path, ns=(stamp, stamp))
    assert config.get_settings(SETTINGS_USER).journal_default_model == "model-x"


def _batch_result(page_id, transcription):
    return {
        "custom_id": page_id, "status": "succeeded", "transcription": transcription, "error": None,
        "tokens_in": 1, "tokens_out": 1, "tokens_cache_write": 0, "tokens_cache_read": 0,
    }


def test_one_misshapen_batch_result_doesnt_send_the_rest_back(db_session, tmp_path, monkeypatch):
    from app.services import batch_collect

    project = _project(db_session)
    notebook = _notebook(db_session, project)
    batch = Batch(project_id=project.id, api_batch_id="api-1", model="m", status="submitted")
    db_session.add(batch)
    db_session.flush()
    pages = []
    for seq in range(3):
        original = tmp_path / f"p{seq}.jpg"
        write_test_original(original)
        page = _ready_page(db_session, notebook, seq, original)
        page.status = "submitted"
        db_session.add(Run(page_id=page.id, batch_id=batch.id, engine="batch", model="m"))
        pages.append(page)
    db_session.commit()
    fine = {"lines": [{"n": 1, "text": "fine"}], "uncertain": []}
    odd = {"lines": [{"n": 1, "text": "odd"}], "uncertain": [{"line": 1, "alts": []}]}  # an item with no "text"
    results = [_batch_result(pages[0].id, fine), _batch_result(pages[1].id, odd), _batch_result(pages[2].id, fine)]

    class Engine:
        def __init__(self, owner_id=None):
            pass

        def poll(self, _):
            return "ended"

        def collect(self, _):
            return results

    monkeypatch.setattr(batch_collect, "BatchEngine", Engine)
    try:
        batch_collect.collect_batch_results(db_session, batch)
    except Exception as exc:
        raise AssertionError(f"one misshapen result stopped the whole collect: {exc!r}")
    db_session.expire_all()
    statuses = [db_session.get(Page, page.id).status for page in pages]
    assert statuses == ["transcribed", "ready", "transcribed"], statuses
    assert db_session.get(Page, pages[1].id).transcription_attempts == 1
    # Nothing of the odd result is left half-applied on its page.
    assert db_session.query(PageText).filter_by(page_id=pages[1].id).count() == 0
    assert db_session.get(Batch, batch.id).status == "collected"


# -- B. Access and security ----------------------------------------------


def test_an_editor_may_restitch_a_notebook_and_a_viewer_may_not(client, db_session):
    project = _project(db_session)
    notebook = _notebook(db_session, project)
    _member(db_session, project, "helper", "editor")
    _member(db_session, project, "reader", "viewer")
    db_session.commit()
    url = f"/projects/{project.id}/notebooks/{notebook.id}/stitch"
    codes = [client.post(url, headers=auth_headers(who)).status_code for who in ("helper", "reader")]
    assert codes == [200, 403], codes


def test_each_person_is_told_their_role_in_a_project(client, db_session, tmp_path, monkeypatch):
    """So screens can leave out what a role can't do (audit #33): from the
    project itself, the project list, and creating or editing one."""
    _data_dir(tmp_path, monkeypatch)
    project = _project(db_session)
    _member(db_session, project, "helper", "editor")
    _member(db_session, project, "reader", "viewer")
    db_session.commit()
    people = (ADMIN, auth_headers("helper"), auth_headers("reader"))
    shown = [client.get(f"/projects/{project.id}", headers=who).json()["my_role"] for who in people]
    listed = [{p["id"]: p["my_role"] for p in client.get("/projects", headers=who).json()}[project.id] for who in people]
    assert (shown, listed) == (["owner", "editor", "viewer"], ["owner", "editor", "viewer"])
    made = client.post("/projects", json={"name": "New", "source_type": "drive", "source_path_or_folder_id": "folder-1"}, headers=ADMIN)
    edited = client.patch(f"/projects/{project.id}", json={"name": "Renamed"}, headers=ADMIN)
    assert (made.json()["my_role"], edited.json()["my_role"]) == ("owner", "owner")


def test_the_api_login_check_tells_authelia_which_site(monkeypatch):
    """nginx names the address being opened (X-Original-URL), so Authelia
    applies the journal's own rule; the API's check must too. A check passed
    for one site mustn't be reused for another."""
    from app import auth

    monkeypatch.setattr("app.auth.get_settings", lambda: Settings())
    monkeypatch.setattr(auth, "_verified", {})
    asked = []

    def authelia(request):
        asked.append(request.headers.get("X-Original-URL"))
        return httpx.Response(200, headers={"Remote-User": "someone"})

    monkeypatch.setattr(auth, "_client", auth._make_authelia_client(httpx.MockTransport(authelia)))

    def request(host):
        return SimpleNamespace(cookies={Settings().authelia_session_cookie: "session-1"}, headers={"host": host}, url=SimpleNamespace(path="/me"))

    auth._verify_with_authelia(request("journal.example.org"))
    auth._verify_with_authelia(request("other.example.org"))
    sites = [(url or "").split("/")[:3] for url in asked]
    assert sites == [["https:", "", "journal.example.org"], ["https:", "", "other.example.org"]], asked


def test_a_local_folder_project_cannot_read_the_apps_own_data(client, db_session, tmp_path, monkeypatch):
    data = _data_dir(tmp_path, monkeypatch)
    (data / "originals" / "someone-elses-project").mkdir(parents=True)

    def create(folder):
        body = {"name": f"P {folder}", "source_type": "local", "source_path_or_folder_id": str(folder)}
        return client.post("/projects", json=body, headers=ADMIN).status_code

    refused = [
        data,
        data / "originals",
        data / "originals" / "someone-elses-project",
        tmp_path / "scans" / ".." / "data" / "settings",
        tmp_path,  # holds the data folder, and ingest reads subfolders too
        "/secrets",
        "/secrets/someone",
    ]
    codes = {str(folder): create(folder) for folder in refused}
    assert codes == {str(folder): 400 for folder in refused}, codes
    allowed = client.post("/projects", json={"name": "Mine", "source_type": "local", "source_path_or_folder_id": str(tmp_path / "scans")}, headers=ADMIN)
    assert allowed.status_code == 200, allowed.status_code
    moved = client.patch(f"/projects/{allowed.json()['id']}", json={"source_path_or_folder_id": str(data / "originals")}, headers=ADMIN)
    assert moved.status_code == 400, moved.status_code


def test_ingest_refuses_a_local_folder_saved_before_the_rule(db_session, tmp_path, monkeypatch):
    from app.services.ingest import LocalFolderRefused, ingest_project

    data = _data_dir(tmp_path, monkeypatch)
    folder = data / "originals" / "someone-elses-project"
    folder.mkdir(parents=True)
    Image.new("L", (40, 60), 128).save(folder / "page001.jpg", "JPEG")
    old = time.time() - 60
    os.utime(folder / "page001.jpg", (old, old))
    project = _project(db_session, source=str(folder))
    db_session.commit()
    with pytest.raises(LocalFolderRefused):
        ingest_project(db_session, project)
    assert db_session.query(Scan).count() == 0


def test_a_cut_picture_for_claude_p_sits_alone_in_a_folder_of_its_own(tmp_path, monkeypatch):
    """claude -p may read only the picture's folder (claude_cli's --add-dir;
    audit #36), so that folder must hold this one picture."""
    from app.services.transcribe import PageInput, _shared_picture_file

    _data_dir(tmp_path, monkeypatch)
    with _shared_picture_file(PageInput(page_id="p1", jpeg=b"one", languages=[])) as path, _shared_picture_file(PageInput(page_id="p2", jpeg=b"two", languages=[])) as other:
        folder = Path(path).parent
        assert [f.name for f in folder.iterdir()] == ["p1.jpg"]
        assert Path(other).parent != folder
    assert not folder.exists()


def test_an_export_stays_in_the_exports_folder(client, db_session, tmp_path, monkeypatch):
    data = _data_dir(tmp_path, monkeypatch)
    project = _project(db_session)
    _notebook(db_session, project, label="../../outside")
    db_session.commit()
    notebook = db_session.query(Notebook).one()
    resp = client.post(f"/projects/{project.id}/notebooks/{notebook.id}/export", params={"format": "md"}, headers=ADMIN)
    _setup(resp.status_code == 200, f"export answered {resp.status_code}")
    assert not (data / "outside.md").exists(), "the export was written outside the exports folder"
    # Only the finished file is left, no temporary one beside it.
    assert [p.name for p in (data / "exports" / project.id).iterdir()] == ["_.._outside.md"]


def test_an_export_that_fails_leaves_the_last_one_whole(client, db_session, tmp_path, monkeypatch):
    data = _data_dir(tmp_path, monkeypatch)
    project = _project(db_session)
    notebook = _notebook(db_session, project, "Journal 2")
    db_session.commit()
    url = f"/projects/{project.id}/notebooks/{notebook.id}/export"
    _setup(client.post(url, params={"format": "md"}, headers=ADMIN).status_code == 200, "the first export")
    folder = data / "exports" / project.id
    before = (folder / "Journal 2.md").read_bytes()

    def half_then_fail(db, nb, out_path):
        out_path.write_text("# half an exp")
        raise RuntimeError("disk full")

    monkeypatch.setattr("app.services.export.export_markdown", half_then_fail)
    with pytest.raises(RuntimeError):
        client.post(url, params={"format": "md"}, headers=ADMIN)
    assert [p.name for p in folder.iterdir()] == ["Journal 2.md"]
    assert (folder / "Journal 2.md").read_bytes() == before


def test_an_export_file_name_keeps_the_label_readable():
    from app.services.export import export_file_name

    names = [export_file_name(label, "epub") for label in ("Journal 2", "Diário: São Paulo", "a/b\\c", "..", "")]
    assert names == ["Journal 2.epub", "Diário_ São Paulo.epub", "a_b_c.epub", "notebook.epub", "notebook.epub"]


def test_a_member_role_must_be_one_the_app_knows(client, db_session):
    project = _project(db_session)
    db_session.commit()
    resp = client.post(f"/admin/projects/{project.id}/members", json={"auth_subject": "helper", "role": "Editor"}, headers=ADMIN)
    assert resp.status_code == 422, resp.status_code


def test_accepting_an_alternative_that_isnt_there_is_refused(client, db_session):
    project = _project(db_session)
    notebook = _notebook(db_session, project)
    page = _page(db_session, notebook, 0, status="transcribed")
    run = db_session.query(Run).filter_by(page_id=page.id).one()
    span = Span(run_id=run.id, line=1, text="line", alts=["lime"])
    db_session.add(span)
    db_session.commit()
    url = f"/projects/{project.id}/pages/{page.id}/flags/{span.id}/resolve"
    codes = []
    for alt in (5, -1):
        try:
            codes.append(client.post(url, json={"accept_alt": alt}, headers=ADMIN).status_code)
        except IndexError:
            codes.append(500)
    assert codes == [422, 422], codes


def test_setting_a_page_aside_respects_the_review_lease(client, db_session):
    project = _project(db_session)
    notebook = _notebook(db_session, project)
    page = _page(db_session, notebook, 0, status="transcribed")
    _member(db_session, project, "helper", "editor")
    db_session.commit()
    held = client.post(f"/projects/{project.id}/pages/{page.id}/lease", headers={**ADMIN, "X-Review-Window": "win-a"})
    _setup(held.status_code == 200, f"taking the lease answered {held.status_code}")
    resp = client.post(f"/projects/{project.id}/pages/{page.id}/defer", json={"deferred": True}, headers={**auth_headers("helper"), "X-Review-Window": "win-b"})
    assert resp.status_code == 409, resp.status_code


def test_a_drive_folder_id_must_look_like_one(client, db_session, tmp_path, monkeypatch):
    _data_dir(tmp_path, monkeypatch)
    body = {"name": "Mission", "source_type": "drive", "source_path_or_folder_id": "abc' or name contains 'x"}
    resp = client.post("/projects", json=body, headers=ADMIN)
    assert resp.status_code == 400, resp.status_code


def test_a_drive_search_quotes_the_folder_id():
    from app.services.drive_client import _quoted

    assert _quoted("abc") == "'abc'"
    assert _quoted("a'b\\c") == "'a\\'b\\\\c'"


def test_batch_routes_answer_404_for_a_project_that_isnt_there(client, db_session):
    add_user(db_session, "root")
    db_session.commit()
    codes = []
    for method, path in (("get", "ready-count"), ("post", "submit")):
        try:
            codes.append(getattr(client, method)(f"/projects/no-such-project/batches/{path}", headers=ADMIN).status_code)
        except AttributeError:
            codes.append(500)
    assert codes == [404, 404], codes


def test_creating_the_same_project_twice_makes_one(client, db_session, tmp_path, monkeypatch):
    _data_dir(tmp_path, monkeypatch)
    body = {"name": "Mission", "source_type": "local", "source_path_or_folder_id": str(tmp_path / "scans")}
    first = client.post("/projects", json=body, headers=ADMIN)
    second = client.post("/projects", json=body, headers=ADMIN)
    assert (first.status_code, second.status_code, db_session.query(Project).count()) == (200, 409, 1)


# -- C. Reliability ------------------------------------------------------


def test_submit_with_claude_p_answers_before_sending(client, db_session, tmp_path, monkeypatch):
    """With the cli engine, Submit batch answers with how many pages are
    going and sends them after answering (the test client runs that work
    before handing back the response)."""
    _data_dir(tmp_path, monkeypatch)

    class Cli:
        def __init__(self, owner_id=None):
            pass

        def transcribe_one(self, page, model=None):
            return {"lines": [{"n": 1, "text": "ok", "new_paragraph": True}], "uncertain": []}

    monkeypatch.setattr("app.services.batch_submit.CliEngine", Cli)
    project = _project(db_session)
    notebook = _notebook(db_session, project)
    for seq in range(3):
        original = tmp_path / f"p{seq}.jpg"
        write_test_original(original)
        _ready_page(db_session, notebook, seq, original)
    db_session.commit()
    saved = client.put("/admin/settings", json={"transcription_enabled": True, "journal_default_engine": "cli", "batch_min_pages": 1}, headers=ADMIN)
    _setup(saved.status_code == 200, f"saving settings answered {saved.status_code}")
    resp = client.post(f"/projects/{project.id}/batches/submit", headers=ADMIN)
    assert resp.status_code == 200, resp.status_code
    assert resp.json().get("sending") == 3, resp.json()
    db_session.expire_all()
    assert db_session.query(Page).filter_by(status="transcribed").count() == 3


def test_a_reading_screen_edit_reaches_every_notebook_showing_the_page(client, db_session):
    from app.services.stitch import stitch_notebook

    owner_project = _project(db_session)
    own = _notebook(db_session, owner_project, "own")
    page = _page(db_session, own, 0, text="Old text.")
    other = _notebook(db_session, _project(db_session, name="Pointer"), "other")
    db_session.add(NotebookPage(notebook_id=other.id, page_id=page.id, seq=0))
    db_session.commit()
    stitch_notebook(db_session, own)
    stitch_notebook(db_session, other)
    db_session.commit()
    resp = client.put(
        f"/projects/{owner_project.id}/pages/{page.id}/line-range",
        json={"start_line": None, "end_line": None, "text": "New text."},
        headers=ADMIN,
    )
    _setup(resp.status_code == 200, f"the edit answered {resp.status_code}")
    db_session.expire_all()
    texts = [entry.text for entry in db_session.query(Entry).filter_by(notebook_id=other.id)]
    assert texts == ["New text."], texts


def test_a_full_epub_holds_each_page_picture_once(db_session, tmp_path):
    from app.services import export as export_service
    from app.services.stitch import stitch_notebook

    project = _project(db_session)
    notebook = _notebook(db_session, project)
    original = tmp_path / "p0.jpg"
    write_test_original(original)
    page = _page(db_session, notebook, 0, original=original, include_image=True)
    # Two dated lines: the page ends one entry and starts the next.
    text = db_session.query(PageText).filter_by(page_id=page.id).one()
    text.lines_json = [{"n": 1, "text": "End of one day.", "new_paragraph": True}, {"n": 2, "text": "Start of the next.", "new_paragraph": True}]
    text.text = "End of one day.\n\nStart of the next."
    db_session.add(DateMarker(page_id=page.id, line_n=1, date=date(2010, 3, 25)))
    db_session.add(DateMarker(page_id=page.id, line_n=2, date=date(2010, 3, 26)))
    db_session.commit()
    stitch_notebook(db_session, notebook)
    db_session.commit()
    _setup(db_session.query(Entry).filter_by(notebook_id=notebook.id).count() == 2, "the page should be in two entries")

    out = export_service.export_epub(db_session, notebook, tmp_path / "book.epub", edition="full")
    names = zipfile.ZipFile(out).namelist()
    assert len(names) == len(set(names)), sorted({name for name in names if names.count(name) > 1})


def test_the_full_size_scan_view_sends_no_photo_metadata(client, db_session, tmp_path):
    project = _project(db_session)
    notebook = _notebook(db_session, project)
    original = tmp_path / "scan.jpg"
    exif = Image.Exif()
    exif[0x0112] = 6  # Orientation: a browser would turn the picture by this
    exif[0x010E] = "a phone photo"  # ImageDescription
    Image.new("RGB", (60, 40), "white").save(original, "JPEG", exif=exif)
    scan = Scan(notebook_id=notebook.id, filename="scan.jpg", source_ref=str(original), file_hash="exif-1")
    db_session.add(scan)
    db_session.commit()
    resp = client.get(f"/projects/{project.id}/scans/{scan.id}/thumbnail", headers=ADMIN)
    _setup(resp.status_code == 200, f"the scan view answered {resp.status_code}")
    assert dict(Image.open(io.BytesIO(resp.content)).getexif()) == {}


def test_the_full_size_scan_view_still_sends_a_plain_original_as_it_is(client, db_session, tmp_path):
    project = _project(db_session)
    notebook = _notebook(db_session, project)
    original = tmp_path / "plain.jpg"
    Image.new("L", (60, 40), 200).save(original, "JPEG")
    scan = Scan(notebook_id=notebook.id, filename="plain.jpg", source_ref=str(original), file_hash="plain-1")
    db_session.add(scan)
    db_session.commit()
    resp = client.get(f"/projects/{project.id}/scans/{scan.id}/thumbnail", headers=ADMIN)
    assert resp.content == original.read_bytes()


def test_notebooks_are_ordered_by_number_not_as_text(client, db_session):
    project = _project(db_session)
    tenth = _page(db_session, _notebook(db_session, project, "Journal 10"), 0, status="transcribed")
    second = _page(db_session, _notebook(db_session, project, "Journal 2"), 0, status="transcribed")
    db_session.commit()
    resp = client.get(f"/projects/{project.id}/pages/review-queue", headers=ADMIN)
    _setup(resp.status_code == 200, f"the review queue answered {resp.status_code}")
    assert [item["page_id"] for item in resp.json()] == [second.id, tenth.id]


def test_the_notebook_list_and_split_review_order_notebooks_by_number(client, db_session):
    project = _project(db_session)
    for label in ("Journal 10", "Journal 2"):
        notebook = _notebook(db_session, project, label)
        db_session.add(Scan(notebook_id=notebook.id, filename="s.jpg", source_ref="/x/s.jpg", file_hash=f"h-{label}", is_spread=False, human_reviewed=False, split_score=0.5))
    db_session.commit()
    listed = [nb["label"] for nb in client.get(f"/projects/{project.id}/notebooks", headers=ADMIN).json()]
    queue = client.get(f"/projects/{project.id}/scans/split-queue", headers=ADMIN)
    _setup(queue.status_code == 200, f"the split queue answered {queue.status_code}")
    assert (listed, [item["notebook_label"] for item in queue.json()]) == (["Journal 2", "Journal 10"], ["Journal 2", "Journal 10"])


# -- D. Performance ------------------------------------------------------


def _reviewed_notebook(db, project, label, pages):
    notebook = _notebook(db, project, label)
    for seq in range(pages):
        _page(db, notebook, seq, text=f"Line {seq}.")
    db.commit()
    return notebook


def test_stitching_takes_no_more_queries_for_more_pages(db_session):
    from app.services.stitch import stitch_notebook

    project = _project(db_session)
    small, big = _reviewed_notebook(db_session, project, "small", 3), _reviewed_notebook(db_session, project, "big", 12)
    counts = []
    for notebook_id in (small.id, big.id):
        db_session.expunge_all()
        counts.append(_count_selects(db_session, lambda: stitch_notebook(db_session, db_session.get(Notebook, notebook_id))))
    assert counts[1] <= counts[0] + 2, f"SELECTs for 3 pages, then 12: {counts}"


def test_the_reading_screen_takes_no_more_queries_for_more_pages(client, db_session):
    from app.services.stitch import stitch_notebook

    project = _project(db_session)
    small, big = _reviewed_notebook(db_session, project, "small", 3), _reviewed_notebook(db_session, project, "big", 12)
    for notebook in (small, big):
        stitch_notebook(db_session, notebook)
    db_session.commit()
    project_id = project.id
    counts = []
    for notebook_id in (small.id, big.id):
        db_session.expunge_all()
        url = f"/projects/{project_id}/notebooks/{notebook_id}/entries"
        counts.append(_count_selects(db_session, lambda: _setup(client.get(url, headers=ADMIN).status_code == 200, "the entries list")))
    assert counts[1] <= counts[0] + 2, f"SELECTs for 3 pages, then 12: {counts}"


def test_the_vision_step_loads_no_pages_for_an_admin_with_vision_off(db_session, monkeypatch):
    from app.worker import worker

    monkeypatch.setattr(worker, "get_settings", lambda user_id=None: Settings(google_vision_enabled=False))
    project = _project(db_session)
    notebook = _notebook(db_session, project)
    for seq in range(30):
        _page(db_session, notebook, seq, status="ready")
    db_session.commit()
    db_session.expunge_all()
    loaded = []

    def on_load(target, _context):
        loaded.append(target.id)

    event.listen(Page, "load", on_load)
    try:
        worker.run_vision_ocr_pending(db_session)
    finally:
        event.remove(Page, "load", on_load)
    assert loaded == [], f"{len(loaded)} pages loaded with Vision off"


def test_the_vision_step_loads_only_pages_of_admins_with_vision_on(db_session, monkeypatch):
    from app.worker import worker

    monkeypatch.setattr(worker, "get_settings", lambda user_id=None: Settings(google_vision_enabled=user_id == "on"))
    pages = {}
    for owner, count in (("off", 30), ("on", 2)):
        notebook = _notebook(db_session, _project(db_session, name=owner, owner=owner))
        pages[owner] = {_page(db_session, notebook, seq, status="ready").id for seq in range(count)}
    db_session.commit()
    db_session.expunge_all()
    loaded, sent = [], []

    def on_load(target, _context):
        loaded.append(target.id)

    monkeypatch.setattr("app.services.vision_ocr.run_vision_ocr", lambda db, page, owner_id: sent.append(page.id))
    event.listen(Page, "load", on_load)
    try:
        worker.run_vision_ocr_pending(db_session)
    finally:
        event.remove(Page, "load", on_load)
    assert (set(loaded), set(sent)) == (pages["on"], pages["on"])


def test_checking_a_local_folder_takes_no_more_queries_for_more_files(db_session, tmp_path, monkeypatch):
    from app.services.ingest import ingest_project

    _data_dir(tmp_path, monkeypatch)

    def folder_project(name, files):
        folder = tmp_path / name / "Journal A"
        folder.mkdir(parents=True)
        old = time.time() - 60  # older than ingest.STABLE_SECONDS, so not skipped as half-copied
        for i in range(files):
            path = folder / f"page{i:03d}.jpg"
            Image.new("L", (40, 60), 10 * i).save(path, "JPEG")  # each different: ingest skips a repeated file
            os.utime(path, (old, old))
        project = _project(db_session, name=name, source=str(tmp_path / name))
        db_session.commit()
        ingest_project(db_session, project)  # the first look adds the scans
        _setup(db_session.query(Scan).join(Notebook).filter(Notebook.project_id == project.id).count() == files, f"{name}'s scans")
        return project

    few, many = folder_project("few", 3), folder_project("many", 12)
    counts = [_count_selects(db_session, lambda: ingest_project(db_session, project)) for project in (few, many)]
    assert counts[1] <= counts[0] + 2, f"SELECTs for an unchanged folder of 3 files, then 12: {counts}"
