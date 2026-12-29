"""Watches the scans' originals -- the only copy of the pixels the app has
(every page picture is cut from one, see page_image.py). The worker runs
`check_originals` every tick; `cli check-originals` runs it on demand.

Each run:
1. Every scan's original must exist. One that doesn't is marked
   "missing" at once. This is just a stat per scan, a few milliseconds.
2. Originals are re-hashed against the sha256 recorded at ingest
   (Scan.file_hash) on a rolling basis: each about once per VERIFY_EVERY,
   one already in trouble every RECHECK_PROBLEM_EVERY, and one that has
   just reappeared at once. Hashing stops after HASH_BUDGET_SECONDS so a
   large collection never stalls the worker; the rest wait for the next
   tick. A mismatch is "changed".
3. A Drive scan with a problem is downloaded again into a temporary file
   beside it, which replaces the original only if its sha256 is the one
   ingested. Otherwise (edited or deleted in Drive since, or Drive
   unreachable) it's left for a person, with the reason in
   Scan.original_problem_note. Tried again every REPAIR_RETRY_EVERY.
   Local-folder scans are only reported: there's nowhere to fetch them
   from.

When many originals go missing at once (see too_many_missing), nothing is
re-downloaded. That is far more likely a wrong JOURNAL_ORIGINALS_DIR or an
unmounted disk than hundreds of separate deletions, and quietly filling the
wrong folder from Drive would hide it.

Pages whose scan has a problem are left out of transcription and Vision
OCR (batch_submit.py, worker.py), and the admin banner lists them
(setup_check.py).
"""
from __future__ import annotations

import logging
import os
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable

from sqlalchemy.orm import Session

from app.timeutil import utcnow
from app.models import Scan
from app.services.ingest import originals_folder, sha256_file

log = logging.getLogger("journal.originals")

MISSING = "missing"
CHANGED = "changed"

VERIFY_EVERY = timedelta(hours=24)
RECHECK_PROBLEM_EVERY = timedelta(minutes=10)
REPAIR_RETRY_EVERY = timedelta(hours=6)
HASH_BUDGET_SECONDS = 5.0
REPAIRS_PER_RUN = 20
MASS_MISSING_MIN = 20
MASS_MISSING_FRACTION = 0.25

_NOTES = {
    MISSING: "The file isn't there.",
    CHANGED: "The file is there, but it isn't the one that was ingested (its sha256 differs).",
}
LOCAL_NOTE = "A local-folder scan: put the file back at {path} (from backup, or the original source)."


@dataclass
class CheckResult:
    newly_missing: list[str] = field(default_factory=list)
    newly_changed: list[str] = field(default_factory=list)
    cleared: list[str] = field(default_factory=list)
    repaired: list[str] = field(default_factory=list)
    hashed: int = 0
    not_yet_hashed: int = 0  # due, but over this run's budget
    repairs_held: bool = False
    missing: int = 0
    changed: int = 0
    total: int = 0


def too_many_missing(missing: int, total: int) -> bool:
    return missing >= MASS_MISSING_MIN and missing >= MASS_MISSING_FRACTION * total


def mark_missing(scan: Scan) -> None:
    """For a reader that found the file gone before the check did."""
    if scan.original_problem != MISSING:
        _set_problem(scan, MISSING)


def check_originals(
    db: Session,
    hash_budget_seconds: float | None = HASH_BUDGET_SECONDS,
    full: bool = False,
    repair: bool = True,
    now: datetime | None = None,
    drive_client: Callable[[str | None], object] | None = None,
) -> CheckResult:
    """`hash_budget_seconds=None` hashes everything due; `full` makes every
    original due now. `drive_client(owner_id)` builds the client a repair
    downloads with (DriveClient by default)."""
    now = now or utcnow()
    result = CheckResult()
    rows = db.query(Scan.id, Scan.source_ref, Scan.original_problem, Scan.original_checked_at).all()
    result.total = len(rows)

    due: list[tuple[int, datetime, str]] = []
    for scan_id, ref, problem, checked_at in rows:
        if not os.path.isfile(ref):
            if problem != MISSING:
                scan = db.get(Scan, scan_id)
                _set_problem(scan, MISSING)
                result.newly_missing.append(scan.filename)
                log.error("original missing: %s (scan %s) -- its pages are held back until it's restored", ref, scan_id)
            continue
        if problem == MISSING:
            due.append((0, datetime.min, scan_id))  # back again: hash it before trusting it
        elif full or checked_at is None:
            due.append((1, checked_at or datetime.min, scan_id))
        elif checked_at <= now - (VERIFY_EVERY if problem is None else RECHECK_PROBLEM_EVERY):
            due.append((1, checked_at, scan_id))
    due.sort()

    deadline = None if hash_budget_seconds is None else time.monotonic() + hash_budget_seconds
    for i, (_, _, scan_id) in enumerate(due):
        if deadline is not None and time.monotonic() >= deadline:
            result.not_yet_hashed = len(due) - i
            break
        scan = db.get(Scan, scan_id)
        _hash_one(scan, now, result)

    if repair:
        _repair_from_drive(db, now, result, drive_client)

    db.commit()
    result.missing = db.query(Scan).filter_by(original_problem=MISSING).count()
    result.changed = db.query(Scan).filter_by(original_problem=CHANGED).count()
    return result


