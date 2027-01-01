from datetime import datetime, timedelta

from fastapi import APIRouter, BackgroundTasks, Depends, Header, HTTPException, Query
from fastapi.responses import Response
from sqlalchemy import func, or_, update
from sqlalchemy.orm import Session

from app.timeutil import utcnow
from app.auth import CurrentUser, require_project_role
from app.db import get_db, lock_for_writing
from app.models import DateMarker, Notebook, OcrRun, Page, PagePicture, PageText, Run, Span, User
from app.schemas import (
    DateMarkerIn,
    DateMarkerOut,
    DeferPage,
    FlagResolve,
    NonEnglishFlagCreate,
    PageLineRangeUpdate,
    PageLinesUpdate,
    PictureBoxIn,
    SetIncludeImage,
)
from app.services.notebook_pages import (
    notebook_ids_showing,
    notebook_membership_clause,
    page_belongs_to_project,
    project_membership_clause,
    resolve_display_notebook,
)
from app.services.page_image import page_jpeg, page_picture_etag
from app.services.pages_review import (
    assemble_paragraph_text,
    build_review_detail,
    effective_lines,
    ensure_review_cache,
    review_date_candidates,
    review_version,
)
from app.services.review_order import next_page_for, record_review, waiting_pages
from app.services.stitch import restitch_in_background, stitch_notebook

router = APIRouter(prefix="/projects/{project_id}/pages", tags=["pages"])

# How long a review-screen lease survives with no refresh before it's
# treated as abandoned and up for grabs again -- see the lease endpoints
# and _assert_lease_free below. Chosen to match "truly no action going
# on for five minutes" from the feature request this implements, not
# derived from anything else. The review screen's own idle exit
# (IDLE_RELEASE_MS in TranscriptionReview.tsx) must stay at least a
# minute shorter than this, so its final save lands before the lease can
# lapse -- don't shorten one without the other.
LEASE_TTL = timedelta(minutes=5)


def _get_page_in_project(db: Session, project_id: str, page_id: str) -> Page:
    """Every page lookup goes through this, not a bare `db.get(Page, ...)`:
    a guessed page ID must not leak another project's page across the
    membership boundary `require_project_role` enforces on `project_id`
    -- including a page whose *primary* notebook belongs to someone
    else's project but that's pointer-linked into this one (see
    app/services/notebook_pages.py).
    """
    page = db.get(Page, page_id)
    if page is None or not page_belongs_to_project(db, page, project_id):
        raise HTTPException(status_code=404)
    return page


def review_window(
    x_review_window: str | None = Header(default=None, alias="X-Review-Window"),
    window: str | None = None,
) -> str | None:
    """The review-screen window a request comes from: every request from
    the frontend carries a per-window random id in X-Review-Window. The
    `window` query parameter is for the tab-close release, which goes
    through sendBeacon and can't set headers. None (a client that sends
    none -- tests, scripts) is treated as one more window of its own: it
    matches only a lease taken without a window, never a real window's.
    """
    return x_review_window or window


# Every 409 from the lease/text endpoints carries one of these in an
# X-Conflict header, so the review screen can tell its causes apart
# without parsing the message (detail stays a plain human-readable
# string, as before):
#   lease_held           -- another reviewer has the page
#   lease_held_by_you    -- the same reviewer, in another window
#   not_awaiting_review  -- the page isn't in the review queue any more
#   stale                -- the page's text changed since the client read it
def _conflict(code: str, message: str) -> HTTPException:
    return HTTPException(status_code=409, detail=message, headers={"X-Conflict": code})


def _same_window(page: Page, window: str | None) -> bool:
    # A missing window id is an identity of its own (see review_window),
    # not a wildcard: before every open tab had reloaded onto per-window
    # leases, it matched anything, which let an old tab edit a page held
    # by a real window.
    return page.lease_window == window


def _assert_lease_free(db: Session, page: Page, current: CurrentUser, window: str | None, reading_screen: bool = False) -> None:
    """Guards every edit the review screen can make (line text, flag
    resolution, date markers) against two reviewers -- or two windows of
    the same reviewer -- working the same page at once. The mutation
    itself races on nothing (SQLite's own transaction serializes it fine
    either way); this is "is this window the one working on this page
    right now." A lease older than LEASE_TTL is treated as abandoned,
    same as the acquire endpoint below, so a crashed/closed-without-
    releasing tab doesn't lock a page out forever. An unheld page is
    editable by anyone (the text version check catches a stale edit).
    """
    if page.leased_by is None:
        return
    if page.leased_at is None or utcnow() - page.leased_at >= LEASE_TTL:
        return
    if page.leased_by == current.user.id:
        if _same_window(page, window):
            return
        if reading_screen:
            raise _conflict(
                "lease_held_by_you",
                "This page is open on the review screen in another of your windows -- finish or leave it there first. Your edit wasn't saved.",
            )
        raise _conflict("lease_held_by_you", "You've opened this page in another window -- your change wasn't saved here.")
    holder = db.get(User, page.leased_by)
    name = holder.display_name if holder else "another user"
    if reading_screen:
        raise _conflict("lease_held", f"{name} is reviewing this page right now -- your edit wasn't saved. Try again once they've moved on.")
    raise _conflict("lease_held", f"This page is currently being reviewed by {name} -- your change wasn't saved.")


