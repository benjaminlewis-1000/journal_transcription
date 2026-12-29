import logging
import os
from datetime import datetime

from fastapi import APIRouter, Depends, Header, HTTPException
from fastapi.responses import FileResponse, Response
from sqlalchemy import update
from sqlalchemy.orm import Session

from app.auth import CurrentUser, require_project_role
from app.db import get_db
from app.models import Notebook, NotebookPage, OcrRun, Page, PageText, Project, Scan
from app.schemas import ApproveSplitBody, LayoutFix, RotationFix, SplitFix
from app.services.naming import natural_sort_key
from app.services.notebook_pages import close_seq_gaps, insert_seq_for_scan
from app.services.originals_check import mark_missing
from app.services.page_image import (
    OriginalMissingError,
    open_original,
    original_size,
    plain_jpeg_file,
    scan_preview_etag,
    scan_preview_jpeg,
    single_page_crop,
    spread_page_crops,
)
from app.services.split import SPLIT_ALGORITHM_VERSION, score_split

log = logging.getLogger("journal.scans")

router = APIRouter(prefix="/projects/{project_id}/scans", tags=["scans"])


def _get_scan_in_project(db: Session, project_id: str, scan_id: str) -> Scan:
    """The scan, or 404 if it doesn't exist *or* belongs to a different
    project than the route's own `project_id`. require_project_role only
    checks membership of the path's project; without this, an editor of
    one project could act on another project's scan by sending its ID
    (audit 2026-12-15 #6 -- approve-split and fix-split had no check at
    all). A foreign scan gets the same 404 as a missing one, so the
    response doesn't confirm the ID exists. Same pattern as pages.py's
    _get_page_in_project; every scan lookup in this router goes through
    here rather than repeating the check inline.
    """
    scan = db.get(Scan, scan_id)
    if scan is None or scan.notebook.project_id != project_id:
        raise HTTPException(status_code=404)
    return scan


@router.get("/split-queue")
def split_queue(
    project_id: str,
    notebook_id: str | None = None,
    current: CurrentUser = Depends(require_project_role("editor")),
    db: Session = Depends(get_db),
):
    """Everything still needing a human look before its pages can ever
    be submitted for real transcription (see Scan.human_reviewed) --
    spread scans with a split line to confirm, worst score first, *and*
    single-page scans that were auto-turned into a Page with zero human
    involvement (a rotated page, or a spread the algorithm missed, can
    hide in there just as easily as a bad split can).

    Unified across every notebook in the project by default -- same
    reasoning as pages.py's review_queue: an admin reviewing splits
    shouldn't have to open each notebook in turn to find what's pending.
    `notebook_id` narrows to one journal when that's actually wanted.
    """
    # human_reviewed, not split_status == "pending": every current code
    # path sets split_status to "pending" the instant a spread scan is
    # (re-)scored, so in principle the two should agree -- but confirmed
    # live (2026-12-14): a batch of legacy spread scans had
    # split_status="auto" (a value score_pending_scans/fix_layout only
    # ever assign to non-spread scans) with human_reviewed still False,
    # predating whatever set that combination before this review
    # workflow settled into its current shape. Those scans' pages sat at
    # status="ready" forever with no way to ever reach this queue.
    # human_reviewed is the thing that actually gates submission (see
    # _gather_submittable_pages), so it's the right thing to query on.
    spreads_q = (
        db.query(Scan)
        .join(Notebook, Scan.notebook_id == Notebook.id)
        .filter(Notebook.project_id == project_id, Scan.is_spread.is_(True), Scan.human_reviewed.is_(False))
    )
    singles_q = (
        db.query(Scan)
        .join(Notebook, Scan.notebook_id == Notebook.id)
        .filter(Notebook.project_id == project_id, Scan.is_spread.is_(False), Scan.human_reviewed.is_(False))
        .filter(Scan.split_score.isnot(None))
    )
    if notebook_id:
        spreads_q = spreads_q.filter(Scan.notebook_id == notebook_id)
        singles_q = singles_q.filter(Scan.notebook_id == notebook_id)
    spreads = spreads_q.order_by(Notebook.sort_key, Scan.split_score.asc()).all()
    singles = singles_q.order_by(Notebook.sort_key, Scan.discovered_at.asc()).all()
    # Notebooks by number, "Journal 2" before "Journal 10" (audit #43);
    # stable, so each notebook's own order above stays.
    by_number = {nb.id: natural_sort_key(nb.label) for nb in db.query(Notebook).filter_by(project_id=project_id)}
    spreads.sort(key=lambda s: by_number[s.notebook_id])
    singles.sort(key=lambda s: by_number[s.notebook_id])

    return [
        {
            "scan_id": s.id,
            "notebook_id": s.notebook_id,
            "notebook_label": s.notebook.label,
            "filename": s.filename,
            "kind": "spread",
            "split_x": s.split_x,
            "split_x_bottom": s.split_x_bottom,
            "score": s.split_score,
            "width": s.width,
            "rotation": s.rotation,
            "original_problem": s.original_problem,
        }
        for s in spreads
    ] + [
        {
            "scan_id": s.id,
            "notebook_id": s.notebook_id,
            "notebook_label": s.notebook.label,
            "filename": s.filename,
            "kind": "single",
            "split_x": None,
            "split_x_bottom": None,
            "score": s.split_score,
            "width": s.width,
            "rotation": s.rotation,
            "original_problem": s.original_problem,
            # A single scan's Page already exists from the moment it was
            # scored (_create_single_page), unlike a spread's -- so it can
            # be deferred (marked "cover/doodle, don't transcribe") right
            # from this queue, before or instead of approving it.
            "page_id": s.pages[0].id if s.pages else None,
            "deferred": s.pages[0].deferred if s.pages else False,
        }
        for s in singles
    ]


