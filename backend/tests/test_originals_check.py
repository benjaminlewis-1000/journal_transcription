"""The originals check (app/services/originals_check.py) and everything
that holds a page back while its original is missing or changed."""
import hashlib
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from PIL import Image

from app.config import Settings
from app.models import Batch, CliCallLog, Notebook, Page, Project, Scan
from app.services import originals_check as oc
from app.services.ingest import originals_folder
from tests.conftest import TEST_CROP, add_user

OWNER = "admin-a"
NOW = datetime(2026, 12, 18, 12, 0, 0)


@pytest.fixture
def data_dir(tmp_path, monkeypatch):
    monkeypatch.setattr("app.config._base_settings", lambda: Settings(journal_data_dir=str(tmp_path / "data")))
    return tmp_path / "data"


def _write_jpeg(path: Path, shade: int) -> bytes:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (40, 60), (shade, shade, shade)).save(path, "JPEG")
    return path.read_bytes()


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _project(db, source_type="drive"):
    project = Project(name="p", source_type=source_type, source_path_or_folder_id="folder", credential_owner_id=add_user(db, OWNER).id)
    db.add(project)
    db.flush()
    notebook = Notebook(project_id=project.id, label="nb", sort_key="nb")
    db.add(notebook)
    db.flush()
    return project, notebook


def _scans(db, project, notebook, count, drive=True, folder=None, with_pages=False):
    """`count` scans with distinct originals; returns [(scan, bytes)]."""
    folder = folder or originals_folder(project.id)
    made = []
    for i in range(count):
        path = folder / f"s{i:03d}.jpg"
        data = _write_jpeg(path, shade=i % 250)
        scan = Scan(
            notebook_id=notebook.id,
            filename=path.name,
            source_ref=str(path),
            file_hash=_sha(data),
            drive_file_id=f"drive-{i}" if drive else None,
            human_reviewed=True,
        )
        db.add(scan)
        db.flush()
        if with_pages:
            db.add(Page(scan_id=scan.id, notebook_id=notebook.id, seq=i, side="single", crop=TEST_CROP, status="ready"))
        made.append((scan, data))
    db.commit()
    return made


class FakeDrive:
    """Stands in for DriveClient: `files` maps a Drive id to its bytes."""

    def __init__(self, files=None, error=None):
        self.files = files or {}
        self.error = error
        self.downloads = []

    def __call__(self, owner_id):
        return self

    def download(self, file_id, dest_path):
        self.downloads.append(file_id)
        if self.error:
            raise self.error
        Path(dest_path).write_bytes(self.files[file_id])


def _check(db, **kwargs):
    kwargs.setdefault("now", NOW)
    kwargs.setdefault("drive_client", FakeDrive())
    kwargs.setdefault("hash_budget_seconds", None)
    return oc.check_originals(db, **kwargs)


# --- finding problems ---


def test_a_missing_original_is_found_and_marked(db_session, data_dir):
    project, notebook = _project(db_session)
    (scan, _), (other, _) = _scans(db_session, project, notebook, 2)
    Path(scan.source_ref).unlink()

    result = _check(db_session, repair=False)

    assert result.newly_missing == [scan.filename]
    assert (scan.original_problem, other.original_problem) == ("missing", None)
    assert "isn't there" in scan.original_problem_note
    assert result.missing == 1


def test_a_changed_original_is_found_by_its_hash(db_session, data_dir):
    project, notebook = _project(db_session)
    [(scan, _)] = _scans(db_session, project, notebook, 1)
    _write_jpeg(Path(scan.source_ref), shade=200)

    result = _check(db_session, repair=False)

    assert result.newly_changed == [scan.filename]
    assert scan.original_problem == "changed"


def test_a_file_put_back_as_it_was_clears_the_problem(db_session, data_dir):
    project, notebook = _project(db_session)
    [(scan, data)] = _scans(db_session, project, notebook, 1)
    Path(scan.source_ref).unlink()
    _check(db_session, repair=False)

    Path(scan.source_ref).write_bytes(data)
    result = _check(db_session, repair=False, now=NOW + timedelta(minutes=1))

    assert result.cleared == [scan.filename]
    assert scan.original_problem is None and scan.original_problem_note is None