def _assert_text_version(page: Page, base_version: str | None) -> None:
    """Refuses an edit made against an older copy of the page's text --
    any writer bumps page_text.version (see models.py), so this catches a
    change from anywhere: another window, the reading screen, a new
    transcription result. None (an older client) skips the check."""
    if base_version is not None and page.text is not None and page.text.version != base_version:
        raise _conflict("stale", "This page was changed somewhere else since you opened it -- your change wasn't saved.")


@router.post("/{page_id}/lease")
def acquire_lease(
    project_id: str,
    page_id: str,
    take_over: bool = False,
    current: CurrentUser = Depends(require_project_role("editor")),
    window: str | None = Depends(review_window),
    db: Session = Depends(get_db),
):
    """Acquires the review-screen lease on this page for the calling
    window, or refreshes it if that window already holds it (the review
    screen calls this on opening a page, once a minute while the
    reviewer is active, and when its window comes back to the front).
    The conditional UPDATE's WHERE clause is what actually prevents two
    windows from both landing on the same page: whichever request's
    UPDATE commits first changes the holder, so the second one's WHERE
    clause no longer matches and it affects zero rows -- no separate
    locking needed, and no race window between "check if it's free" and
    "take it" the way a plain read-then-write would have.

    `take_over=true` moves the caller's *own* lease from another of
    their windows to this one (the review screen does that when you
    click a page open elsewhere, after that window has saved and let go,
    or hasn't answered). It never takes a page from another reviewer.

    Refused for a page that isn't waiting for review any more (marked
    reviewed in another window, or sent back for re-transcription) -- a
    queue that hasn't caught up yet must not reopen it. Returns the page's current text version, so the screen
    can tell whether its copy of the page is still current.
    """
    page = _get_page_in_project(db, project_id, page_id)
    if page.status != "transcribed" or page.deferred:
        if page.deferred:
            message = "This page was set aside as not journal content."
        elif page.status == "reviewed":
            message = "This page was already marked reviewed."
        else:
            message = "This page isn't waiting for review any more."
        raise _conflict("not_awaiting_review", message)
    now = utcnow()
    stale_cutoff = now - LEASE_TTL
    mine = Page.leased_by == current.user.id
    if take_over:
        mine_here = mine
    elif window is None:
        mine_here = mine & Page.lease_window.is_(None)
    else:
        mine_here = mine & (Page.lease_window == window)
    result = db.execute(
        update(Page)
        .where(Page.id == page_id)
        .where(or_(Page.leased_by.is_(None), Page.leased_at < stale_cutoff, mine_here))
        .values(leased_by=current.user.id, lease_window=window, leased_at=now)
    )
    db.commit()
    db.refresh(page)
    if result.rowcount == 0:
        if page.leased_by == current.user.id:
            raise _conflict("lease_held_by_you", "You have this page open in another window.")
        holder_user = db.get(User, page.leased_by) if page.leased_by else None
        raise _conflict(
            "lease_held",
            f"This page is already being reviewed by {holder_user.display_name if holder_user else 'another user'}.",
        )
    return {
        "ok": True,
        "text_version": page.text.version if page.text else None,
        "review_version": review_version(page),
    }


@router.post("/{page_id}/lease/release")
def release_lease(
    project_id: str,
    page_id: str,
    current: CurrentUser = Depends(require_project_role("editor")),
    window: str | None = Depends(review_window),
    db: Session = Depends(get_db),
):
    """Releases the calling window's own lease early (navigating away from
    the page within the review screen, leaving the route, closing the
    tab) so the page is immediately available to someone else instead of
    sitting greyed-out for up to LEASE_TTL for no reason. A no-op, not
    an error, if this window doesn't currently hold it (already
    released, expired and taken by someone else, moved to another of the
    reviewer's windows, or never acquired) -- the review screen fires
    this unconditionally on unmount/navigation without first checking
    which case it is. Only this window's lease: closing an old window
    must not free a page the same reviewer is using in another one.
    """
    page = _get_page_in_project(db, project_id, page_id)
    if page.leased_by == current.user.id and _same_window(page, window):
        page.leased_by = None
        page.lease_window = None
        page.leased_at = None
        db.commit()
    return {"ok": True}