def _split_and_create_pages(db: Session, scan: Scan, split_x: int) -> list[Page]:
    """The spread's two pages, each saving where it sits on the original
    (Page.crop) -- no picture is written; see app/services/page_image.py."""
    crops = spread_page_crops(original_size(scan.source_ref), scan.rotation, split_x, scan.split_x_bottom)

    # Positioned by this scan's filename rank, not by whatever order
    # scans get approved in -- see insert_seq_for_scan's own docstring.
    next_seq = insert_seq_for_scan(db, scan, count=2)
    pages = []
    for side, crop in zip(("L", "R"), crops):
        page = Page(scan_id=scan.id, notebook_id=scan.notebook_id, seq=next_seq, side=side, crop=crop.to_json(), status="ready")
        db.add(page)
        next_seq += 1
        pages.append(page)
    db.flush()
    return pages


def _create_single_page(db: Session, scan: Scan) -> Page:
    """A scan that isn't a two-page spread needs no split review at all
    -- it becomes one Page straight away: the whole original, turned by
    the scan's rotation. Called automatically from score_pending_scans,
    not from a human approval action, since there's nothing to review.
    """
    page = Page(
        scan_id=scan.id,
        notebook_id=scan.notebook_id,
        seq=insert_seq_for_scan(db, scan, count=1),
        side="single",
        crop=single_page_crop(original_size(scan.source_ref), scan.rotation).to_json(),
        status="ready",
    )
    db.add(page)
    db.flush()
    return page


