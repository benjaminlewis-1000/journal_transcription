"""Ingest: finds scans in a project's source (a Drive folder, downloaded
into <data dir>/originals/, or a local folder, read in place), groups them
into notebooks, hashes them for dedupe, and inserts `scans` rows. Never
moves, renames or deletes originals.

Called from the CLI (`journal ingest`), the auto-discovery watcher in
app/worker/worker.py on a timer, and -- via `app/services/ingest_run.py`'s
tracked wrapper -- a manually triggered ingest from the UI. `on_progress`
is how either of the latter two show a live phase/count; the CLI ignores
it and just gets the final list of new scans either way.

Two steps, so the database is never locked during the slow part (audit
#11; measured 2026-12-21: with the old one-transaction loop, every save
made while 30 new Drive files came in waited the full 5 s busy_timeout,
and half of them failed with "database is locked"):
1. Prepare, reading only: list the source, work out what each file needs,
   download and hash. Reads take no lock in SQLite.
2. Write what was found in short batches (`_Writer`, WRITE_BATCH files at
   a time): take the write lock first, re-check under it, insert, commit.
"""
from __future__ import annotations

import hashlib
import os
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Callable

from sqlalchemy import update
from sqlalchemy.orm import Session

from app.timeutil import utcnow
from app.config import SECRETS_DIR, get_settings
from app.models import Notebook, NotebookPage, Page, Project, Scan
from app.services.naming import group_key, natural_sort_key
from app.services.notebook_pages import next_notebook_seq

IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".tif", ".tiff"}
STABLE_SECONDS = 30  # a file must be unchanged this long before ingest
# Files prepared before each write to the database. Each write is one
# short transaction; nothing is locked between them, and a run stopped
# partway keeps everything written so far.
WRITE_BATCH = 50

# Local files found to be copies of a scan already ingested under another
# name: (project id, path) -> (size, mtime ns, sha256) as they were then.
# Per process, so each is read again once after a restart.
_KNOWN_DUPLICATES: dict[tuple[str, str], tuple[int, int, str]] = {}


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


def _local_name(drive_file) -> str:
    """`<Drive id>_<name>` for a new download. The id keeps two files with
    the same name in different Drive folders apart (audit #4: keyed by
    bare filename, the second notebook's scan pointed at the first one's
    image); the name is for whoever looks in the folder. Originals
    downloaded before 2026-12-21 keep their bare names: every scan
    records its own path (source_ref), and nothing reads meaning from it."""
    name = drive_file.name.replace("/", "_").replace("\\", "_")
    if len(name.encode()) > 150:  # stay well inside the 255-byte filename limit
        stem, ext = os.path.splitext(name)
        name = stem[:100] + ext
    return f"{drive_file.id}_{name}"


def _download(client, file_id: str, dest: Path) -> None:
    """Downloads to a temporary name and renames it into place only once
    it's complete, so a download cut short never leaves a partial file
    that looks like a finished original (audit #4)."""
    partial = dest.with_name(dest.name + ".part")
    client.download(file_id, str(partial))
    os.replace(partial, dest)


def _find_notebook(db: Session, project: Project, label: str) -> Notebook | None:
    return db.query(Notebook).filter_by(project_id=project.id, sort_key=label).one_or_none()


def _get_or_create_notebook(db: Session, project: Project, label: str) -> Notebook:
    notebook = _find_notebook(db, project, label)
    if notebook is None:
        notebook = Notebook(project_id=project.id, label=label, sort_key=label, layout="single")
        db.add(notebook)
        db.flush()
    return notebook


def _have_content(db: Session, project: Project, label: str, file_hash: str) -> bool:
    """Whether this notebook already has a scan with these exact bytes (a
    re-saved or duplicate scan). Read-only, so the prepare step can skip
    it without queuing a write every tick."""
    notebook = _find_notebook(db, project, label)
    return notebook is not None and db.query(Scan.id).filter_by(notebook_id=notebook.id, file_hash=file_hash).first() is not None


@dataclass
class _NewScan:
    label: str
    filename: str
    local_path: Path
    file_hash: str
    drive_file_id: str | None = None
    drive_modified_time: str | None = None
    source_size: int | None = None
    source_mtime_ns: int | None = None