def test_a_file_put_back_with_other_bytes_is_changed_not_cleared(db_session, data_dir):
    project, notebook = _project(db_session)
    [(scan, _)] = _scans(db_session, project, notebook, 1)
    Path(scan.source_ref).unlink()
    _check(db_session, repair=False)

    _write_jpeg(Path(scan.source_ref), shade=200)
    _check(db_session, repair=False, now=NOW + timedelta(minutes=1))

    assert scan.original_problem == "changed"


def test_hashing_rolls_round_about_once_a_day(db_session, data_dir):
    project, notebook = _project(db_session)
    _scans(db_session, project, notebook, 3)

    assert _check(db_session).hashed == 3
    assert _check(db_session, now=NOW + timedelta(hours=1)).hashed == 0
    assert _check(db_session, now=NOW + timedelta(hours=25)).hashed == 3
    assert _check(db_session, now=NOW + timedelta(hours=26), full=True).hashed == 3


def test_the_hash_budget_limits_hashing_but_never_the_existence_check(db_session, data_dir):
    project, notebook = _project(db_session)
    (scan, _), *_ = _scans(db_session, project, notebook, 3)
    Path(scan.source_ref).unlink()

    result = _check(db_session, hash_budget_seconds=0, repair=False)

    assert result.hashed == 0 and result.not_yet_hashed == 2
    assert scan.original_problem == "missing"


# --- repairing from Drive ---


def test_a_missing_drive_original_is_downloaded_again(db_session, data_dir):
    project, notebook = _project(db_session)
    [(scan, data)] = _scans(db_session, project, notebook, 1)
    Path(scan.source_ref).unlink()
    drive = FakeDrive({"drive-0": data})

    result = _check(db_session, drive_client=drive)

    assert result.repaired == [scan.filename]
    assert Path(scan.source_ref).read_bytes() == data
    assert scan.original_problem is None
    assert sorted(p.name for p in Path(scan.source_ref).parent.iterdir()) == [scan.filename]  # no temp file left


def test_a_changed_drive_original_is_replaced_from_drive(db_session, data_dir):
    project, notebook = _project(db_session)
    [(scan, data)] = _scans(db_session, project, notebook, 1)
    _write_jpeg(Path(scan.source_ref), shade=200)

    _check(db_session, drive_client=FakeDrive({"drive-0": data}))

    assert Path(scan.source_ref).read_bytes() == data
    assert scan.original_problem is None


def test_drives_copy_is_not_used_when_it_is_not_the_file_ingested(db_session, data_dir):
    project, notebook = _project(db_session)
    [(scan, _)] = _scans(db_session, project, notebook, 1)
    Path(scan.source_ref).unlink()

    _check(db_session, drive_client=FakeDrive({"drive-0": b"edited in drive since"}))

    assert not Path(scan.source_ref).exists()
    assert scan.original_problem == "missing"
    assert "isn't the file that was ingested" in scan.original_problem_note
    assert list(Path(scan.source_ref).parent.iterdir()) == []


def test_a_damaged_file_is_left_alone_when_drive_cannot_replace_it(db_session, data_dir):
    project, notebook = _project(db_session)
    [(scan, _)] = _scans(db_session, project, notebook, 1)
    damaged = _write_jpeg(Path(scan.source_ref), shade=200)

    _check(db_session, drive_client=FakeDrive({"drive-0": b"something else"}))

    assert Path(scan.source_ref).read_bytes() == damaged
    assert scan.original_problem == "changed"