@router.post("/{page_id}/defer")
def defer_page(
    project_id: str,
    page_id: str,
    body: DeferPage,
    current: CurrentUser = Depends(require_project_role("editor")),
    window: str | None = Depends(review_window),
    db: Session = Depends(get_db),
):
    """Marks (or unmarks) a page as not journal content worth
    transcribing -- a cover, a doodle, etc. Excluded from transcription
    and Vision OCR (see batch_submit.py/worker.py), skipped rather than
    blocking when stitching (stitch.py), and still included as a plain
    image in exports (export.py) even though it's never transcribed.
    """
    page = _get_page_in_project(db, project_id, page_id)
    # Not under someone reviewing the page (audit #38), as with every other
    # change to a page.
    _assert_lease_free(db, page, current, window)
    page.deferred = body.deferred
    if body.deferred:
        # The whole point of deferring is to still show the image
        # somewhere -- there's no text for export to show instead.
        # Un-deferring leaves this alone: the page is presumably going
        # to be transcribed normally now, but someone may still want
        # the image kept (see include_image's own toggle below).
        page.include_image = True
        # Deferring is a real decision (skip this one, it's not journal
        # content), same as approving -- so it also leaves split review,
        # same way approve-single/approve-split already do, instead of
        # cluttering that queue forever. A single's Page exists before
        # its scan is ever approved, so without this it would otherwise
        # just sit there "deferred" but still pending review. Un-
        # deferring leaves this alone -- the scan was already reviewed
        # either way.
        page.scan.human_reviewed = True
    db.commit()
    return {"ok": True, "deferred": page.deferred, "include_image": page.include_image}


@router.get("/deferred")
def deferred_pages(
    project_id: str,
    notebook_id: str | None = None,
    current: CurrentUser = Depends(require_project_role("viewer")),
    db: Session = Depends(get_db),
):
    """Every page a human has marked "not journal content" (see
    Page.deferred) -- lives in its own section of the site instead of
    cluttering split review once decided, see TranscriptionReview.tsx's
    sibling DeferredPages.tsx.
    """
    query = (
        db.query(Page)
        .join(Notebook, Page.notebook_id == Notebook.id)
        .filter(project_membership_clause(db, project_id), Page.deferred.is_(True))
    )
    if notebook_id:
        query = query.filter(notebook_membership_clause(db, notebook_id))
    pages = query.all()
    resolved = [(page, *resolve_display_notebook(db, page, project_id, notebook_id)) for page in pages]
    resolved.sort(key=lambda t: (t[2], t[3]))
    return [
        {
            "page_id": page.id,
            "notebook_id": nb_id,
            "notebook_label": nb_label,
            "seq": seq,
            "include_image": page.include_image,
        }
        for page, nb_id, nb_label, seq in resolved
    ]


@router.get("/failed")
def failed_pages(
    project_id: str,
    notebook_id: str | None = None,
    current: CurrentUser = Depends(require_project_role("viewer")),
    db: Session = Depends(get_db),
):
    """Every page that exhausted its transcription retries (see
    batch_submit.MAX_TRANSCRIPTION_ATTEMPTS) and is parked at
    status="errored", and every page Vision OCR gave up on
    (vision_ocr.MAX_VISION_ATTEMPTS, audit #10) -- surfaced here (and in
    the admin setup-status banner, see setup_check.py) instead of
    silently never showing up anywhere again. `kind` says which; a page
    can be listed once for each.
    """
    from app.services.vision_ocr import MAX_VISION_ATTEMPTS

    def in_scope(query):
        query = query.join(Notebook, Page.notebook_id == Notebook.id).filter(project_membership_clause(db, project_id))
        return query.filter(notebook_membership_clause(db, notebook_id)) if notebook_id else query

    failed = [(page, "transcription") for page in in_scope(db.query(Page)).filter(Page.status == "errored")]
    failed += [
        (page, "vision")
        for page in in_scope(db.query(Page))
        .outerjoin(OcrRun, OcrRun.page_id == Page.id)
        .filter(OcrRun.id.is_(None), Page.ocr_attempts >= MAX_VISION_ATTEMPTS)
    ]
    resolved = [(page, kind, *resolve_display_notebook(db, page, project_id, notebook_id)) for page, kind in failed]
    resolved.sort(key=lambda t: (t[3], t[4], t[1]))
    return [
        {
            "page_id": page.id,
            "kind": kind,
            "notebook_id": nb_id,
            "notebook_label": nb_label,
            "seq": seq,
            "attempts": page.transcription_attempts if kind == "transcription" else page.ocr_attempts,
            "last_error": page.last_transcription_error if kind == "transcription" else page.last_ocr_error,
        }
        for page, kind, nb_id, nb_label, seq in resolved
    ]


@router.post("/{page_id}/retry-transcription")
def retry_transcription(
    project_id: str,
    page_id: str,
    current: CurrentUser = Depends(require_project_role("editor")),
    db: Session = Depends(get_db),
):
    """Resets an errored page's retry count and sends it back to
    "ready" so the next auto-submit tick (or a manual submit) picks it
    up fresh -- for after a human has actually fixed whatever was wrong
    (a bad credential, a since-resolved Anthropic outage, etc), not a
    substitute for fixing the underlying cause.
    """
    page = _get_page_in_project(db, project_id, page_id)
    if page.status != "errored":
        raise HTTPException(status_code=400, detail="page hasn't failed -- nothing to retry")
    page.status = "ready"
    page.transcription_attempts = 0
    page.last_transcription_error = None
    db.commit()
    return {"ok": True}