def _hash_one(scan: Scan, now: datetime, result: CheckResult) -> None:
    try:
        digest = sha256_file(Path(scan.source_ref))
    except FileNotFoundError:
        return  # gone since the stat above; the next run marks it
    result.hashed += 1
    scan.original_checked_at = now
    if digest == scan.file_hash:
        if scan.original_problem is not None:
            log.warning("original OK again: %s (scan %s, was %s)", scan.source_ref, scan.id, scan.original_problem)
            result.cleared.append(scan.filename)
            _clear(scan)
    elif scan.original_problem != CHANGED:
        _set_problem(scan, CHANGED)
        result.newly_changed.append(scan.filename)
        log.error("original changed: %s (scan %s) -- its sha256 no longer matches; its pages are held back", scan.source_ref, scan.id)


def _repair_from_drive(db: Session, now: datetime, result: CheckResult, drive_client) -> None:
    db.flush()  # the app's sessions don't autoflush: the query must see what this run just marked
    troubled = db.query(Scan).filter(Scan.original_problem.isnot(None)).all()
    missing = sum(1 for scan in troubled if scan.original_problem == MISSING)
    if too_many_missing(missing, result.total):
        result.repairs_held = True
        log.error(
            "%d of %d originals are missing at once -- not re-downloading any: check that JOURNAL_ORIGINALS_DIR "
            "points at the right folder and its disk is mounted",
            missing,
            result.total,
        )
        return

    due = [
        scan
        for scan in troubled
        if scan.drive_file_id
        and (scan.original_repair_tried_at is None or scan.original_repair_tried_at <= now - REPAIR_RETRY_EVERY)
    ]
    if not due:
        return
    if drive_client is None:
        from app.services.drive_client import DriveClient

        drive_client = DriveClient
    clients: dict[str | None, object] = {}
    for scan in due[:REPAIRS_PER_RUN]:
        if _repair_one(scan, now, clients, drive_client):
            result.repaired.append(scan.filename)


def _repair_one(scan: Scan, now: datetime, clients: dict, drive_client) -> bool:
    scan.original_repair_tried_at = now
    target = Path(scan.source_ref)
    root = originals_folder("_").parent
    if not os.path.realpath(target).startswith(os.path.realpath(root) + os.sep):
        scan.original_problem_note = f"{_NOTES[scan.original_problem]} It isn't in the originals folder, so it wasn't re-downloaded."
        return False

    temp = target.with_name(f".{target.name}.repair-{uuid.uuid4().hex[:8]}")
    owner_id = scan.notebook.project.credential_owner_id
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        if owner_id not in clients:
            clients[owner_id] = drive_client(owner_id)
        clients[owner_id].download(scan.drive_file_id, str(temp))
        if sha256_file(temp) != scan.file_hash:
            scan.original_problem_note = (
                f"{_NOTES[scan.original_problem]} Drive's copy isn't the file that was ingested either (edited or "
                f"replaced in Drive since?), so it wasn't used. Restore {target.name} from backup."
            )
            log.error("original %s: Drive's copy doesn't match the ingested sha256 -- not replaced", target)
            return False
        os.replace(temp, target)
    except Exception as exc:
        scan.original_problem_note = (
            f"{_NOTES[scan.original_problem]} Couldn't re-download it from Drive ({exc}). Restore {target.name} from backup."
        )
        log.error("original %s: re-download from Drive failed: %s", target, exc)
        return False
    finally:
        temp.unlink(missing_ok=True)

    log.warning("original %s was %s -- re-downloaded from Drive, sha256 matches", target, scan.original_problem)
    _clear(scan)
    scan.original_checked_at = now
    return True


def _set_problem(scan: Scan, problem: str) -> None:
    scan.original_problem = problem
    note = _NOTES[problem]
    if not scan.drive_file_id:
        note = f"{note} {LOCAL_NOTE.format(path=scan.source_ref)}"
    scan.original_problem_note = note
    scan.original_repair_tried_at = None  # a new problem gets a repair attempt straight away


def _clear(scan: Scan) -> None:
    scan.original_problem = None
    scan.original_problem_note = None
    scan.original_repair_tried_at = None