def test_a_drive_failure_is_reported_and_retried_hours_later(db_session, data_dir):
    project, notebook = _project(db_session)
    [(scan, _)] = _scans(db_session, project, notebook, 1)
    Path(scan.source_ref).unlink()
    drive = FakeDrive(error=RuntimeError("403 forbidden"))

    _check(db_session, drive_client=drive)
    assert "Couldn't re-download it from Drive (403 forbidden)" in scan.original_problem_note
    _check(db_session, drive_client=drive, now=NOW + timedelta(hours=1))
    assert drive.downloads == ["drive-0"]
    _check(db_session, drive_client=drive, now=NOW + timedelta(hours=7))
    assert drive.downloads == ["drive-0", "drive-0"]


def test_a_local_folder_original_is_only_reported(db_session, data_dir, tmp_path):
    project, notebook = _project(db_session, source_type="local")
    [(scan, _)] = _scans(db_session, project, notebook, 1, drive=False, folder=tmp_path / "scans")
    Path(scan.source_ref).unlink()
    drive = FakeDrive()

    _check(db_session, drive_client=drive)

    assert drive.downloads == []
    assert scan.original_problem == "missing"
    assert scan.source_ref in scan.original_problem_note


def test_nothing_outside_the_originals_folder_is_written(db_session, data_dir, tmp_path):
    project, notebook = _project(db_session)
    [(scan, data)] = _scans(db_session, project, notebook, 1, folder=tmp_path / "elsewhere")
    Path(scan.source_ref).unlink()
    drive = FakeDrive({"drive-0": data})

    _check(db_session, drive_client=drive)

    assert drive.downloads == []
    assert not Path(scan.source_ref).exists()
    assert "isn't in the originals folder" in scan.original_problem_note


def test_many_missing_at_once_are_reported_not_downloaded(db_session, data_dir):
    """Most likely the folder setting or the disk, not hundreds of
    deletions -- re-downloading would quietly fill the wrong folder."""
    project, notebook = _project(db_session)
    made = _scans(db_session, project, notebook, oc.MASS_MISSING_MIN)
    for scan, _ in made:
        Path(scan.source_ref).unlink()
    drive = FakeDrive({f"drive-{i}": data for i, (_, data) in enumerate(made)})

    result = _check(db_session, drive_client=drive)

    assert result.repairs_held
    assert drive.downloads == []
    assert result.missing == oc.MASS_MISSING_MIN


# --- pages held back ---


def _ready_project(db, tmp_path, count):
    project = Project(name="p", source_type="local", source_path_or_folder_id=str(tmp_path), credential_owner_id=add_user(db, OWNER).id)
    db.add(project)
    db.flush()
    notebook = Notebook(project_id=project.id, label="nb", sort_key="nb")
    db.add(notebook)
    db.flush()
    made = _scans(db, project, notebook, count, drive=False, folder=tmp_path / "scans", with_pages=True)
    return project, [scan for scan, _ in made]


class _FakeCliEngine:
    def __init__(self, owner_id=None):
        pass

    def transcribe_one(self, page, model=None):
        return {"lines": [{"n": 1, "text": "ok", "new_paragraph": True}], "uncertain": []}


def _transcription_on(monkeypatch):
    settings = Settings(transcription_enabled=True, batch_min_pages=1)
    monkeypatch.setattr("app.services.batch_submit.get_settings", lambda user_id=None: settings)
    monkeypatch.setattr("app.services.transcribe.get_settings", lambda user_id=None: settings)


def test_claude_p_skips_a_missing_original_and_carries_on(db_session, tmp_path, monkeypatch):
    """It used to raise out of the loop: the same page failed first on
    every tick and every page behind it waited forever."""
    from app.services.batch_submit import submit_ready_pages_via_cli

    _transcription_on(monkeypatch)
    monkeypatch.setattr("app.services.batch_submit.CliEngine", _FakeCliEngine)
    project, scans = _ready_project(db_session, tmp_path, 3)
    Path(scans[0].source_ref).unlink()

    result = submit_ready_pages_via_cli(db_session, project)

    assert (result["done"], result["skipped"]) == (2, 1)
    assert scans[0].original_problem == "missing"
    assert db_session.query(Page).filter_by(scan_id=scans[0].id).one().status == "ready"
    assert db_session.query(CliCallLog).count() == 2  # no call was made for the missing one


