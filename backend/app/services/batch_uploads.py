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
  to `ready` to be sent normally -- unless the API key has changed since
  the upload, since a key for another workspace can't see that one's
  batches, so not finding it there proves nothing;
- one that might be it can't be read (its results are gone), or the
  checks keep failing: there's no telling, and the upload becomes
  "unconfirmed". Its pages stay held and the admin banner offers to send
  them again (`resend_unconfirmed`) -- the admin's call, since that may
  mean paying for them twice.

An unconfirmed upload is checked again every hour (`RECHECK_EVERY`), the
same way, so fixing whatever stopped the checks settles it by itself.
Past `RESEND_AFTER` (Anthropic keeps results 29 days) there would be
nothing left to collect even if it did arrive, so its pages go back to
`ready` without asking, and the banner says so for a day. "Back to
ready" spends nothing by itself: the pages are sent the usual way, by
whichever engine the admin chose.

Every change of an upload's status is an UPDATE conditioned on the status
it expects, so the worker, a late answer to the upload itself, and a
click on the banner can't both settle the same upload.
"""
from __future__ import annotations

import hashlib
import logging
from datetime import datetime, timedelta

from sqlalchemy import and_, or_, update
from sqlalchemy.orm import Session

from app.timeutil import utcnow
from app.config import get_settings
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
# How often an upload there's no telling about is checked again.
RECHECK_EVERY = timedelta(hours=1)
# Anthropic deletes a batch's results 29 days after it was created, and
# an upload that arrived was created by CHECK_AFTER + CLOCK_SLACK after it
# started. Past this, holding its pages can't save anything.
RESULTS_KEPT = timedelta(days=29)
RESEND_AFTER = RESULTS_KEPT + CHECK_AFTER + CLOCK_SLACK
# How long the banner says that pages were sent again by themselves.
RESENT_NOTE_FOR = timedelta(days=1)

SENDING = "sending"  # written down, answer not known yet
UNCONFIRMED = "unconfirmed"  # can't tell whether it arrived: the admin decides
NOT_SENT = "not_sent"  # it never arrived (or its pages were sent again)


def key_fingerprint(owner_id: str | None) -> str:
    """Which Anthropic key an admin's uploads go out on, without keeping
    the key itself."""
    key = get_settings(owner_id).anthropic_api_key or ""
    return hashlib.sha256(key.encode()).hexdigest()[:16]


def record_upload(db: Session, project: Project, pages: list[PageInput], model: str) -> Batch:
    """Writes the upload down, with its pages held, and commits -- before
    it's sent, so neither a crash nor a lost answer can lose it."""
    batch = Batch(
        project_id=project.id,
        model=model,
        status=SENDING,
        submitted_at=utcnow(),
        settings={"key": key_fingerprint(project.credential_owner_id)},
    )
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


def note_unconfirmed(db: Session, batch: Batch, note: str, expected: str = SENDING) -> None:
    """Where things stand with an upload still waiting, for the banner."""
    db.execute(update(Batch).where(Batch.id == batch.id, Batch.status == expected).values(error=note))
    db.commit()


def forget_upload(db: Session, batch: Batch, note: str, expected: str = SENDING, **values) -> bool:
    """It never reached Anthropic (or its pages are being sent again): its
    pages go back to `ready`, its empty runs are removed, and the row
    stays as a record. False if it had already been settled."""
    if not _move(db, batch, expected, status=NOT_SENT, error=note, **values):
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


def resent_by_itself(batch: Batch) -> dict | None:
    """{"at": when, "pages": how many} if this upload's pages were sent
    again after RESEND_AFTER, for the banner's note."""
    resent = (batch.settings or {}).get("resent_by_itself")
    return {"at": datetime.fromisoformat(resent["at"]), "pages": resent["pages"]} if resent else None


