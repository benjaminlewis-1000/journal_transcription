"""Ingest: finds scans in a project's source (a Drive folder, downloaded
into <data dir>/originals/, or a local folder, read in place), groups them
into notebooks, hashes them for dedupe, and inserts `scans` rows. Never
moves, renames or deletes originals.

Called from the CLI (`journal ingest`), the auto-discovery watcher in
app/worker/worker.py on a timer, and -- via `app/services/ingest_run.py`'s
tracked wrapper -- a manually triggered ingest from the UI. `on_progress`
is how either of the latter two show a live phase/count; the CLI ignores
it and just gets the final list of new scans either way.
"""
from __future__ import annotations

import hashlib
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Callable

from sqlalchemy.orm import Session

from app.config import get_settings
from app.models import Notebook, NotebookPage, Page, Project, Scan
from app.services.naming import group_key, natural_sort_key
from app.services.notebook_pages import next_notebook_seq

IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".tif", ".tiff"}
STABLE_SECONDS = 30  # a file must be unchanged this long before ingest


@dataclass
class IngestProgress:
    phase: str  # listing | adding
    total_files: int | None = None
    processed_files: int = 0


@dataclass
class IngestOutcome:
    new_scans: list[Scan]
    # Filenames of already-ingested scans whose underlying source file
    # changed since last ingest -- a warning only. See Scan.content_changed_at.
    changed_files: list[str]


ProgressCallback = Callable[[IngestProgress], None]


def _pending_path(local_path: Path) -> Path:
    return local_path.with_name(local_path.name + ".pending")


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def originals_folder(project_id: str) -> Path:
    """Where a Drive project's downloaded originals live. Not a cache:
    page pictures are cut from these files on request, so they're the
    only copy of the pixels the app has (it was called cache/ until
    2026-12-17)."""
    return Path(get_settings().journal_data_dir) / "originals" / project_id


def _originals_dir(project: Project) -> Path:
    path = originals_folder(project.id)
    path.mkdir(parents=True, exist_ok=True)
    return path


def _get_or_create_notebook(db: Session, project: Project, label: str) -> Notebook:
    notebook = (
        db.query(Notebook).filter_by(project_id=project.id, sort_key=label).one_or_none()
    )
    if notebook is None:
        notebook = Notebook(project_id=project.id, label=label, sort_key=label, layout="single")
        db.add(notebook)
        db.flush()
    return notebook


def _ingest_one_file(
    db: Session,
    project: Project,
    notebook: Notebook,
    filename: str,
    local_path: Path,
    drive_file_id: str | None = None,
    drive_modified_time: str | None = None,
) -> Scan | None:
    file_hash = sha256_file(local_path)
    existing = db.query(Scan).filter_by(notebook_id=notebook.id, file_hash=file_hash).one_or_none()
    if existing is not None:
        return None  # already ingested (re-saved or duplicate scan)

    scan = Scan(
        notebook_id=notebook.id,
        filename=filename,
        source_ref=str(local_path),
        file_hash=file_hash,
        drive_file_id=drive_file_id,
        drive_modified_time=drive_modified_time,
    )
    db.add(scan)
    db.flush()
    return scan