@router.post("/{page_id}/retry-vision-ocr")
def retry_vision_ocr(
    project_id: str,
    page_id: str,
    current: CurrentUser = Depends(require_project_role("editor")),
    db: Session = Depends(get_db),
):
    """Gives a page Vision OCR gave up on (audit #10) its tries back, so
    the worker picks it up again -- for after whatever was wrong is fixed."""
    from app.services.vision_ocr import MAX_VISION_ATTEMPTS

    page = _get_page_in_project(db, project_id, page_id)
    if page.ocr_attempts < MAX_VISION_ATTEMPTS or db.query(OcrRun).filter_by(page_id=page.id).first() is not None:
        raise HTTPException(status_code=400, detail="Vision OCR hasn't given up on this page -- nothing to retry")
    page.ocr_attempts = 0
    page.last_ocr_error = None
    db.commit()
    return {"ok": True}


@router.post("/{page_id}/include-image")
def set_include_image(
    project_id: str,
    page_id: str,
    body: SetIncludeImage,
    current: CurrentUser = Depends(require_project_role("editor")),
    db: Session = Depends(get_db),
):
    """Independent of `defer` -- lets a normally-transcribed page opt
    into having its raw image shown in exports too (an "inset image"
    alongside its transcribed text), not just a deferred, untranscribed
    one.
    """
    page = _get_page_in_project(db, project_id, page_id)
    page.include_image = body.include_image
    db.commit()
    return {"ok": True, "include_image": page.include_image}


@router.get("/review-queue")
def review_queue(
    project_id: str,
    notebook_id: str | None = None,
    current: CurrentUser = Depends(require_project_role("editor")),
    window: str | None = Depends(review_window),
    db: Session = Depends(get_db),
):
    """Every page not yet explicitly marked reviewed, for the transcription
    review screen -- not just pages with open flags. A page must stay
    visible here until the human explicitly marks it reviewed (via
    `mark_reviewed` on the text-update route); it must
    never silently drop out just because its flag count happened to hit
    zero, since that count can reach zero without the page's text
    actually having been looked over (e.g. a flag resolved in a stale
    client, or a resolve whose replacement never actually matched the
    line -- see the backfill in git history for a real instance of this).

    `notebook_id` narrows to one journal (and orders by the notebook's
    own page sequence, so a scoped review runs through a journal in the
    order it was actually written) -- omitted, every notebook in the
    project is included, ordered notebook-then-seq so the overall order
    still stays deterministic rather than whatever the query planner
    happens to return.
    """
    # Reading order, "Journal 2" before "Journal 10" (audit #43) -- the
    # same order the screen's next page is chosen in (review_order.py).
    stale_cutoff = utcnow() - LEASE_TTL
    pages = waiting_pages(db, project_id, stale_cutoff, notebook_id)

    # Two small aggregates instead of eager-loading every page's full
    # run/span history (confirmed live, 2026-12-15: that used to take
    # ~1.3s for ~1600 pages, almost entirely spent deserializing each
    # run's raw_json -- the full transcription output, including every
    # superseded retry -- and every span's bbox/alts JSON, none of which
    # this endpoint actually shows). Only the open-span count and the
    # accepted run's model name are ever used below.
    page_ids = [p.page_id for p in pages]
    open_counts = dict(
        db.query(Run.page_id, func.count(Span.id))
        .join(Span, Span.run_id == Run.id)
        .filter(Run.page_id.in_(page_ids), Span.review_status == "open")
        .group_by(Run.page_id)
        .all()
    )
    models_by_page = dict(
        db.query(PageText.page_id, Run.model)
        .join(Run, Run.id == PageText.run_id)
        .filter(PageText.page_id.in_(page_ids))
        .all()
    )
    # Only an active (unexpired) lease is surfaced -- an expired one is
    # exactly as available as no lease at all, and showing it would grey
    # out a page nobody is actually holding (acquire_lease above lets
    # anyone take it at that point regardless).
    leases_by_page = {
        row.page_id: (row.leased_by, row.display_name, row.lease_window)
        for row in (
            db.query(Page.id.label("page_id"), Page.leased_by, User.display_name, Page.lease_window)
            .join(User, User.id == Page.leased_by)
            .filter(Page.id.in_(page_ids), Page.leased_by.isnot(None), Page.leased_at >= stale_cutoff)
            .all()
        )
    }
    out = []
    for page in pages:
        leased_by, leased_by_name, lease_window = leases_by_page.get(page.page_id, (None, None, None))
        out.append({
            "page_id": page.page_id,
            # Where the page is: "Journal 2", seq 6 (counting from 0;
            # the screens show it counted from 1, "page 7").
            "notebook_label": page.label,
            "seq": page.seq,
            "open_flags": open_counts.get(page.page_id, 0),
            "model": models_by_page.get(page.page_id),
            "leased_by": leased_by,
            "leased_by_name": leased_by_name,
            # Held by the calling window itself -- so the screen can tell
            # "open in your other window" from its own page.
            "leased_here": leased_by == current.user.id and window is not None and lease_window == window,
        })
    return out


