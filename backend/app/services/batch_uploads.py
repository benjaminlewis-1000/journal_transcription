"""Batch API uploads whose outcome isn't known, settled without paying
twice (audit #26).

An upload is written down (`record_upload`, status "sending") and
committed *before* it's sent, with its pages held as `submitted`. If
Anthropic's answer never arrives -- a timeout, a dropped connection, a
server error, a crash -- the row stays "sending", and nothing sends those
pages again. Once the upload can't still be under way
(`CHECK_AFTER`), the worker asks Anthropic which batches were created
around then (`check_unconfirmed_uploads`; listing and downloading results
are both free) and compares each one's page IDs with the upload's:

- one has exactly these pages: it's this upload, and it's collected as usual;
- none does (or there are none): it never arrived, and the pages go back
  to `ready` to be sent normally;
- one that might be it can't be read (its results are gone): there's no
  telling, so the pages stay held and the admin banner offers to send
  them again (`resend_unconfirmed`) -- the admin's call, since that may
  mean paying for them twice.

Every change of an upload's status is an UPDATE conditioned on the status
it expects, so the worker, a late answer to the upload itself, and a
click on the banner can't both settle the same upload.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta

from sqlalchemy import update
from sqlalchemy.orm import Session

from app.models import Batch, Page, Project, Run
from app.services.transcribe import BatchEngine, PageInput

log = logging.getLogger(__name__)

# An upload gives up after BatchEngine.SUBMIT_TIMEOUT_SECONDS (10 minutes),
# but Anthropic may still be finishing a batch it was receiving then. By
# this long after the upload started, it's there or it never will be.
CHECK_AFTER = timedelta(minutes=30)
# Anthropic's clock and this server's may disagree by a little.
CLOCK_SLACK = timedelta(minutes=5)
# Anthropic ends every batch within 24 hours, so a batch that might be
# this upload has finished, and can be read, by now. Past this, there's
# no telling -- including when every check has failed (a revoked key).
GIVE_UP_AFTER = timedelta(hours=26)

SENDING = "sending"  # written down, answer not known yet
UNCONFIRMED = "unconfirmed"  # can't tell whether it arrived: the admin decides
NOT_SENT = "not_sent"  # it never arrived (or the admin sent its pages again)


def record_upload(db: Session, project: Project, pages: list[PageInput], model: str) -> Batch:
    """Writes the upload down, with its pages held, and commits -- before
    it's sent, so neither a crash nor a lost answer can lose it."""
    batch = Batch(project_id=project.id, model=model, status=SENDING, submitted_at=datetime.utcnow())
    db.add(batch)
    db.flush()
    for page_input in pages:
        page = db.get(Page, page_input.page_id)
        page.status = "submitted"
        db.add(Run(page_id=page.id, batch_id=batch.id, engine="batch", model=model, raw_json={}))
    db.commit()
    return batch


def confirm_upload(db: Session, batch: Batch, api_batch_id: str) -> bool:
    """Anthropic accepted the upload. False when the answer came so late
    that the upload had already been settled another way."""
    if not _move(db, batch, SENDING, status="submitted", api_batch_id=api_batch_id, error=None):
        log.error("batch %s: Anthropic's answer (%s) came after the upload was already settled", batch.id, api_batch_id)
        return False
    db.commit()
    return True


def note_unconfirmed(db: Session, batch: Batch, note: str) -> None:
    """Where things stand with an upload still waiting, for the banner."""
    db.execute(update(Batch).where(Batch.id == batch.id, Batch.status == SENDING).values(error=note))
    db.commit()


def forget_upload(db: Session, batch: Batch, note: str, expected: str = SENDING) -> bool:
    """It never reached Anthropic (or the admin chose to send it again):
    its pages go back to `ready`, its empty runs are removed, and the row
    stays as a record. False if it had already been settled."""
    if not _move(db, batch, expected, status=NOT_SENT, error=note):
        return False
    for run in db.query(Run).filter_by(batch_id=batch.id).all():
        page = db.get(Page, run.page_id, populate_existing=True)
        newest = db.query(Run).filter_by(page_id=run.page_id).order_by(Run.created_at.desc()).first()
        if page is not None and page.status == "submitted" and newest is not None and newest.id == run.id:
            page.status = "ready"
        db.delete(run)
    db.commit()
    return True