@dataclass
class _ChangedScan:
    """An already-ingested scan whose source changed: `updates` are set on
    it along with content_changed_at. `once` (Drive): only while it isn't
    already flagged -- the staged new bytes wait for a human."""

    scan_id: str
    filename: str
    updates: dict
    once: bool = False


@dataclass
class _SeenScan:
    """A local file read again because its size or time changed, with the
    same bytes as before (touched, or copied back): just the new size and
    time are noted, so it isn't read again next time."""

    scan_id: str
    file_hash: str
    source_size: int
    source_mtime_ns: int


@dataclass
class _SharedScan:
    """A Drive file another project already ingested: this project's
    notebook points at that scan's pages (see notebook_pages.py)."""

    label: str
    scan_id: str


@dataclass
class _Writer:
    db: Session
    project: Project
    pending: list = field(default_factory=list)
    new_scans: list[Scan] = field(default_factory=list)
    changed_files: list[str] = field(default_factory=list)

    def add(self, item) -> None:
        self.pending.append(item)
        if len(self.pending) >= WRITE_BATCH:
            self.write()

    def write(self) -> None:
        """One short transaction for everything prepared so far."""
        if not self.pending:
            return
        batch, self.pending = self.pending, []
        db = self.db
        # A write first, so SQLite takes its write lock now and every read
        # below sees the current database: another ingest (the worker's,
        # or one started from the app) may have recorded the same file
        # while this one was downloading. Stitch does the same.
        db.execute(
            update(Project).where(Project.id == self.project.id).values(name=Project.name).execution_options(synchronize_session=False)
        )
        for item in batch:
            if isinstance(item, _NewScan):
                self._write_new(item)
            elif isinstance(item, _ChangedScan):
                self._write_changed(item)
            elif isinstance(item, _SeenScan):
                self._write_seen(item)
            else:
                self._write_shared(item)
        db.commit()

    def _write_new(self, item: _NewScan) -> None:
        db = self.db
        if item.drive_file_id and db.query(Scan.id).filter_by(drive_file_id=item.drive_file_id).first() is not None:
            return  # another ingest recorded it meanwhile
        notebook = _get_or_create_notebook(db, self.project, item.label)
        if db.query(Scan.id).filter_by(notebook_id=notebook.id, file_hash=item.file_hash).first() is not None:
            return  # already ingested (re-saved or duplicate scan)
        scan = Scan(
            notebook_id=notebook.id,
            filename=item.filename,
            source_ref=str(item.local_path),
            file_hash=item.file_hash,
            drive_file_id=item.drive_file_id,
            drive_modified_time=item.drive_modified_time,
            source_size=item.source_size,
            source_mtime_ns=item.source_mtime_ns,
        )
        db.add(scan)
        db.flush()  # autoflush is off: the checks above must see it for the next file
        self.new_scans.append(scan)

    def _write_changed(self, item: _ChangedScan) -> None:
        scan = self.db.get(Scan, item.scan_id, populate_existing=True)  # as it is now, not as this session last saw it
        if scan is None or (item.once and scan.content_changed_at is not None):
            return
        if all(getattr(scan, column) == value for column, value in item.updates.items()):
            return  # recorded meanwhile
        for column, value in item.updates.items():
            setattr(scan, column, value)
        scan.content_changed_at = utcnow()
        self.changed_files.append(item.filename)

    def _write_seen(self, item: _SeenScan) -> None:
        scan = self.db.get(Scan, item.scan_id, populate_existing=True)
        if scan is not None and scan.file_hash == item.file_hash:  # not changed meanwhile
            scan.source_size, scan.source_mtime_ns = item.source_size, item.source_mtime_ns

    def _write_shared(self, item: _SharedScan) -> None:
        # Confirmed live, 2026-12-14: a second project pointed at the same
        # Drive folder/file saw every file as "already ingested" and
        # silently skipped all of them, reporting "0 new scans" with no
        # explanation. Point this project's notebook at whatever pages
        # that other project's scan has already produced, instead of
        # re-ingesting and re-paying for transcription. Nothing to point
        # at yet if that scan hasn't been through Split Review (no Pages
        # exist); picked up on a later tick once it has.
        db = self.db
        notebook = _get_or_create_notebook(db, self.project, item.label)
        already_linked = {row.page_id for row in db.query(NotebookPage.page_id).filter_by(notebook_id=notebook.id)}
        for page in db.query(Page).filter_by(scan_id=item.scan_id).all():
            if page.id in already_linked:
                continue
            db.add(NotebookPage(notebook_id=notebook.id, page_id=page.id, seq=next_notebook_seq(db, notebook.id)))
            db.flush()