@router.get("/review-next")
def review_next(
    project_id: str,
    after: str | None = None,
    skip: list[str] = Query(default=[]),
    notebook_id: str | None = None,
    current: CurrentUser = Depends(require_project_role("editor")),
    db: Session = Depends(get_db),
):
    """The page this reviewer should open next on the review screen (see
    app/services/review_order.py): the next one nobody has open after
    `after` (the page they're on or leaving), or with no `after`, after
    the last page they marked reviewed here -- unless that has caught up
    with someone else, in which case the middle of the longest stretch
    nobody is working on. `skip`: pages just refused, to pass over.

    Only says which page: opening it still takes its lease, and if
    someone took it in between, the screen asks again. `reason` is
    "next", "caught_up" or "spread" (a first page here, placed away from
    the others reviewing); `page_id` is null when there's nothing free.
    """
    try:
        choice = next_page_for(
            db, project_id, current.user.id, utcnow() - LEASE_TTL, after=after, skip=skip, notebook_id=notebook_id
        )
    except LookupError:
        raise HTTPException(status_code=404)
    if choice is None:
        return {"page_id": None}
    page, reason = choice
    return {"page_id": page.page_id, "notebook_label": page.label, "seq": page.seq, "reason": reason}


@router.get("/{page_id}/image")
def get_page_image(
    project_id: str,
    page_id: str,
    if_none_match: str | None = Header(default=None),
    current: CurrentUser = Depends(require_project_role("viewer")),
    db: Session = Depends(get_db),
):
    """The page's picture, cut from its scan's original on request (see
    app/services/page_image.py). The browser keeps its copy but asks again
    each time ("no-cache"), and gets a bodyless 304 -- no cutting -- while
    the ETag still matches; a re-rotated page gets a new ETag."""
    page = _get_page_in_project(db, project_id, page_id)
    etag = f'"{page_picture_etag(page)}"'
    headers = {"ETag": etag, "Cache-Control": "private, no-cache"}
    if if_none_match and etag in if_none_match:
        return Response(status_code=304, headers=headers)
    return Response(page_jpeg(page), media_type="image/jpeg", headers=headers)


@router.get("/{page_id}")
def get_page(project_id: str, page_id: str, current: CurrentUser = Depends(require_project_role("viewer")), db: Session = Depends(get_db)):
    page = _get_page_in_project(db, project_id, page_id)
    # Which journal and page it is, as this project shows it (a page
    # pointed to from here has its own place in this project's notebook).
    _, label, seq = resolve_display_notebook(db, page, project_id)
    return {**build_review_detail(db, page), "notebook_label": label, "seq": seq}


@router.get("/{page_id}/pictures")
def list_pictures(project_id: str, page_id: str, current: CurrentUser = Depends(require_project_role("viewer")), db: Session = Depends(get_db)):
    """The boxes drawn on this page's picture (see models.PagePicture)."""
    from app.services.page_pictures import as_dict

    return [as_dict(picture) for picture in _get_page_in_project(db, project_id, page_id).pictures]


@router.post("/{page_id}/pictures")
def create_picture(
    project_id: str,
    page_id: str,
    body: PictureBoxIn,
    background_tasks: BackgroundTasks,
    current: CurrentUser = Depends(require_project_role("editor")),
    window: str | None = Depends(review_window),
    db: Session = Depends(get_db),
):
    """Draws a box. The same `id` sent again returns the box already made
    (a double-click or a retried request makes one box, not two)."""
    from app.services.page_pictures import BadBox, as_dict, checked_box

    page = _get_page_in_project(db, project_id, page_id)
    _assert_lease_free(db, page, current, window)
    if body.id is not None:
        existing = db.get(PagePicture, body.id)
        if existing is not None:
            if existing.page_id != page.id:
                raise HTTPException(status_code=409, detail="That picture id belongs to another page.")
            return as_dict(existing)
    try:
        x0, y0, x1, y1 = checked_box(page, body.x0, body.y0, body.x1, body.y1)
    except BadBox as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    picture = PagePicture(page_id=page.id, x0=x0, y0=y0, x1=x1, y1=y1, created_by=current.user.id)
    if body.id is not None:
        picture.id = body.id
    db.add(picture)
    db.commit()
    _restitch_if_reviewed(db, page, background_tasks)
    return as_dict(picture)


@router.put("/{page_id}/pictures/{picture_id}")
def update_picture(
    project_id: str,
    page_id: str,
    picture_id: str,
    body: PictureBoxIn,
    background_tasks: BackgroundTasks,
    current: CurrentUser = Depends(require_project_role("editor")),
    window: str | None = Depends(review_window),
    db: Session = Depends(get_db),
):
    """Moves or resizes a box."""
    from app.services.page_pictures import BadBox, as_dict, checked_box

    page = _get_page_in_project(db, project_id, page_id)
    _assert_lease_free(db, page, current, window)
    picture = _get_picture_on_page(db, page, picture_id)
    try:
        picture.x0, picture.y0, picture.x1, picture.y1 = checked_box(page, body.x0, body.y0, body.x1, body.y1)
    except BadBox as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    db.commit()
    _restitch_if_reviewed(db, page, background_tasks)
    return as_dict(picture)


@router.delete("/{page_id}/pictures/{picture_id}")
def delete_picture(
    project_id: str,
    page_id: str,
    picture_id: str,
    background_tasks: BackgroundTasks,
    current: CurrentUser = Depends(require_project_role("editor")),
    window: str | None = Depends(review_window),
    db: Session = Depends(get_db),
):
    page = _get_page_in_project(db, project_id, page_id)
    _assert_lease_free(db, page, current, window)
    db.delete(_get_picture_on_page(db, page, picture_id))
    db.commit()
    _restitch_if_reviewed(db, page, background_tasks)
    return {"ok": True}