@router.get("/{scan_id}/thumbnail")
def get_scan_image(
    project_id: str,
    scan_id: str,
    max_height: int | None = None,
    if_none_match: str | None = Header(default=None),
    current: CurrentUser = Depends(require_project_role("viewer")),
    db: Session = Depends(get_db),
):
    """Serves the scan rotated per `scan.rotation`, applied on the fly --
    the cached file on disk is never rewritten, consistent with ingest
    never mutating originals. Checking `scan.notebook.project_id`
    against the path's `project_id` (not just requiring *some* project
    membership) keeps a guessed scan ID from leaking another project's
    page images to a member of a different project.

    `max_height` (the split-review grid's tiles pass a small one, e.g.
    400) downscales before serving -- without it, despite the name,
    this endpoint served the full camera-resolution original even for a
    160px-tall CSS thumbnail. Confirmed as the real cause of split
    review still feeling like it "loads everything" even once the grid
    itself was window-virtualized (that only limits how many <img> tags
    are ever mounted at once -- it does nothing about how large each
    one's own request is). Omitted for the expanded/spine-editing view,
    which wants full resolution for precise placement.
    """
    scan = _get_scan_in_project(db, project_id, scan_id)
    # Like a page's picture: the browser keeps its copy but asks again each
    # time ("no-cache"), and gets a bodyless 304 -- nothing decoded --
    # while the ETag still matches (audit #16).
    etag = f'"{scan_preview_etag(scan, max_height)}"'
    headers = {"ETag": etag, "Cache-Control": "private, no-cache"}
    if if_none_match and etag in if_none_match:
        return Response(status_code=304, headers=headers)
    # The file itself only when it carries no photo metadata: its EXIF (a
    # phone photo's location, say) went with it, and a browser turns a
    # picture by its EXIF orientation, so the split line would be drawn on
    # a turned picture (audit #42). Otherwise it's saved again without.
    if scan.rotation == 0 and max_height is None and plain_jpeg_file(scan.source_ref):
        return FileResponse(scan.source_ref, headers=headers)
    return Response(scan_preview_jpeg(scan, max_height), media_type="image/jpeg", headers=headers)


@router.post("/{scan_id}/approve-split")
def approve_split(
    project_id: str,
    scan_id: str,
    body: ApproveSplitBody | None = None,
    current: CurrentUser = Depends(require_project_role("editor")),
    db: Session = Depends(get_db),
):
    scan = _get_scan_in_project(db, project_id, scan_id)
    if scan.split_x is None:
        raise HTTPException(status_code=400, detail="scan has no proposed split yet")
    # Confirmed live (2026-12-15): with no guard here, a double-submit
    # (a fast double-press of the review screen's "a" shortcut, landing
    # before the queue item it approved had actually disappeared) just
    # silently created a second, fully independent pair of pages for the
    # same photo -- re-transcribed, re-reviewed, and counted separately
    # forever after. human_reviewed is only ever set True by this
    # endpoint (or approve-row, which shares it), so it's a reliable
    # "already done" check regardless of how the repeat call arrived.
    if scan.human_reviewed:
        raise HTTPException(status_code=409, detail="This scan has already been approved.")
    pages = _split_and_create_pages(db, scan, scan.split_x)
    # A spread's two Pages don't exist until this moment, unlike a
    # single's -- so "defer this half" (a cover/doodle half-page) has to
    # be expressed here rather than as a separate toggle beforehand.
    if body and body.defer_left:
        pages[0].deferred = True
        pages[0].include_image = True
    if body and body.defer_right:
        pages[1].deferred = True
        pages[1].include_image = True
    scan.split_status = "reviewed"
    scan.human_reviewed = True
    scan.notebook.project.last_split_activity_at = datetime.utcnow()
    db.commit()
    return {"pages": [p.id for p in pages]}


@router.post("/{scan_id}/approve-single")
def approve_single(project_id: str, scan_id: str, current: CurrentUser = Depends(require_project_role("editor")), db: Session = Depends(get_db)):
    """A non-spread scan's Page already exists (_create_single_page ran
    automatically at scoring time) -- reviewing it is just confirming
    rotation/orientation and that it really is a single page, so there's
    nothing to (re)create here, just the human_reviewed flag itself.
    """
    scan = _get_scan_in_project(db, project_id, scan_id)
    if scan.is_spread:
        raise HTTPException(status_code=400, detail="scan is a spread -- use approve-split instead")
    scan.human_reviewed = True
    scan.notebook.project.last_split_activity_at = datetime.utcnow()
    db.commit()
    return {"ok": True}


@router.post("/approve-row")
def approve_row(project_id: str, scan_ids: list[str], current: CurrentUser = Depends(require_project_role("editor")), db: Session = Depends(get_db)):
    created = 0
    for scan_id in scan_ids:
        scan = db.get(Scan, scan_id)
        # A scan from another project is skipped exactly like a missing
        # one (see _get_scan_in_project) -- the review screen never sends
        # one, so there's no legitimate request to fail loudly for.
        if scan is None or scan.notebook.project_id != project_id:
            continue
        if scan.split_x is None or scan.human_reviewed:
            continue
        _split_and_create_pages(db, scan, scan.split_x)
        scan.split_status = "reviewed"
        scan.human_reviewed = True
        created += 1
    if created:
        project = db.get(Project, project_id)
        project.last_split_activity_at = datetime.utcnow()
    db.commit()
    return {"approved": created}