def ingest_local_folder(db: Session, project: Project, on_progress: ProgressCallback | None = None) -> IngestOutcome:
    """Ingest from a local folder source. Originals are read in place and
    never moved; nothing is copied for the local-folder case since the
    files are already on a path the app can read directly -- which also
    means there's no "before" copy to preserve if one changes (see
    changed_files below): detection is hash-only, no before/after image.
    """
    root = Path(project.source_path_or_folder_id)
    new_scans: list[Scan] = []
    changed_files: list[str] = []

    if on_progress:
        on_progress(IngestProgress(phase="listing"))

    candidates = sorted(
        (p for p in root.rglob("*") if p.suffix.lower() in IMAGE_EXTENSIONS),
        key=lambda p: natural_sort_key(p.name),
    )
    total = len(candidates)
    if on_progress:
        on_progress(IngestProgress(phase="adding", total_files=total, processed_files=0))

    for i, path in enumerate(candidates, start=1):
        if not _is_stable(path):
            if on_progress:
                on_progress(IngestProgress(phase="adding", total_files=total, processed_files=i))
            continue  # half-written scan, skip until next ingest run
        label = (
            path.parent.name
            if project.grouping_rule == "subfolder"
            else group_key(path.name, project.grouping_rule)
        )
        notebook = _get_or_create_notebook(db, project, label)

        # A filename we've already ingested, now hashing differently,
        # means the file on disk changed since last ingest. Record the
        # new hash (so this doesn't re-flag every future run) and mark
        # it for a human to look at -- never touch the Page/transcription
        # that already exists for it.
        new_hash = sha256_file(path)
        existing_by_name = db.query(Scan).filter_by(notebook_id=notebook.id, filename=path.name).one_or_none()
        if existing_by_name is not None and existing_by_name.file_hash != new_hash:
            existing_by_name.file_hash = new_hash
            existing_by_name.content_changed_at = datetime.utcnow()
            changed_files.append(path.name)
            if on_progress:
                on_progress(IngestProgress(phase="adding", total_files=total, processed_files=i))
            continue

        scan = _ingest_one_file(db, project, notebook, path.name, path)
        if scan:
            new_scans.append(scan)
        if on_progress:
            on_progress(IngestProgress(phase="adding", total_files=total, processed_files=i))

    db.commit()
    return IngestOutcome(new_scans=new_scans, changed_files=changed_files)


def _is_stable(path: Path, stable_seconds: int = STABLE_SECONDS) -> bool:
    try:
        mtime = path.stat().st_mtime
    except FileNotFoundError:
        return False
    return (time.time() - mtime) >= stable_seconds


def _walk_drive_folder(client, folder_id: str, folder_name: str | None):
    """Yields (containing_folder_name, DriveFile) for every entry directly
    in `folder_id`, then recurses into each of its subfolders -- the
    Drive equivalent of `rglob` walking a local directory tree. Drive
    commonly organizes scans as one subfolder per journal rather than
    flat files in the configured root folder; a non-recursive listing
    would silently find 0 scans whenever that's the case (the subfolders
    themselves have no image extension, so they're just filtered out
    downstream with nothing to show for it).

    `client.list_files` returns both real files and folder entries (no
    mimeType filter) -- folder entries ride along harmlessly here since
    the image-extension filter in the caller drops them anyway.
    """
    for f in client.list_files(folder_id):
        yield folder_name, f
    for sub in client.list_folders(folder_id):
        yield from _walk_drive_folder(client, sub.id, sub.name)