@router.get("/{page_id}/pictures/{picture_id}/image")
def get_picture_image(
    project_id: str,
    page_id: str,
    picture_id: str,
    if_none_match: str | None = Header(default=None),
    current: CurrentUser = Depends(require_project_role("viewer")),
    db: Session = Depends(get_db),
):
    """That part of the page's picture, cut out on request; cached by the
    browser the same way as the page's picture (see get_page_image)."""
    from app.services.page_pictures import picture_etag, picture_jpeg

    page = _get_page_in_project(db, project_id, page_id)
    picture = _get_picture_on_page(db, page, picture_id)
    etag = f'"{picture_etag(page, picture)}"'
    headers = {"ETag": etag, "Cache-Control": "private, no-cache"}
    if if_none_match and etag in if_none_match:
        return Response(status_code=304, headers=headers)
    return Response(picture_jpeg(page, picture), media_type="image/jpeg", headers=headers)


def _get_picture_on_page(db: Session, page: Page, picture_id: str) -> PagePicture:
    picture = db.get(PagePicture, picture_id)
    if picture is None or picture.page_id != page.id:
        raise HTTPException(status_code=404)
    return picture


def _restitch_if_reviewed(db: Session, page: Page, background_tasks: BackgroundTasks) -> None:
    """A box on a reviewed page changes the entries it's in (see
    Entry.pictures), so they're rebuilt after the response, as a text save
    does. An unreviewed page isn't stitched yet anyway."""
    if page.status == "reviewed":
        background_tasks.add_task(restitch_in_background, db.get_bind(), notebook_ids_showing(db, page))


@router.get("/{page_id}/neighbors")
def get_page_neighbors(project_id: str, page_id: str, current: CurrentUser = Depends(require_project_role("viewer")), db: Session = Depends(get_db)):
    """The last words of the page before and the first words of the page
    after (see app/services/page_neighbors.py), shown read-only around a
    page on the review screen."""
    from app.services.page_neighbors import page_neighbors

    return page_neighbors(db, _get_page_in_project(db, project_id, page_id))


@router.put("/{page_id}/text")
def update_text(
    project_id: str,
    page_id: str,
    body: PageLinesUpdate,
    background_tasks: BackgroundTasks,
    current: CurrentUser = Depends(require_project_role("editor")),
    window: str | None = Depends(review_window),
    db: Session = Depends(get_db),
):
    """A human edit, submitted as the per-line review state. Reassembled
    into paragraph-flowed text (assemble_paragraph_text) for
    page_text.text, which is what export/stitching actually consumes --
    also stashed verbatim as page_text.lines_json, since build_review_detail
    needs to redisplay the *edited* line text, not the accepted run's own
    (immutable, original-transcription) raw_json["lines"]. Confirmed as a
    real bug without this: a plain-text edit genuinely saved to
    page_text.text, but the review screen always re-read raw_json on the
    next load and silently showed the original text back, looking exactly
    like the edit had been lost. Never overwritten by a later re-run
    (page.status moving back to `ready` for retry attaches a *new* run;
    the accepted `run_id` only changes here).

    `mark_reviewed=False` (the review screen's auto-save-on-line-edit)
    persists the text without the page leaving the review queue --
    confirmed this needed splitting out: editing a line used to only
    update local browser state until the explicit "Save & mark
    reviewed" button was clicked, so navigating away first silently
    lost the edit. Auto-saving through *this same* endpoint
    unconditionally would have fixed that but introduced a worse bug --
    tweaking one word would have prematurely marked the whole page
    reviewed and pulled it out of the queue.

    A save that leaves the page reviewed ("Save & mark reviewed", or any
    later edit of a reviewed page) re-stitches every notebook the page is
    in, after the response goes out, so the reading screen and exports
    include it. Saves to a page not reviewed yet don't: stitching skips
    that page anyway.
    """
    page = _get_page_in_project(db, project_id, page_id)
    _assert_lease_free(db, page, current, window)

    if page.text is None:
        raise HTTPException(status_code=400, detail="page has no transcription run yet")
    _assert_text_version(page, body.base_version)
    lines = [line.model_dump() for line in body.lines]
    page.text.text = assemble_paragraph_text(lines)
    page.text.lines_json = lines
    page.text.edited_by_human = True
    page.text.edited_by_user_id = current.user.id
    if body.mark_reviewed:
        if page.status != "reviewed":
            # Out of the queue: this reviewer carries on after it, and
            # others keep clear of it (app/services/review_order.py).
            record_review(db, project_id, current.user.id, page.id)
        page.status = "reviewed"
    db.commit()
    if page.status == "reviewed":
        background_tasks.add_task(restitch_in_background, db.get_bind(), notebook_ids_showing(db, page))
    # The new version, for the next save from this window to be based on,
    # and the dates the saved lines now show: a date just typed or fixed
    # gets its suggestion without opening the page again.
    return {"ok": True, "text_version": page.text.version, "date_candidates": review_date_candidates(page)}