@router.post("/{scan_id}/unapprove-split")
def unapprove_split(project_id: str, scan_id: str, current: CurrentUser = Depends(require_project_role("editor")), db: Session = Depends(get_db)):
    """Undoes approve-split/approve-single/approve-row -- only while
    every page it produced (or, for a non-spread scan, the page that
    already existed before review) is still untouched (see
    _ensure_pages_untouched): once transcription or review has started,
    discarding it silently would be a real loss, not just an undo of a
    misclick, so this refuses instead. Puts the scan right back into
    the Split Review queue, as if it had never been approved -- the
    split line itself (split_x/split_x_bottom) is left exactly as it
    was, since undoing the *approval* isn't the same as discarding a
    deliberate correction a human already made to the line.
    """
    scan = _get_scan_in_project(db, project_id, scan_id)
    if not scan.human_reviewed:
        raise HTTPException(status_code=400, detail="This scan hasn't been approved yet")

    if scan.is_spread:
        _delete_pages_if_untouched(db, scan)
        scan.split_status = "pending"
    else:
        _ensure_pages_untouched(db, scan)
    scan.human_reviewed = False
    scan.notebook.project.last_split_activity_at = datetime.utcnow()
    db.commit()
    return {"ok": True}


@router.post("/fix-split")
def fix_split(project_id: str, body: SplitFix, current: CurrentUser = Depends(require_project_role("editor")), db: Session = Depends(get_db)):
    scan = _get_scan_in_project(db, project_id, body.scan_id)
    if scan.human_reviewed:
        # Its pages are already cut at the old line; a late nudge (requests
        # go to different api workers) would change the line with nothing
        # to show it hadn't taken (audit #18). Undo the approval first.
        raise HTTPException(status_code=409, detail="This scan has already been approved.")
    scan.split_x = body.split_x
    scan.split_x_bottom = body.split_x_bottom
    scan.notebook.project.last_split_activity_at = datetime.utcnow()
    db.commit()
    return {"ok": True}


@router.post("/fix-rotation")
def fix_rotation(project_id: str, body: RotationFix, current: CurrentUser = Depends(require_project_role("editor")), db: Session = Depends(get_db)):
    """Sets rotation, re-scores the split against the newly-turned image
    (a split_x found in the old orientation means nothing now), and makes
    the scan's pages follow (audit 2026-12-15 #2 -- before, they kept the
    picture cut in the old orientation):

    - still a single page: its page is re-cut in place (same page, same
      position) and its Vision OCR run dropped, so OCR re-runs on the
      turned picture;
    - now a spread: any page it had goes, and approving the split cuts new
      ones in the turned frame -- so an upside-down spread's halves come
      out the right way round and in the right order;
    - was a spread, now a single: its page is created now.

    Refused (400, nothing changed) once any of its pages has transcription
    or review progress, like undoing an approval -- that text and its
    positions belong to the old picture. Either way the scan goes back
    into the Split Review queue to be looked at again.
    """
    scan = _get_scan_in_project(db, project_id, body.scan_id)
    pages = _ensure_pages_untouched(db, scan, action="re-rotate it")
    scan.rotation = body.rotation % 360

    result = score_split(open_original(scan.source_ref), rotation=scan.rotation)
    scan.split_x = result.split_x
    scan.split_x_bottom = None
    scan.split_score = result.score
    scan.is_spread = scan.is_spread_override if scan.is_spread_override is not None else result.is_spread_candidate
    scan.width = result.width
    scan.split_algorithm_version = SPLIT_ALGORITHM_VERSION
    scan.human_reviewed = False

    if scan.is_spread:
        scan.split_status = "pending"
        if pages:
            _delete_pages_if_untouched(db, scan)
    else:
        scan.split_status = "auto"
        if len(pages) == 1 and pages[0].side == "single":
            _recut_in_place(db, pages[0], single_page_crop(original_size(scan.source_ref), scan.rotation))
        else:
            if pages:
                _delete_pages_if_untouched(db, scan)
            _create_single_page(db, scan)

    scan.notebook.project.last_split_activity_at = datetime.utcnow()
    db.commit()
    return {"ok": True, "split_x": scan.split_x, "score": scan.split_score, "is_spread": scan.is_spread}