def ingest_drive_folder(db: Session, project: Project, on_progress: ProgressCallback | None = None) -> IngestOutcome:
    from app.services.drive_client import DriveClient  # lazy import: no Drive deps needed for local-only setups

    client = DriveClient(project.credential_owner_id)
    originals_dir = _originals_dir(project)
    new_scans: list[Scan] = []
    changed_files: list[str] = []

    if on_progress:
        on_progress(IngestProgress(phase="listing"))

    entries = sorted(
        _walk_drive_folder(client, project.source_path_or_folder_id, folder_name=None),
        key=lambda entry: (entry[0] or "", natural_sort_key(entry[1].name)),
    )
    candidates = [(folder_name, f) for folder_name, f in entries if Path(f.name).suffix.lower() in IMAGE_EXTENSIONS]
    total = len(candidates)
    if on_progress:
        on_progress(IngestProgress(phase="adding", total_files=total, processed_files=0))

    # Whether this source has ANY real subfolder at all -- distinguishes
    # "a source organized into subfolders, with a few stray loose files
    # at the root" (those stray files fall back to filename-prefix
    # grouping below) from "a source that's entirely flat" (confirmed
    # live, 2026-12-14: with no separator before a scan counter, e.g.
    # "sixth0001.jpg", "sixth0002.jpg", ..., filename-prefix grouping
    # put every single file in its own notebook -- a flat source has
    # nothing to split by at all, so it's one notebook for the whole
    # project instead).
    any_subfoldered = any(folder_name for folder_name, _ in candidates)

    for i, (folder_name, drive_file) in enumerate(candidates, start=1):
        local_path = originals_dir / drive_file.name

        if project.grouping_rule == "subfolder":
            if folder_name:
                label = folder_name
            elif any_subfoldered:
                # A stray loose file among otherwise-subfoldered content
                # -- forced to "prefix" here, not project.grouping_rule:
                # group_key() in "subfolder" mode assumes the caller
                # already resolved a subfolder name and just passes it
                # straight through, so calling it with "subfolder" again
                # on a bare filename (no containing folder to use) would
                # return the filename completely unprocessed instead of
                # a real group.
                label = group_key(drive_file.name, "prefix")
            else:
                label = project.name
        else:
            label = group_key(drive_file.name, project.grouping_rule)
        notebook = _get_or_create_notebook(db, project, label)

        existing = db.query(Scan).filter_by(drive_file_id=drive_file.id).one_or_none()
        if existing is not None:
            if existing.notebook.project_id == project.id:
                # Already ingested by THIS project. If Drive's
                # modifiedTime hasn't moved, the downloaded copy is still
                # good -- nothing to do. If it has, this is an edit
                # since we last ingested it: stage the new bytes
                # alongside the live (old) file rather than overwriting
                # it, so a human can compare before deciding anything --
                # the Page/transcription already built from the old
                # content is left completely untouched either way.
                if existing.content_changed_at is None and existing.drive_modified_time != drive_file.modified_time:
                    client.download(drive_file.id, str(_pending_path(local_path)))
                    existing.drive_modified_time = drive_file.modified_time
                    existing.content_changed_at = datetime.utcnow()
                    changed_files.append(drive_file.name)
            else:
                # Already ingested by a DIFFERENT project (confirmed
                # live, 2026-12-14: a second project pointed at the same
                # Drive folder/file saw every file as "already ingested"
                # and silently skipped all of them, reporting "0 new
                # scans" with no explanation). Point this project's
                # notebook at whatever pages that other project's scan
                # has already produced, instead of re-ingesting and
                # re-paying for transcription -- see
                # app/services/notebook_pages.py. Nothing to point at
                # yet if that scan hasn't been through Split Review
                # (no Pages exist); picked up on a later tick once it
                # has, same as any other in-progress ingest.
                already_linked = {
                    np.page_id
                    for np in db.query(NotebookPage).filter_by(notebook_id=notebook.id).all()
                }
                for page in db.query(Page).filter_by(scan_id=existing.id).all():
                    if page.id in already_linked:
                        continue
                    db.add(NotebookPage(notebook_id=notebook.id, page_id=page.id, seq=next_notebook_seq(db, notebook.id)))
                    db.flush()
            if on_progress:
                on_progress(IngestProgress(phase="adding", total_files=total, processed_files=i))
            continue

        if not local_path.exists():
            client.download(drive_file.id, str(local_path))

        scan = _ingest_one_file(
            db, project, notebook, drive_file.name, local_path,
            drive_file_id=drive_file.id, drive_modified_time=drive_file.modified_time,
        )
        if scan:
            new_scans.append(scan)
        if on_progress:
            on_progress(IngestProgress(phase="adding", total_files=total, processed_files=i))

    db.commit()
    return IngestOutcome(new_scans=new_scans, changed_files=changed_files)


def ingest_project(db: Session, project: Project, on_progress: ProgressCallback | None = None) -> IngestOutcome:
    if project.source_type == "drive":
        return ingest_drive_folder(db, project, on_progress)
    return ingest_local_folder(db, project, on_progress)