@router.put("/{page_id}/line-range")
def update_line_range(
    project_id: str,
    page_id: str,
    body: PageLineRangeUpdate,
    current: CurrentUser = Depends(require_project_role("editor")),
    window: str | None = Depends(review_window),
    db: Session = Depends(get_db),
):
    """Replaces just one entry-segment's worth of a page's lines (see
    EntryOut.segments) -- for fixing a mistake from the reading screen,
    where an entry's own combined, derived text can span several pages
    and editing it directly would be meaningless (it's rebuilt from
    scratch on every re-stitch). `start_line`/`end_line` must be exactly
    the segment's own bounds (an EntryPage's own start_line/end_line) --
    anything outside that range on the page is left untouched.

    The replacement text is split into paragraphs on blank lines, same
    convention assemble_paragraph_text already reads back out -- each
    becomes one new line, the first at start_line itself (so a date
    marker there stays on a real line) and the rest at fresh fractional
    `n`s inside [start_line, end_line) (same "insert a line between two
    real ones" convention used elsewhere, see PageLinesUpdate), so this
    can't ever land outside the segment it's meant to replace, and can't
    collide with any line n outside it either. This necessarily discards the
    original sub-segment line-by-line granularity (not recoverable once
    paragraph-flowed -- see assemble_paragraph_text), but nothing in
    page_text.text itself depended on it beyond what's already
    reconstructed by paragraph breaks.
    """
    # The reading screen's own edit-in-place path (EntryReader.tsx) takes
    # no lease of its own, but it does respect one: while someone (or
    # another of your windows) has this page open on the review screen,
    # an edit here is refused up front instead of landing underneath
    # them. The text version check covers the rest -- neither this nor a
    # review window can overwrite a change made after it loaded the page.
    page = _get_page_in_project(db, project_id, page_id)
    _assert_lease_free(db, page, current, window, reading_screen=True)
    if page.text is None:
        raise HTTPException(status_code=400, detail="page has no transcription run yet")
    _assert_text_version(page, body.base_version)

    lines = effective_lines(page)
    before = [l for l in lines if body.start_line is not None and l["n"] < body.start_line]
    after = [l for l in lines if body.end_line is not None and l["n"] >= body.end_line]

    paragraphs = [p.strip() for p in body.text.split("\n\n") if p.strip()]
    lower = body.start_line if body.start_line is not None else (before[-1]["n"] if before else 0.0)
    upper = body.end_line if body.end_line is not None else (after[0]["n"] if after else lower + len(paragraphs) + 1)
    if body.start_line is not None:
        # The first new line takes the segment's own start_line: that's
        # the line a DateMarker sits on (segments start at markers), and
        # numbering past it left the marker pointing at a line the page
        # no longer has (confirmed live on Journal 1 page 35).
        step = (upper - lower) / max(len(paragraphs), 1)
        numbers = [lower + step * i for i in range(len(paragraphs))]
    else:
        step = (upper - lower) / (len(paragraphs) + 1)
        numbers = [lower + step * (i + 1) for i in range(len(paragraphs))]
    replacement = [{"n": n, "text": p, "new_paragraph": True} for n, p in zip(numbers, paragraphs)]

    new_lines = sorted(before + replacement + after, key=lambda l: l["n"])
    page.text.text = assemble_paragraph_text(new_lines)
    page.text.lines_json = new_lines
    page.text.edited_by_human = True
    page.text.edited_by_user_id = current.user.id
    if body.mark_reviewed:
        page.status = "reviewed"
    db.commit()

    # The entry this came from is a derived, rebuilt-from-scratch view
    # (see stitch.py) -- re-stitch now so the reading screen's next
    # reload already reflects the edit, rather than showing stale text
    # until someone happens to hit "Re-stitch" themselves. Every notebook
    # showing the page, as a review save does; only its own used to be
    # (audit #40).
    for notebook_id in notebook_ids_showing(db, page):
        notebook = db.get(Notebook, notebook_id)
        if notebook is not None:
            stitch_notebook(db, notebook)
    return {"ok": True, "text_version": page.text.version}


@router.post("/{page_id}/flags/{span_id}/resolve")
def resolve_flag(project_id: str, page_id: str, span_id: str, body: FlagResolve, current: CurrentUser = Depends(require_project_role("editor")), window: str | None = Depends(review_window), db: Session = Depends(get_db)):
    """Records the human's decision on this one flagged span -- it does
    *not* splice the resolution into the page's actual line text or
    page_text.text. The review UI is responsible for applying the
    chosen replacement into its local line state and including it in
    the eventual PUT .../text save; this endpoint is just the flag's
    own bookkeeping (so the review queue's open-flag count drops, and
    there's a record of what was chosen) independent of whether/when
    the page's text is actually saved.
    """
    page = _get_page_in_project(db, project_id, page_id)
    _assert_lease_free(db, page, current, window)
    span = db.get(Span, span_id)
    if span is None or span.run.page_id != page_id:
        raise HTTPException(status_code=404)
    if body.custom_text is not None:
        span.text = body.custom_text
        span.review_status = "edited"
    elif body.accept_alt is not None:
        # In range only: too big was a 500, and -1 quietly took the last one (audit #38).
        if not 0 <= body.accept_alt < len(span.alts or []):
            raise HTTPException(status_code=422, detail=f"This flag has no alternative number {body.accept_alt}.")
        span.text = span.alts[body.accept_alt]
        span.review_status = "edited"
    else:
        span.review_status = "accepted"
    if body.clear_lang:
        span.lang = None
    elif body.lang is not None:
        span.lang = body.lang
    db.commit()
    return {"ok": True}