def _recut_in_place(db: Session, page: Page, crop) -> None:
    """Gives an untouched page a new cut area. Its Vision OCR run measured
    word positions on the old picture, so it goes too (the worker's OCR
    tick picks up a page with none)."""
    page.crop = crop.to_json()
    for run in db.query(OcrRun).filter_by(page_id=page.id).all():
        db.delete(run)
    db.flush()


def _ensure_pages_untouched(db: Session, scan: Scan, action: str = "undo it") -> list[Page]:
    """Refuses (raises) if any existing page for this scan has
    transcription or review progress, OR is pointed into by another
    notebook (see app/services/notebook_pages.py) -- discarding either
    silently would be a real loss, not just an undo of an auto-guess:
    the former loses this project's own work, the latter would delete a
    page a *different* project still depends on out from under it.
    Returns the pages (still `ready`, no text, no pointers) for a caller
    that wants to act on them next.
    """
    pages = db.query(Page).filter_by(scan_id=scan.id).all()
    for page in pages:
        if page.status != "ready" or page.text is not None:
            raise HTTPException(
                status_code=400,
                detail=f"This scan already has a page with transcription or review progress -- can't {action} automatically.",
            )
        if db.query(NotebookPage).filter_by(page_id=page.id).first() is not None:
            raise HTTPException(
                status_code=400,
                detail=f"Another project already points at this page -- can't {action} automatically.",
            )
    return pages


def _delete_pages_if_untouched(db: Session, scan: Scan) -> None:
    """Deletes the scan's pages (refusing if any has progress -- see
    _ensure_pages_untouched) and closes the seq gap they leave behind."""
    pages = _ensure_pages_untouched(db, scan)
    removed_seqs = [page.seq for page in pages]
    for page in pages:
        # Not cascaded at the DB level (ocr_runs.page_id is NOT NULL) --
        # confirmed live: deleting a page that had already gone through
        # Vision OCR (a separate phase-2 pass that leaves status/text
        # alone, so it doesn't trip the check above) without this first
        # raised an IntegrityError instead of actually undoing anything.
        for run in db.query(OcrRun).filter_by(page_id=page.id).all():
            db.delete(run)
        for picture in page.pictures:  # boxes drawn on it (normally none this early)
            db.delete(picture)
        db.delete(page)
    db.flush()
    close_seq_gaps(db, scan.notebook_id, removed_seqs)


@router.post("/fix-layout")
def fix_layout(project_id: str, body: LayoutFix, current: CurrentUser = Depends(require_project_role("editor")), db: Session = Depends(get_db)):
    """Overrides the auto-detected is_spread guess (just width > height)
    -- a human can always correct it either direction, and every later
    re-score (score_pending_scans, fix_rotation) respects the override
    instead of silently reverting it back to the auto-guess.
    """
    scan = _get_scan_in_project(db, project_id, body.scan_id)

    scan.is_spread_override = body.is_spread
    _delete_pages_if_untouched(db, scan)

    if body.is_spread:
        # Re-score now so there's a real split_x/score to review in the
        # split queue, rather than whatever value a non-spread scoring
        # pass last left behind.
        result = score_split(open_original(scan.source_ref), rotation=scan.rotation)
        scan.split_x = result.split_x
        scan.split_x_bottom = None
        scan.split_score = result.score
        scan.width = result.width
        scan.split_algorithm_version = SPLIT_ALGORITHM_VERSION
        scan.is_spread = True
        scan.split_status = "pending"
    else:
        scan.is_spread = False
        _create_single_page(db, scan)
        scan.split_status = "auto"

    db.commit()
    return {"ok": True, "is_spread": scan.is_spread}