def resend_unconfirmed(db: Session, batch: Batch) -> int | None:
    """The banner's "Send them again": the pages of an upload there's no
    telling about go back to `ready`. None if it isn't one any more."""
    pages = db.query(Run).filter_by(batch_id=batch.id).count()
    if not forget_upload(db, batch, "Sent again by hand: there was no telling whether it had arrived.", expected=UNCONFIRMED):
        return None
    log.warning("batch %s: %d page(s) sent again by hand", batch.id, pages)
    return pages


def check_unconfirmed_uploads(db: Session, now: datetime | None = None) -> None:
    """The worker's check on every upload still waiting for an answer
    (see the module docstring)."""
    now = now or datetime.utcnow()
    waiting = db.query(Batch).filter(Batch.status == SENDING, Batch.submitted_at <= now - CHECK_AFTER).order_by(Batch.submitted_at).all()
    for batch in waiting:
        try:
            _settle(db, batch, now)
        except Exception as exc:
            db.rollback()
            log.exception("batch %s: couldn't check with Anthropic whether its upload arrived", batch.id)
            if now - batch.submitted_at > GIVE_UP_AFTER:
                _cant_tell(db, batch, f"Every check with Anthropic failed; the last: {exc}")
            else:
                note_unconfirmed(db, batch, f"Checking with Anthropic failed (it tries again every minute): {exc}")


def _settle(db: Session, batch: Batch, now: datetime) -> None:
    project = db.get(Project, batch.project_id)
    engine = BatchEngine(project.credential_owner_id if project else None)
    ours = {run.page_id for run in batch.runs}
    latest = batch.submitted_at + CHECK_AFTER + CLOCK_SLACK
    recorded = {api_id for (api_id,) in db.query(Batch.api_batch_id).filter(Batch.api_batch_id.isnot(None))}
    not_ours = set((batch.settings or {}).get("not_ours", []))
    unfinished = unreadable = 0
    for found in engine.batches_created_since(batch.submitted_at - CLOCK_SLACK):
        if found["created_at"] > latest or found["id"] in recorded or found["id"] in not_ours:
            continue
        if found["requests"] != len(ours):
            continue  # a different number of pages: not this upload
        if not found["ended"]:
            unfinished += 1
            continue
        if found["archived"]:
            unreadable += 1
            continue
        if engine.result_ids(found["id"]) == ours:
            if _move(db, batch, SENDING, status="submitted", api_batch_id=found["id"], error=None):
                db.commit()
                log.warning("batch %s: its upload had arrived after all, as %s -- collecting it", batch.id, found["id"])
            return
        not_ours.add(found["id"])  # so its results aren't downloaded again next minute
        batch.settings = {**(batch.settings or {}), "not_ours": sorted(not_ours)}
        db.commit()

    if unfinished:
        if now - batch.submitted_at > GIVE_UP_AFTER:
            _cant_tell(db, batch, f"{unfinished} batch(es) from that time that may be it still haven't finished.")
        else:
            note_unconfirmed(db, batch, f"{unfinished} batch(es) from that time may be it; it checks again once they finish.")
        return
    if unreadable:
        _cant_tell(db, batch, f"{unreadable} batch(es) from that time may be it, but their results are no longer available to check.")
        return
    if forget_upload(db, batch, "It never reached Anthropic, so its pages were sent again."):
        log.warning("batch %s: its upload never reached Anthropic -- %d page(s) back to ready", batch.id, len(ours))


def _cant_tell(db: Session, batch: Batch, reason: str) -> None:
    if _move(db, batch, SENDING, status=UNCONFIRMED, error=reason):
        db.commit()
        log.error("batch %s: can't tell whether its upload arrived: %s", batch.id, reason)


def _move(db: Session, batch: Batch, expected: str, **values) -> bool:
    """Changes the row only if it's still `expected`. Taking the write lock
    this way first is what keeps two settlers from both acting."""
    moved = db.execute(update(Batch).where(Batch.id == batch.id, Batch.status == expected).values(**values)).rowcount == 1
    if not moved:
        db.rollback()
    db.refresh(batch)
    return moved