def check_unconfirmed_uploads(db: Session, now: datetime | None = None) -> None:
    """The worker's check on every upload still waiting for an answer, and
    on the unconfirmed ones once an hour (see the module docstring)."""
    now = now or utcnow()
    waiting = (
        db.query(Batch)
        .filter(or_(and_(Batch.status == SENDING, Batch.submitted_at <= now - CHECK_AFTER), Batch.status == UNCONFIRMED))
        .order_by(Batch.submitted_at)
        .all()
    )
    for batch in waiting:
        expected = batch.status
        if expected == UNCONFIRMED:
            if now - batch.submitted_at >= RESEND_AFTER:
                _resend_by_itself(db, batch, now)
                continue
            checked = (batch.settings or {}).get("checked_at")
            if checked and now - datetime.fromisoformat(checked) < RECHECK_EVERY:
                continue
        try:
            _settle(db, batch, expected, now)
        except Exception as exc:
            db.rollback()
            log.exception("batch %s: couldn't check with Anthropic whether its upload arrived", batch.id)
            if expected == UNCONFIRMED:
                note_unconfirmed(db, batch, f"The last check with Anthropic failed (it checks again every hour): {exc}", expected=UNCONFIRMED)
            elif now - batch.submitted_at > GIVE_UP_AFTER:
                _cant_tell(db, batch, expected, f"Every check with Anthropic failed; the last: {exc}")
            else:
                note_unconfirmed(db, batch, f"Checking with Anthropic failed (it tries again every minute): {exc}")


def _settle(db: Session, batch: Batch, expected: str, now: datetime) -> None:
    _remember(db, batch, checked_at=now.isoformat())  # kept even if the check fails
    project = db.get(Project, batch.project_id)
    owner = project.credential_owner_id if project else None
    engine = BatchEngine(owner)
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
            if _move(db, batch, expected, status="submitted", api_batch_id=found["id"], error=None):
                db.commit()
                log.warning("batch %s: its upload had arrived after all, as %s -- collecting it", batch.id, found["id"])
            return
        not_ours.add(found["id"])  # so its results aren't downloaded again next time
        _remember(db, batch, not_ours=sorted(not_ours))

    if unfinished:
        if expected == SENDING and now - batch.submitted_at <= GIVE_UP_AFTER:
            note_unconfirmed(db, batch, f"{unfinished} batch(es) from that time may be it; it checks again once they finish.")
        else:
            _cant_tell(db, batch, expected, f"{unfinished} batch(es) from that time that may be it still haven't finished.")
        return
    if unreadable:
        _cant_tell(db, batch, expected, f"{unreadable} batch(es) from that time may be it, but their results are no longer available to check.")
        return
    if (batch.settings or {}).get("key") != key_fingerprint(owner):
        # An upload recorded before keys were noted counts as a change too.
        _cant_tell(
            db,
            batch,
            expected,
            "The Anthropic API key has changed since the upload, and the new one doesn't see a batch with these pages. "
            "A key for another workspace can't see that one's batches, so this doesn't show the upload never arrived.",
        )
        return
    if forget_upload(db, batch, "It never reached Anthropic, so its pages were sent again.", expected=expected):
        log.warning("batch %s: its upload never reached Anthropic -- %d page(s) back to ready", batch.id, len(ours))


def _resend_by_itself(db: Session, batch: Batch, now: datetime) -> None:
    """Past RESEND_AFTER: any results of this upload are gone, so holding
    its pages saves nothing. They go back to `ready` without asking."""
    pages = db.query(Run).filter_by(batch_id=batch.id).count()
    facts = {**(batch.settings or {}), "resent_by_itself": {"at": now.isoformat(), "pages": pages}}
    note = (
        f"Sent again by itself after {RESULTS_KEPT.days} days: by then Anthropic has deleted the results "
        "of any batch from that time, so there was nothing left to wait for."
    )
    if forget_upload(db, batch, note, expected=UNCONFIRMED, settings=facts):
        log.warning("batch %s: %d page(s) sent again by themselves after %d days of no telling", batch.id, pages, RESULTS_KEPT.days)


def _cant_tell(db: Session, batch: Batch, expected: str, reason: str) -> None:
    if expected == UNCONFIRMED:
        note_unconfirmed(db, batch, reason, expected=UNCONFIRMED)  # still no telling: just the latest reason
        log.info("batch %s: still can't tell whether its upload arrived: %s", batch.id, reason)
    elif _move(db, batch, SENDING, status=UNCONFIRMED, error=reason):
        db.commit()
        log.error("batch %s: can't tell whether its upload arrived: %s", batch.id, reason)


def _remember(db: Session, batch: Batch, **facts) -> None:
    """Notes on the upload in `batch.settings`. Only the worker writes
    them, so this needn't be conditional like a status change."""
    batch.settings = {**(batch.settings or {}), **facts}
    db.commit()


def _move(db: Session, batch: Batch, expected: str, **values) -> bool:
    """Changes the row only if it's still `expected`. Taking the write lock
    this way first is what keeps two settlers from both acting."""
    moved = db.execute(update(Batch).where(Batch.id == batch.id, Batch.status == expected).values(**values)).rowcount == 1
    if not moved:
        db.rollback()
    db.refresh(batch)
    return moved