def score_pending_scans(db: Session, notebook_id: str, on_progress=None) -> int:
    """Runs split scoring on scans that don't have one yet, *and*
    "pending" (not yet reviewed, not auto-resolved) scans stamped with
    an older SPLIT_ALGORITHM_VERSION -- an algorithm change (like the
    _smooth() edge-bias fix) gets picked up and re-scored automatically
    on the next ingest/worker tick, no one has to remember to re-run it
    by hand. Deliberately excludes "auto" and "reviewed" scans: a human
    (or the auto-single-page path) already settled those, and silently
    re-deciding them on every algorithm tweak would be its own hazard,
    not a fix.

    Called automatically right after ingest (both the UI-triggered path
    and the worker's auto-discovery tick) so a scan never sits unscored
    waiting on a separate manual step, and exposed here too for the
    CLI's `journal split` to re-run by hand if needed. A scan that isn't
    a spread needs no human split review at all -- it's turned straight
    into a single Page here, not left to the split queue (which only
    ever lists is_spread=True scans).

    `on_progress(i, total)` is optional, called after each scan --
    purely for a live progress display, callers that don't need one
    (worker, CLI) just omit it.

    Scores with no database writes, then writes SCORE_WRITE_BATCH scans'
    results at a time in one short transaction (audit #11): a new page
    that lands before existing ones renumbers them, which used to hold
    the write lock while every remaining scan was scored (measured
    2026-12-21: 100 such scans blocked saves for about 7 s).
    """
    scored = 0
    # Read as plain values with what each scan looked like, so a write can
    # tell whether a human changed the scan while it was being scored.
    rows = (
        db.query(Scan.id, Scan.source_ref, Scan.rotation, Scan.split_status, Scan.human_reviewed, Scan.split_algorithm_version)
        .filter(Scan.notebook_id == notebook_id)
        .filter(
            (Scan.split_score.is_(None))
            | ((Scan.split_status == "pending") & (Scan.split_algorithm_version != SPLIT_ALGORITHM_VERSION))
        )
        .all()
    )
    total = len(rows)
    results: list = []
    for i, row in enumerate(rows, start=1):
        try:
            results.append((row, score_split(open_original(row.source_ref), rotation=row.rotation)))
        except OriginalMissingError:
            # Skipped, not fatal: one missing original mustn't stop every
            # scan after it from being scored. Scored once it's back.
            log.error("can't score scan %s: its original %s is missing", row.id, row.source_ref)
            results.append((row, None))
        if on_progress:
            on_progress(i, total)
        if len(results) >= SCORE_WRITE_BATCH:
            scored += _write_scores(db, results)
            results = []
    scored += _write_scores(db, results)
    return scored


# Scans scored before each write; see score_pending_scans.
SCORE_WRITE_BATCH = 10


def _write_scores(db: Session, results: list) -> int:
    """One short transaction for a batch of score_pending_scans results."""
    if not results:
        return 0
    # A write first, so SQLite takes its write lock now and the reads below
    # see the current database (as stitch does).
    db.execute(
        update(Scan)
        .where(Scan.id.in_([row.id for row, _ in results]))
        .values(split_status=Scan.split_status)
        .execution_options(synchronize_session=False)
    )
    scored = 0
    for row, result in results:
        scan = db.get(Scan, row.id, populate_existing=True)  # as it is now, not as this session last saw it
        if scan is None or (scan.rotation, scan.split_status, scan.human_reviewed, scan.split_algorithm_version) != (
            row.rotation,
            row.split_status,
            row.human_reviewed,
            row.split_algorithm_version,
        ):
            continue  # changed while it was being scored (a human fixed or approved it): leave it be
        if result is None:
            mark_missing(scan)
            continue
        scan.split_x = result.split_x
        scan.split_x_bottom = None
        scan.split_score = result.score
        scan.is_spread = scan.is_spread_override if scan.is_spread_override is not None else result.is_spread_candidate
        scan.width = result.width
        scan.split_algorithm_version = SPLIT_ALGORITHM_VERSION
        if not scan.is_spread:
            if not db.query(Page).filter_by(scan_id=scan.id).count():
                _create_single_page(db, scan)
            scan.split_status = "auto"
        scored += 1
    db.commit()
    return scored