class LocalFolderRefused(ValueError):
    """A local-folder project pointed at a folder it mustn't read."""


def check_local_folder(path: str) -> None:
    """Refuses a folder inside the app's data folder (its database,
    settings, every project's downloaded originals) or the secrets folder,
    or one that holds either: ingest reads every folder below the one it's
    given. Any admin could otherwise point a project at another admin's
    scans and ingest them (audit #35). Any other folder is allowed."""
    folder = Path(path).expanduser().resolve()
    protected = (
        ("the app's data folder", Path(get_settings().journal_data_dir).expanduser().resolve()),
        ("the secrets folder", SECRETS_DIR.resolve()),
    )
    for what, root in protected:
        if folder.is_relative_to(root) or root.is_relative_to(folder):
            raise LocalFolderRefused(f"A local folder can't be inside {what}, or hold it. Put the scans in a folder of their own.")


def ingest_local_folder(db: Session, project: Project, on_progress: ProgressCallback | None = None) -> IngestOutcome:
    """Ingest from a local folder source. Originals are read in place and
    never moved; nothing is copied for the local-folder case since the
    files are already on a path the app can read directly -- which also
    means there's no "before" copy to preserve if one changes (see
    changed_files below): detection is hash-only, no before/after image.
    A file is read (hashed) again only when its size or modified time
    differs from when it last was (audit #16).
    """
    check_local_folder(project.source_path_or_folder_id)  # again, for a project saved before the rule
    root = Path(project.source_path_or_folder_id)
    writer = _Writer(db, project)

    if on_progress:
        on_progress(IngestProgress(phase="listing"))

    candidates = sorted(
        (p for p in root.rglob("*") if p.suffix.lower() in IMAGE_EXTENSIONS),
        key=lambda p: natural_sort_key(p.name),
    )
    total = len(candidates)
    if on_progress:
        on_progress(IngestProgress(phase="adding", total_files=total, processed_files=0))

    # The project's notebooks and scans, in one read each rather than two
    # queries per file every minute (audit #45). A notebook or scan this
    # run adds isn't in them, which is fine: each file comes up once, and
    # the writer finds or makes a new scan's notebook itself.
    notebooks = {nb.sort_key: nb for nb in db.query(Notebook).filter_by(project_id=project.id)}
    scans_by_name = {
        (scan.notebook_id, scan.filename): scan
        for scan in db.query(Scan).join(Notebook, Scan.notebook_id == Notebook.id).filter(Notebook.project_id == project.id)
    }

    for i, path in enumerate(candidates, start=1):
        # Taken before the file is read, so a change made while it's being
        # read shows as a new size or time next run rather than being missed.
        stat = _stable_stat(path)
        if stat is not None:
            label = (
                path.parent.name
                if project.grouping_rule == "subfolder"
                else group_key(path.name, project.grouping_rule)
            )
            notebook = notebooks.get(label)
            existing_by_name = scans_by_name.get((notebook.id, path.name)) if notebook else None
            seen = (stat.st_size, stat.st_mtime_ns)
            if existing_by_name is not None:
                # Read only if its size or time changed (audit #16): reading
                # every file every minute doesn't scale to a large collection.
                if (existing_by_name.source_size, existing_by_name.source_mtime_ns) != seen:
                    new_hash = sha256_file(path)
                    if existing_by_name.file_hash != new_hash:
                        # A filename we've already ingested, now hashing
                        # differently, means the file on disk changed since
                        # last ingest. Record the new hash (so this doesn't
                        # re-flag every future run) and mark it for a human to
                        # look at -- never touch the Page/transcription that
                        # already exists for it.
                        updates = {"file_hash": new_hash, "source_size": seen[0], "source_mtime_ns": seen[1]}
                        writer.add(_ChangedScan(existing_by_name.id, path.name, updates))
                    else:
                        writer.add(_SeenScan(existing_by_name.id, new_hash, *seen))
            else:
                # A copy of a scan ingested under another name gets no row of
                # its own, so what it hashed to is remembered here rather than
                # it being read again every minute -- and still checked against
                # the database each time, in case that scan has gone.
                key = (project.id, str(path))
                known = _KNOWN_DUPLICATES.get(key)
                new_hash = known[2] if known is not None and known[:2] == seen else sha256_file(path)
                if _have_content(db, project, label, new_hash):
                    _KNOWN_DUPLICATES[key] = (*seen, new_hash)
                else:
                    _KNOWN_DUPLICATES.pop(key, None)
                    writer.add(_NewScan(label, path.name, path, new_hash, source_size=seen[0], source_mtime_ns=seen[1]))
        if on_progress:
            on_progress(IngestProgress(phase="adding", total_files=total, processed_files=i))

    writer.write()
    return IngestOutcome(new_scans=writer.new_scans, changed_files=writer.changed_files)