def test_pages_whose_original_has_a_problem_are_not_submitted(db_session, tmp_path, monkeypatch):
    from app.services.batch_submit import submit_ready_pages_via_cli

    _transcription_on(monkeypatch)
    monkeypatch.setattr("app.services.batch_submit.CliEngine", _FakeCliEngine)
    project, scans = _ready_project(db_session, tmp_path, 2)
    scans[0].original_problem = "changed"
    db_session.commit()

    result = submit_ready_pages_via_cli(db_session, project)

    assert (result["done"], result["skipped"]) == (1, 0)
    assert db_session.query(Page).filter_by(scan_id=scans[0].id).one().status == "ready"


class _RecordingBatchEngine:
    submitted = []

    def __init__(self, owner_id=None):
        pass

    def submit(self, pages, model):
        _RecordingBatchEngine.submitted.append([p.page_id for p in pages])
        return f"api-batch-{len(_RecordingBatchEngine.submitted)}"


def test_batch_submit_leaves_out_a_missing_original_up_front(db_session, tmp_path, monkeypatch):
    from app.services.batch_submit import submit_ready_pages

    _transcription_on(monkeypatch)
    _RecordingBatchEngine.submitted = []
    monkeypatch.setattr("app.services.batch_submit.BatchEngine", _RecordingBatchEngine)
    project, scans = _ready_project(db_session, tmp_path, 3)
    Path(scans[1].source_ref).unlink()

    result = submit_ready_pages(db_session, project, force=True)

    assert result["pages"] == 2
    assert scans[1].original_problem == "missing"
    assert db_session.query(Page).filter_by(scan_id=scans[1].id).one().status == "ready"


def test_a_batch_already_sent_is_kept_when_a_later_picture_fails(db_session, tmp_path, monkeypatch):
    """Pictures are made between batches. One that fails after a batch is
    already with Anthropic used to roll back the record of that batch:
    billed, never collected, its pages sent again."""
    from app.services.batch_submit import submit_ready_pages

    _transcription_on(monkeypatch)
    _RecordingBatchEngine.submitted = []
    monkeypatch.setattr("app.services.batch_submit.BatchEngine", _RecordingBatchEngine)
    monkeypatch.setattr("app.services.transcribe.MAX_BATCH_PAYLOAD_BYTES", 1)  # one page per batch
    project, scans = _ready_project(db_session, tmp_path, 3)
    Path(scans[2].source_ref).write_bytes(b"not a picture")

    with pytest.raises(OSError):
        submit_ready_pages(db_session, project, force=True)
    db_session.rollback()

    assert len(_RecordingBatchEngine.submitted) == 1
    assert db_session.query(Batch).count() == 1
    assert db_session.query(Page).filter_by(scan_id=scans[0].id).one().status == "submitted"


def test_vision_ocr_skips_a_page_whose_original_has_a_problem(db_session, tmp_path, monkeypatch):
    from app.worker import worker

    monkeypatch.setattr(worker, "get_settings", lambda user_id=None: Settings(google_vision_enabled=True))
    calls = []
    monkeypatch.setattr("app.services.vision_ocr.run_vision_ocr", lambda db, page, owner_id: calls.append(page.scan_id))
    project, scans = _ready_project(db_session, tmp_path, 2)
    scans[0].original_problem = "missing"
    db_session.commit()

    worker.run_vision_ocr_pending(db_session)

    assert calls == [scans[1].id]


def test_split_scoring_skips_a_missing_original_and_carries_on(db_session, tmp_path):
    from app.routers.scans import score_pending_scans

    project, notebook = _project(db_session, source_type="local")
    (gone, _), (kept, _) = _scans(db_session, project, notebook, 2, drive=False, folder=tmp_path / "scans")
    Path(gone.source_ref).unlink()

    score_pending_scans(db_session, notebook.id)

    assert gone.original_problem == "missing" and gone.split_score is None
    assert kept.split_score is not None