@router.post("/{page_id}/flags/non-english")
def create_non_english_flag(project_id: str, page_id: str, body: NonEnglishFlagCreate, current: CurrentUser = Depends(require_project_role("editor")), window: str | None = Depends(review_window), db: Session = Depends(get_db)):
    """A human tagging a word/phrase the model's own `non_english`
    detection didn't catch at all (confirmed on a real page: a Portuguese
    word that also happens to be a valid English word, read as English
    out of context) -- independent of any existing flag on that text, so
    this works on a word that was never flagged for anything else.
    """
    page = _get_page_in_project(db, project_id, page_id)
    _assert_lease_free(db, page, current, window)
    accepted_run = next((r for r in page.runs if page.text and r.id == page.text.run_id), None)
    if accepted_run is None:
        raise HTTPException(status_code=400, detail="page has no accepted transcription yet")

    # The same tag twice (a double-click) is one flag, not two (audit #26).
    # Locked first, so two at the same instant can't both find none.
    lock_for_writing(db, Page.seq, page.id)
    span = (
        db.query(Span)
        .filter_by(run_id=accepted_run.id, line=body.line, text=body.text, kind="non_english", source="human")
        .first()
    )
    if span is None:
        span = Span(
            run_id=accepted_run.id,
            line=body.line,
            text=body.text,
            reason=f"marked non-English ({body.lang})",
            kind="non_english",
            lang=body.lang,
            source="human",
            review_status="accepted",
        )
        db.add(span)
        db.flush()
        # Forces ensure_review_cache to actually recompute (it otherwise
        # no-ops whenever the OCR run id already matches) so this new span's
        # bbox gets located immediately, not just on some future unrelated
        # cache invalidation.
        accepted_run.cached_ocr_run_id = None
    elif span.lang != body.lang:  # the same text tagged again, as another language
        span.lang = body.lang
        span.reason = f"marked non-English ({body.lang})"
    db.commit()
    ensure_review_cache(db, page)
    db.refresh(span)
    return {
        "id": span.id,
        "line": span.line,
        "text": span.text,
        "alts": span.alts,
        "reason": span.reason,
        "status": span.review_status,
        "kind": span.kind,
        "lang": span.lang,
        "bbox": span.bbox,
        "bbox_approx": bool(span.bbox_approx),
    }


@router.post("/{page_id}/date-markers", response_model=DateMarkerOut)
def create_date_marker(project_id: str, page_id: str, body: DateMarkerIn, current: CurrentUser = Depends(require_project_role("editor")), window: str | None = Depends(review_window), db: Session = Depends(get_db)):
    """A human-confirmed date, anchored to one line of this page --
    stitch.py reads these (not the model's own per-page date_header) as
    the only source of entry-boundary dates, so a page can carry any
    number of them. Re-confirming the same line (same page_id+line_n)
    replaces the previous marker's date rather than erroring, since the
    review screen's "confirm this candidate" and "edit this marker" are
    the same action from the human's side.
    """
    page = _get_page_in_project(db, project_id, page_id)
    _assert_lease_free(db, page, current, window)
    # Locked first, so the same confirm twice at the same instant updates
    # one marker instead of the second failing on the one-per-line rule (audit #26).
    lock_for_writing(db, Page.seq, page.id)
    existing = db.query(DateMarker).filter_by(page_id=page_id, line_n=body.line_n).one_or_none()
    if existing is not None:
        existing.date = body.date
        existing.raw_text = body.raw_text
        marker = existing
    else:
        marker = DateMarker(page_id=page_id, line_n=body.line_n, date=body.date, raw_text=body.raw_text)
        db.add(marker)
    db.commit()
    db.refresh(marker)
    return marker


@router.get("/{page_id}/date-markers", response_model=list[DateMarkerOut])
def list_date_markers(project_id: str, page_id: str, current: CurrentUser = Depends(require_project_role("viewer")), db: Session = Depends(get_db)):
    _get_page_in_project(db, project_id, page_id)
    return db.query(DateMarker).filter_by(page_id=page_id).order_by(DateMarker.line_n).all()


@router.delete("/{page_id}/date-markers/{marker_id}")
def delete_date_marker(project_id: str, page_id: str, marker_id: str, current: CurrentUser = Depends(require_project_role("editor")), window: str | None = Depends(review_window), db: Session = Depends(get_db)):
    page = _get_page_in_project(db, project_id, page_id)
    _assert_lease_free(db, page, current, window)
    marker = db.get(DateMarker, marker_id)
    if marker is None or marker.page_id != page_id:
        raise HTTPException(status_code=404)
    db.delete(marker)
    db.commit()
    return {"ok": True}