def _stable_stat(path: Path, stable_seconds: int = STABLE_SECONDS) -> os.stat_result | None:
    """The file's stat, or None when it's gone or was written to too
    recently: a half-written scan waits until a later run."""
    try:
        stat = path.stat()
    except FileNotFoundError:
        return None
    return stat if (time.time() - stat.st_mtime) >= stable_seconds else None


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


def _needs_pointers(db: Session, project: Project, label: str, scan_id: str) -> bool:
    """Read-only: whether pointing this project at another project's scan
    would change anything (see _Writer._write_shared)."""
    notebook = _find_notebook(db, project, label)
    if notebook is None:
        return True
    page_ids = {row.id for row in db.query(Page.id).filter_by(scan_id=scan_id)}
    linked = {row.page_id for row in db.query(NotebookPage.page_id).filter_by(notebook_id=notebook.id)}
    return bool(page_ids - linked)


def ingest_drive_folder(db: Session, project: Project, on_progress: ProgressCallback | None = None) -> IngestOutcome:
    from app.services.drive_client import DriveClient  # lazy import: no Drive deps needed for local-only setups

    client = DriveClient(project.credential_owner_id)
    originals_dir = _originals_dir(project)
    writer = _Writer(db, project)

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

    # Every Drive file any project has already ingested, in one read rather
    # than one per file.
    known = {
        row.drive_file_id: row
        for row in db.query(
            Scan.id, Scan.drive_file_id, Scan.drive_modified_time, Scan.content_changed_at, Scan.source_ref, Notebook.project_id
        )
        .join(Notebook, Scan.notebook_id == Notebook.id)
        .filter(Scan.drive_file_id.isnot(None))
    }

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

        existing = known.get(drive_file.id)
        if existing is not None:
            if existing.project_id == project.id:
                # Already ingested by THIS project. If Drive's
                # modifiedTime hasn't moved, the downloaded copy is still
                # good -- nothing to do. If it has, this is an edit
                # since we last ingested it: stage the new bytes
                # alongside the live (old) file rather than overwriting
                # it, so a human can compare before deciding anything --
                # the Page/transcription already built from the old
                # content is left completely untouched either way.
                if existing.content_changed_at is None and existing.drive_modified_time != drive_file.modified_time:
                    _download(client, drive_file.id, _pending_path(Path(existing.source_ref)))
                    writer.add(
                        _ChangedScan(existing.id, drive_file.name, {"drive_modified_time": drive_file.modified_time}, once=True)
                    )
            elif _needs_pointers(db, project, label, existing.id):
                writer.add(_SharedScan(label, existing.id))
        else:
            local_path = originals_dir / _local_name(drive_file)
            if not local_path.exists():
                _download(client, drive_file.id, local_path)
            file_hash = sha256_file(local_path)
            if not _have_content(db, project, label, file_hash):
                writer.add(_NewScan(label, drive_file.name, local_path, file_hash, drive_file.id, drive_file.modified_time))
        if on_progress:
            on_progress(IngestProgress(phase="adding", total_files=total, processed_files=i))

    writer.write()
    return IngestOutcome(new_scans=writer.new_scans, changed_files=writer.changed_files)


def ingest_project(db: Session, project: Project, on_progress: ProgressCallback | None = None) -> IngestOutcome:
    if project.source_type == "drive":
        return ingest_drive_folder(db, project, on_progress)
    return ingest_local_folder(db, project, on_progress)
