import uuid
from datetime import date, datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    JSON,
    String,
    Text,
    UniqueConstraint,
    event,
)
from sqlalchemy.orm import Mapped, mapped_column, object_session, relationship

from app.timeutil import utcnow
from app.db import Base


def _uuid() -> str:
    return str(uuid.uuid4())


class Project(Base):
    __tablename__ = "projects"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=_uuid)
    name: Mapped[str] = mapped_column(String, nullable=False)
    source_type: Mapped[str] = mapped_column(String, nullable=False)  # drive | local
    source_path_or_folder_id: Mapped[str] = mapped_column(String, nullable=False)
    # Captured once, when a Drive folder is actually picked (the folder
    # picker already knows the name at that moment) -- Drive's own API
    # has no cheap way to turn an id back into a name on every project
    # list render, so this is denormalized rather than resolved live.
    # Meaningless for source_type == "local" (the path itself is already
    # human-readable there). A project created before this field existed
    # shows the raw id until it's next edited through the folder picker.
    source_display_name: Mapped[str | None] = mapped_column(String, nullable=True)
    grouping_rule: Mapped[str] = mapped_column(String, default="subfolder")  # prefix | subfolder
    languages: Mapped[list] = mapped_column(JSON, default=list)  # e.g. ["en", "pt"]
    archived: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    # The admin whose Drive/Vision/Anthropic credentials this project uses
    # (see app/config.py's per-admin settings) -- deliberately a separate
    # concept from project_members.role == "owner" above, which is about
    # per-project access rank, not whose credentials/billing apply.
    # Nullable for rows that predate this column; get_settings(None) falls
    # back to the legacy global/bootstrap credential, so an un-backfilled
    # project doesn't break, it just isn't scoped to anyone yet.
    credential_owner_id: Mapped[str | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    credential_owner: Mapped["User"] = relationship(foreign_keys=[credential_owner_id])

    # Bumped by app/routers/scans.py's split-approval/fix endpoints
    # whenever a human actually touches a split in this project --
    # Batch-API-only auto-submit (see BATCH_AUTO_SUBMIT_SPLIT_ACTIVITY_
    # COOLDOWN_SECONDS in batch_submit.py) holds off while this is
    # recent, even above batch_min_pages, so an active split-review
    # session doesn't get sliced into several small, separately-
    # cache-written batches. Never checked for the CLI engine (it
    # already fires continuously/for free, nothing to protect) or for
    # an explicit human-triggered submit (web button or `cli submit`),
    # only the worker's own automatic tick.
    last_split_activity_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    # Written by the worker's run_auto_discovery on a failed ingest
    # attempt (e.g. a transient Google Drive API error), cleared
    # automatically the moment a later tick succeeds -- same
    # self-healing pattern as Settings.cli_credential_error. Before
    # this, an auto-discovery failure only ever reached the worker's own
    # container logs, invisible anywhere in the app, even though it's
    # the one ingestion path with no human expected to notice it's stuck
    # (see run_auto_discovery's own docstring).
    last_ingest_error: Mapped[str | None] = mapped_column(String, nullable=True)
    last_ingest_error_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # One submission (Batch API or claude -p) at a time per project (audit
    # #26: two overlapping ones each sent the same ready pages). The mark is
    # an expiry, pushed forward before each step by the submission holding
    # it (submit_lease_token), so a crash or hang frees it by itself; see
    # batch_submit.submit_lease. Cleared (both None) when a submission ends.
    submit_lease_until: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    submit_lease_token: Mapped[str | None] = mapped_column(String, nullable=True)
    # When a submission last found the mark run out without being cleared --
    # the one before it stopped partway (crash or hang). Shown on the admin
    # banner for a day.
    submit_interrupted_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # The worker's last automatic submission that failed (Batch API side),
    # for the admin banner; cleared by the next one that works.
    last_submit_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    last_submit_error_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    notebooks: Mapped[list["Notebook"]] = relationship(back_populates="project")
    members: Mapped[list["ProjectMember"]] = relationship(back_populates="project")
    people: Mapped[list["Person"]] = relationship(back_populates="project")


class User(Base):
    __tablename__ = "users"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=_uuid)
    auth_subject: Mapped[str] = mapped_column(String, unique=True, nullable=False)  # Authelia username
    display_name: Mapped[str] = mapped_column(String, nullable=False)
    email: Mapped[str | None] = mapped_column(String, nullable=True)
    is_admin: Mapped[bool] = mapped_column(Boolean, default=False)  # cached from Authelia group
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    # IANA timezone name (e.g. "America/New_York") -- a personal display
    # preference every user sets for themselves (not admin-gated the
    # way credential/project settings are), used wherever a UTC
    # timestamp is bucketed/displayed for them, e.g. the usage report's
    # day/week/month grouping. Every timestamp is still stored and sent
    # as UTC regardless; this only affects how it's grouped/shown.
    timezone: Mapped[str] = mapped_column(String, default="UTC")

    memberships: Mapped[list["ProjectMember"]] = relationship(back_populates="user")


class ProjectMember(Base):
    __tablename__ = "project_members"

    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id"), primary_key=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), primary_key=True)
    role: Mapped[str] = mapped_column(String, nullable=False)  # owner | editor | viewer

    project: Mapped["Project"] = relationship(back_populates="members")
    user: Mapped["User"] = relationship(back_populates="memberships")


class ReviewPosition(Base):
    """Each reviewer's place in a project's review queue: the last page they
    marked reviewed there. The review screen carries on after it, and for a
    while it keeps others out of the pages that follow it, so two people
    don't keep reaching for the same pages (app/services/review_order.py).
    One row per person per project, rewritten whenever "Save & mark
    reviewed" takes a page out of the queue. Not written by the reading
    screen's edits."""

    __tablename__ = "review_positions"

    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id"), primary_key=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), primary_key=True)
    # Emptied, not left pointing nowhere, if the page is ever deleted (a
    # reviewed page normally can't be: only an untouched one is re-split
    # away). The reviewer then starts as if new.
    page_id: Mapped[str | None] = mapped_column(ForeignKey("pages.id", ondelete="SET NULL"), nullable=True)
    reviewed_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utcnow)


class Notebook(Base):
    __tablename__ = "notebooks"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=_uuid)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id"), nullable=False)
    label: Mapped[str] = mapped_column(String, nullable=False)
    sort_key: Mapped[str] = mapped_column(String, nullable=False)
    layout: Mapped[str] = mapped_column(String, default="single")  # single | spread | mixed

    project: Mapped["Project"] = relationship(back_populates="notebooks")
    scans: Mapped[list["Scan"]] = relationship(back_populates="notebook")
    pages: Mapped[list["Page"]] = relationship(back_populates="notebook")
    entries: Mapped[list["Entry"]] = relationship(back_populates="notebook")


class Scan(Base):
    __tablename__ = "scans"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=_uuid)
    notebook_id: Mapped[str] = mapped_column(ForeignKey("notebooks.id"), nullable=False)
    filename: Mapped[str] = mapped_column(String, nullable=False)
    # The original's path on disk: a Drive scan's downloaded copy under
    # <data dir>/originals/<project id>/, a local-folder scan's file in
    # place. Every page picture is cut from it (app/services/page_image.py),
    # so it's the only copy of the pixels the app has -- never delete it.
    source_ref: Mapped[str] = mapped_column(String, nullable=False)
    file_hash: Mapped[str] = mapped_column(String, nullable=False, index=True)
    # The source file's size and modified time (ns) when file_hash was
    # last taken. Local-folder ingest reads a file again only when either
    # has changed (audit #16); the originals check's daily re-hash still
    # catches a change that kept both. None for Drive scans, and for a
    # local scan until the first ingest after this was added.
    source_size: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    source_mtime_ns: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    discovered_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    is_spread: Mapped[bool] = mapped_column(Boolean, default=False)
    # None: trust the auto-detected width>height heuristic. True/False:
    # a human explicitly said so (see fix_layout in routers/scans.py) --
    # every later re-score (score_pending_scans, fix_rotation) must
    # respect this instead of silently overwriting it with a fresh
    # auto-guess, or a human correction would just get clobbered the
    # next time the scan happens to get re-scored.
    is_spread_override: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    split_x: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # The spine's x at the bottom of the (rotated) image -- split_x is its
    # x at the top. None means "same as split_x," i.e. a straight vertical
    # line: the common case, and what every auto-detected score produces
    # (detect_split has no notion of tilt). Only diverges from split_x
    # after a human drags the bottom handle in the split-review UI to
    # correct a photo that wasn't trued up. Every fresh auto-rescore
    # (fix_rotation, fix_layout's spread branch, score_pending_scans)
    # resets this back to None along with split_x -- a stale diagonal
    # correction from before a rotation fix would otherwise silently
    # apply to the new, differently-oriented image.
    split_x_bottom: Mapped[int | None] = mapped_column(Integer, nullable=True)
    split_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    split_status: Mapped[str] = mapped_column(String, default="pending")  # pending|auto|reviewed
    # A human has explicitly looked at this scan (rotation, spread/single
    # classification, split line if applicable) and approved it -- the
    # hard, non-bypassable gate for real-money transcription submission
    # (see submit_ready_pages). Distinct from split_status: that's about
    # the spine-detection algorithm specifically and can legitimately be
    # "auto" forever for a non-spread scan; this is "did a person ever
    # actually look at this one," which single-page scans never got
    # before (_create_single_page ran with zero human involvement) and
    # which transcription_enabled alone cannot substitute for -- that
    # flag gates whether the API is used *at all*, not which specific
    # pages within a project are trustworthy enough to spend it on.
    human_reviewed: Mapped[bool] = mapped_column(Boolean, default=False)
    # A hash of split.py's source at the time this scan was last
    # scored (see SPLIT_ALGORITHM_VERSION) -- lets score_pending_scans
    # notice the algorithm itself changed and re-score automatically,
    # without touching anything a human already reviewed or submitted.
    split_algorithm_version: Mapped[str | None] = mapped_column(String, nullable=True)
    # The ROTATED image's pixel width (i.e. after applying `rotation`
    # below) -- set at scoring time, alongside split_x, since that's
    # already the frame split_x is expressed in. Lets the split-review
    # UI place the split-line overlay at the correct percentage instead
    # of assuming every scan is some fixed width.
    width: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # Degrees clockwise to apply before any split detection, cropping, or
    # display -- a phone/camera photo (unlike a flatbed scan) can come in
    # at any orientation. Never mutates the original itself; every
    # reader (scoring, page pictures, thumbnail serving) applies this at
    # read time. See fix_rotation in routers/scans.py for why changing
    # it always invalidates and re-runs the split score.
    rotation: Mapped[int] = mapped_column(Integer, default=0)  # 0 | 90 | 180 | 270

    # Drive-sourced scans only: the file's own Drive id and the
    # modifiedTime Drive reported at last ingest, so a rescan can tell
    # "this is the same file, unedited" from "this file was replaced in
    # Drive since we ingested it" -- source_ref alone (the downloaded
    # copy's path) can't distinguish those. content_changed_at is set the
    # moment a change is detected (Drive modifiedTime mismatch, or a
    # local file's hash changing under an already-known filename) and
    # left alone after that -- ingest only ever flags a change, it never
    # re-triggers transcription or touches review state on its own
    # (API re-runs cost money, redoing human review costs time).
    drive_file_id: Mapped[str | None] = mapped_column(String, nullable=True, index=True)
    drive_modified_time: Mapped[str | None] = mapped_column(String, nullable=True)
    content_changed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    # The original's health, kept by the worker's originals check
    # (app/services/originals_check.py). original_problem is None when
    # fine, "missing" (no file at source_ref) or "changed" (its sha256 no
    # longer matches file_hash). A page whose scan has a problem is left
    # out of transcription and Vision OCR until it clears, and the admin
    # banner lists it. original_problem_note says what the last repair
    # attempt found; original_checked_at is when the file was last hashed.
    original_problem: Mapped[str | None] = mapped_column(String, nullable=True, index=True)
    original_problem_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    original_checked_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    original_repair_tried_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    __table_args__ = (UniqueConstraint("notebook_id", "file_hash", name="uq_scan_hash_per_notebook"),)

    notebook: Mapped["Notebook"] = relationship(back_populates="scans")
    pages: Mapped[list["Page"]] = relationship(back_populates="scan")


class Page(Base):
    __tablename__ = "pages"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=_uuid)
    scan_id: Mapped[str] = mapped_column(ForeignKey("scans.id"), nullable=False, index=True)
    notebook_id: Mapped[str] = mapped_column(ForeignKey("notebooks.id"), nullable=False)
    seq: Mapped[int] = mapped_column(Integer, nullable=False)  # set only when pages are created or deleted
    side: Mapped[str] = mapped_column(String, default="single")  # L | R | single
    # Where this page sits on its scan's original -- {"rotation", "left",
    # "right"}, see app/services/page_image.py's PageCrop. The page's
    # picture is never saved: page_image.render cuts it from the original
    # with these numbers whenever it's needed. Set when the page is
    # created or re-rotated and never re-derived after, so a change to the
    # split code can't move an existing page's picture out from under its
    # OCR word boxes and line positions.
    crop: Mapped[dict] = mapped_column(JSON, nullable=False)
    status: Mapped[str] = mapped_column(
        String, default="scanned"
    )  # scanned|split_pending|ready|submitted|transcribed|reviewed|errored
    # Doubles as "became ready at" -- a Page row is only ever created
    # already in "ready" status (both _create_single_page and
    # _split_and_create_pages set it at creation time), so this needs no
    # separate "ready_at" field to let the batch-submit holding logic
    # measure how long a page has been waiting.
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    # A human has decided this page isn't journal content worth
    # transcribing (a cover, a doodle, etc) -- it's excluded from
    # transcription and Vision OCR, and stitching skips over it rather
    # than treating it as "not ready yet" (which would otherwise block
    # every later page in the notebook from stitching). It still keeps
    # its normal `status` ("ready" forever, since nothing ever submits
    # it) so the split-review "untouched" checks are unaffected. Export
    # still includes the page's image, just without any transcribed text.
    deferred: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    # Independent of `deferred`: whether this page's raw image should
    # appear in exports. A deferred page is set to True here by default
    # at the point it's deferred (there's no text for it, so showing the
    # image is the whole point), but it's a separate column rather than
    # being implied by `deferred` -- it also lets a normally-transcribed
    # page opt in on its own ("inset image"), e.g. a page that's mostly
    # text but has a sketch worth keeping, without skipping its
    # transcription.
    include_image: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    # How many times transcription has failed for this page (a bad
    # per-request batch result, an unparseable response, or a whole
    # batch that never resolved) -- reset to 0 on a successful
    # transcription or an explicit manual retry. Once it reaches
    # MAX_TRANSCRIPTION_ATTEMPTS (see batch_submit.py), the page is
    # parked at status="errored" instead of being silently resubmitted
    # forever, and surfaces in the admin setup-status banner.
    transcription_attempts: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    last_transcription_error: Mapped[str | None] = mapped_column(String, nullable=True)
    # The same for Vision OCR (audit #10): failed tries that may have been
    # billed (not ones Google refused for an account problem). At
    # vision_ocr.MAX_VISION_ATTEMPTS the worker stops trying the page, and
    # it shows on the Failed Pages screen until someone retries it.
    ocr_attempts: Mapped[int] = mapped_column(Integer, default=0, server_default="0", nullable=False)
    last_ocr_error: Mapped[str | None] = mapped_column(String, nullable=True)
    # Who currently has this page open on the review screen, and when
    # their lease was last refreshed -- lets the review queue hide/grey a
    # page someone else is actively working so two reviewers never edit
    # the same page at once (see routers/pages.py's lease endpoints).
    # Both null means unleased. A lease older than LEASE_TTL is treated
    # as expired everywhere it's checked rather than requiring a
    # background sweep -- nothing clears these columns on expiry, so a
    # stale leased_by/leased_at pair sitting here is normal, not a bug.
    leased_by: Mapped[str | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    leased_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # Which of leased_by's browser windows holds the lease (a random id
    # each review-screen window sends as X-Review-Window). The lease is
    # per window, not per person: the same reviewer with the page open in
    # two windows would otherwise have both saving whole-page line arrays
    # over each other. None = taken by a client that predates this column
    # (treated as matching any window of the same user).
    lease_window: Mapped[str | None] = mapped_column(String, nullable=True)

    __table_args__ = (UniqueConstraint("notebook_id", "seq", name="uq_page_seq_per_notebook"),)

    scan: Mapped["Scan"] = relationship(back_populates="pages")
    notebook: Mapped["Notebook"] = relationship(back_populates="pages")
    runs: Mapped[list["Run"]] = relationship(back_populates="page")
    text: Mapped["PageText"] = relationship(back_populates="page", uselist=False)
    ocr_runs: Mapped[list["OcrRun"]] = relationship(back_populates="page")
    date_markers: Mapped[list["DateMarker"]] = relationship(back_populates="page", order_by="DateMarker.line_n")
    pictures: Mapped[list["PagePicture"]] = relationship(
        back_populates="page", order_by="PagePicture.created_at", cascade="all, delete-orphan"
    )
    notebook_pages: Mapped[list["NotebookPage"]] = relationship(back_populates="page")


class NotebookPage(Base):
    """A page's PRIMARY home is still `Page.notebook_id`/`Page.seq` --
    the notebook that actually ingested/split it, and stays exactly
    where it was first ingested forever (see CLAUDE.md's multi-project
    note). This table is for every ADDITIONAL notebook -- almost always
    in a *different* project -- that references the same already-
    ingested (and maybe already-transcribed) page without re-ingesting
    it or re-paying for its transcription. Written by ingest.py when a
    Drive file it's about to ingest already has a Scan/Page(s) owned by
    a different project (see ingest_drive_folder's cross-project
    match). Never contains a row for a page's own primary notebook_id --
    that relationship is expressed by Page.notebook_id alone.

    A pointed-to page shows up in Split Review/Transcription Review/
    Failed/Deferred for every notebook that points to it, and since
    2026-12-14 (ddf592e) it's stitched into each such notebook's entries
    and exports too, at this row's `seq` (`pages_with_seq_for_notebook`
    in app/services/notebook_pages.py). So a change to it re-stitches
    every notebook that shows it (`notebook_ids_showing`).

    Editing this page's text, flags, or status from ANY notebook that
    can see it changes what every other notebook sees too -- there's
    only one Page/Run/PageText row, by design (see the "pages should
    show up in both projects... don't make it duplicate effort" decision
    this was built for) -- not an independent copy per notebook.
    """

    __tablename__ = "notebook_pages"

    notebook_id: Mapped[str] = mapped_column(ForeignKey("notebooks.id"), primary_key=True)
    page_id: Mapped[str] = mapped_column(ForeignKey("pages.id"), primary_key=True, index=True)
    seq: Mapped[int] = mapped_column(Integer, nullable=False)

    __table_args__ = (UniqueConstraint("notebook_id", "seq", name="uq_notebook_page_pointer_seq"),)

    notebook: Mapped["Notebook"] = relationship()
    page: Mapped["Page"] = relationship(back_populates="notebook_pages")


class Batch(Base):
    __tablename__ = "batches"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=_uuid)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id"), nullable=False)
    api_batch_id: Mapped[str | None] = mapped_column(String, nullable=True)
    model: Mapped[str] = mapped_column(String, nullable=False)
    settings: Mapped[dict] = mapped_column(JSON, default=dict)
    # Was declared but never actually set anywhere -- fixed alongside
    # adding poll_failures below, since a staleness check needs a real
    # "submitted at" to measure from.
    submitted_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    status: Mapped[str] = mapped_column(String, default="submitted")  # submitted|collected|failed
    # Consecutive poll/collect exceptions (network error, an expired/
    # inaccessible batch on Anthropic's side, etc) -- past
    # MAX_BATCH_POLL_FAILURES the batch is given up on (status="failed")
    # rather than retried every tick forever with no visible signal.
    poll_failures: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    error: Mapped[str | None] = mapped_column(String, nullable=True)

    runs: Mapped[list["Run"]] = relationship(back_populates="batch")


class Run(Base):
    __tablename__ = "runs"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=_uuid)
    page_id: Mapped[str] = mapped_column(ForeignKey("pages.id"), nullable=False, index=True)
    batch_id: Mapped[str | None] = mapped_column(ForeignKey("batches.id"), nullable=True)
    engine: Mapped[str] = mapped_column(String, nullable=False)  # batch | cli | realtime
    model: Mapped[str] = mapped_column(String, nullable=False)
    settings: Mapped[dict] = mapped_column(JSON, default=dict)
    raw_json: Mapped[dict] = mapped_column(JSON, default=dict)
    tokens_in: Mapped[int | None] = mapped_column(Integer, nullable=True)
    tokens_out: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # Split out from tokens_in because they're priced differently (see
    # app/services/pricing.py) -- tokens_in is the uncached portion only.
    tokens_cache_write: Mapped[int | None] = mapped_column(Integer, nullable=True)
    tokens_cache_read: Mapped[int | None] = mapped_column(Integer, nullable=True)
    cost: Mapped[float | None] = mapped_column(Float, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    # Cache for app/services/pages_review.py's line-position fusion
    # (edit-distance text match + word-count estimate) -- that's real
    # per-page compute (~1s, confirmed measured), not cheap enough to
    # redo on every page view. Valid only while cached_ocr_run_id still
    # matches the page's current OcrRun; a newer OCR run (or a different
    # Run becoming the accepted one, which has its own untouched cache
    # fields) invalidates it. Keyed by line `n` (as a string -- JSON
    # object keys are always strings) rather than positionally against
    # raw_json["lines"], since a human-inserted line (see
    # PageLinesUpdate) can get a real detected row of its own too, not
    # just the model's original lines -- row detection runs over
    # whichever lines are currently visible, which raw_json's own
    # (immutable) shape can't represent on its own.
    line_anchors: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    cached_ocr_run_id: Mapped[str | None] = mapped_column(String, nullable=True)
    # The sorted `n`s of every *inserted* line present when line_anchors
    # was computed -- row detection's own expected row count depends on
    # how many lines are currently visible (see line_anchors above), so
    # adding/removing an inserted line can change every real line's
    # detected row too, not just the inserted one's. A newer/different
    # inserted-line set invalidates the cache the same way a newer OCR
    # run does.
    cached_inserted_lines: Mapped[list | None] = mapped_column(JSON, nullable=True)

    page: Mapped["Page"] = relationship(back_populates="runs")
    batch: Mapped["Batch"] = relationship(back_populates="runs")
    spans: Mapped[list["Span"]] = relationship(back_populates="run")


class Span(Base):
    __tablename__ = "spans"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=_uuid)
    run_id: Mapped[str] = mapped_column(ForeignKey("runs.id"), nullable=False, index=True)
    line: Mapped[int] = mapped_column(Integer, nullable=False)
    text: Mapped[str] = mapped_column(Text, nullable=False)
    alts: Mapped[list] = mapped_column(JSON, default=list)
    reason: Mapped[str | None] = mapped_column(String, nullable=True)
    bbox: Mapped[dict | None] = mapped_column(JSON, nullable=True)  # word box from Vision OCR, fuzzy-matched (see app/services/ocr_align.py)
    bbox_approx: Mapped[bool | None] = mapped_column(Boolean, nullable=True)  # True if bbox is a word-count estimate, not a confirmed text match
    source: Mapped[str] = mapped_column(String, default="claude")  # claude (the transcription) | human (added on the review screen)
    kind: Mapped[str] = mapped_column(String, default="uncertain")  # uncertain|awkward|struck|non_english -- see TRANSCRIPTION_PROMPT
    review_status: Mapped[str] = mapped_column(String, default="open")  # open|accepted|edited
    # ISO 639-1 code, set on a "non_english" span (model-detected, from
    # TRANSCRIPTION_PROMPT's "non_english" list) or on any span a human
    # has tagged as intentionally non-English via the review screen --
    # never implies a text change by itself.
    lang: Mapped[str | None] = mapped_column(String, nullable=True)

    run: Mapped["Run"] = relationship(back_populates="spans")


class PagePicture(Base):
    """A box a human drew on a page's picture: that part of the page is cut
    out on request (never saved as a file, like page pictures) and shown
    alongside the transcribed text -- a drawing, a diagram, symbols the
    transcription can't render. Its corners are pixels on the page
    picture, the same space as OCR boxes and line positions (see
    page_image.py), so it stays put as long as the page's crop does.

    It goes into the text after the last line the box reaches (stitch.py
    works out where and records it on Entry.pictures); it's added, never
    instead of the transcription."""

    __tablename__ = "page_pictures"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=_uuid)
    page_id: Mapped[str] = mapped_column(ForeignKey("pages.id", ondelete="CASCADE"), nullable=False, index=True)
    x0: Mapped[int] = mapped_column(Integer, nullable=False)
    y0: Mapped[int] = mapped_column(Integer, nullable=False)
    x1: Mapped[int] = mapped_column(Integer, nullable=False)
    y1: Mapped[int] = mapped_column(Integer, nullable=False)
    created_by: Mapped[str | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)

    page: Mapped["Page"] = relationship(back_populates="pictures")


class DateMarker(Base):
    """A confirmed date, anchored to one line of one page. Unlike the old
    page-level `date_header`, a page can carry any number of these -- the
    top of a page can continue the previous page's date while a marker
    partway down starts a new one, and in principle a page could have
    several. `stitch.py` reads these (sorted by `line_n`) as the only
    source of entry-boundary dates; `date_header`/`starts_new_entry`
    (one-marker-per-page) is retired. `line_n` matches the `n` of some
    line in the page's current lines (see pages_review.py) -- including
    an inserted line (fractional n) added specifically to hold a date the
    model missed, e.g. a header that never made it into the transcription.
    """

    __tablename__ = "date_markers"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=_uuid)
    page_id: Mapped[str] = mapped_column(ForeignKey("pages.id"), nullable=False)
    line_n: Mapped[float] = mapped_column(Float, nullable=False)
    date: Mapped[date] = mapped_column(Date, nullable=False)
    # The text the marker was read from/confirmed against, kept for
    # display/audit even though `date` is the only field stitch.py reads.
    raw_text: Mapped[str | None] = mapped_column(String, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    page: Mapped["Page"] = relationship(back_populates="date_markers")

    __table_args__ = (UniqueConstraint("page_id", "line_n", name="uq_date_marker_page_line"),)


# --- Vision OCR: where each word sits on the page image (see pages_review.py) ---


class OcrRun(Base):
    __tablename__ = "ocr_runs"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=_uuid)
    page_id: Mapped[str] = mapped_column(ForeignKey("pages.id"), nullable=False, index=True)
    engine: Mapped[str] = mapped_column(String, default="google_vision")
    raw_json: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    # Every word Vision found on the page, in Vision's own order, as one
    # list: {"word", "box": [x0, y0, x1, y1, ...] (the word's corner
    # points, flattened), "conf": Vision's confidence, "para": Vision's
    # paragraph number}. Built with ocr_align.pack_word, read back with
    # ocr_align.unpack_box. One list per page rather than a row per word
    # (audit 2026-12-15 #15): a page's words are only ever read all at
    # once, and the old ocr_words table was 82% of the database.
    words: Mapped[list | None] = mapped_column(JSON, nullable=True, default=list)

    page: Mapped["Page"] = relationship(back_populates="ocr_runs")


class PageText(Base):
    __tablename__ = "page_text"

    page_id: Mapped[str] = mapped_column(ForeignKey("pages.id"), primary_key=True)
    run_id: Mapped[str] = mapped_column(ForeignKey("runs.id"), nullable=False)  # the accepted run
    text: Mapped[str] = mapped_column(Text, nullable=False)
    # The review screen's own per-line edits, overlaid onto the accepted
    # run's raw_json["lines"] text by line number (`n`) when building the
    # review response -- `text` above (paragraph-flowed) is what export/
    # stitching actually consumes and can't be used to redisplay a line's
    # edited text verbatim. None means "never edited per-line" (predates
    # this column, or only ever resolved via flags) -- raw_json is read
    # as-is in that case.
    lines_json: Mapped[list | None] = mapped_column(JSON, nullable=True)
    edited_by_human: Mapped[bool] = mapped_column(Boolean, default=False)
    edited_by_user_id: Mapped[str | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    # Changes on every write to this row (see _bump_page_text_version
    # below), so an editor can say which version its edit started from and
    # have it refused if the text has changed since -- whoever changed it
    # (another window, the reading screen, a new transcription result).
    # A random value rather than a counter: a row deleted and recreated
    # must never repeat a version a client is still holding. Nullable in
    # the DB only because the column was added later (backfilled then).
    version: Mapped[str] = mapped_column(String, nullable=True, default=_uuid)

    page: Mapped["Page"] = relationship(back_populates="text")


@event.listens_for(PageText, "before_update")
def _bump_page_text_version(mapper, connection, target: PageText) -> None:
    # before_update also fires for rows that are merely "dirty" with no
    # net column change -- only a real change gets a new version.
    session = object_session(target)
    if session is not None and session.is_modified(target, include_collections=False):
        target.version = _uuid()


class Entry(Base):
    __tablename__ = "entries"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=_uuid)
    notebook_id: Mapped[str] = mapped_column(ForeignKey("notebooks.id"), nullable=False)
    date: Mapped[date | None] = mapped_column(Date, nullable=True)
    date_source: Mapped[str] = mapped_column(String, default="inferred")  # header|inferred|manual
    text: Mapped[str] = mapped_column(Text, nullable=False)
    # Where one page's contribution to `text` ends and the next begins --
    # a list of {"offset": <char index into text>, "page_seq": <int>}, one
    # per segment boundary (not the first segment's own start, since
    # there's nothing before it to mark a break from). Assessment-only:
    # the reading screen can render a toggleable marker at each offset so
    # a human can see which page an inferred/undated stretch actually
    # came from, but nothing in export reads this. A segment two pages
    # merged mid-sentence (see stitch.py's merge_or_append) has no
    # recoverable split point, so it has no entry here even though two
    # pages contributed to it.
    page_breaks: Mapped[list | None] = mapped_column(JSON, nullable=True)
    # Where each boxed picture (PagePicture) goes in `text`, worked out by
    # stitch.py: {"offset": <char index into text>, "picture_id", "page_id",
    # "page_seq"}, in text order. Unlike page_breaks this IS part of the
    # output: the reading screen and every export put the picture there.
    pictures: Mapped[list | None] = mapped_column(JSON, nullable=True)

    notebook: Mapped["Notebook"] = relationship(back_populates="entries")
    entry_pages: Mapped[list["EntryPage"]] = relationship(back_populates="entry")
    mentions: Mapped[list["Mention"]] = relationship(back_populates="entry")


class EntryPage(Base):
    __tablename__ = "entry_pages"

    entry_id: Mapped[str] = mapped_column(ForeignKey("entries.id"), primary_key=True)
    page_id: Mapped[str] = mapped_column(ForeignKey("pages.id"), primary_key=True, index=True)
    order: Mapped[int] = mapped_column(Integer, nullable=False)
    # None/None = the entry spans the whole page, as always. Set only
    # when a DateMarker splits this page mid-way: start_line is the
    # marker's line_n that opened this entry's segment on this page (None
    # if the entry just continues onto this page from a previous one),
    # end_line is the next marker's line_n that closed it (None if the
    # entry runs to the end of this page).
    start_line: Mapped[float | None] = mapped_column(Float, nullable=True)
    end_line: Mapped[float | None] = mapped_column(Float, nullable=True)

    entry: Mapped["Entry"] = relationship(back_populates="entry_pages")


class Person(Base):
    """People mentioned in the journal (with Mention, below) -- a planned
    feature, not built yet: nothing creates either, and their unused
    routes were removed on 2026-12-22 (they let a double-click make two
    of the same person). When it's built, decide what counts as the same
    person first: two different people can share a name."""

    __tablename__ = "people"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=_uuid)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id"), nullable=False)
    canonical_name: Mapped[str] = mapped_column(String, nullable=False)
    role: Mapped[str | None] = mapped_column(String, nullable=True)  # companion|member|investigator|...
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)

    project: Mapped["Project"] = relationship(back_populates="people")
    mentions: Mapped[list["Mention"]] = relationship(back_populates="person")


class Mention(Base):
    __tablename__ = "mentions"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=_uuid)
    person_id: Mapped[str] = mapped_column(ForeignKey("people.id"), nullable=False)
    entry_id: Mapped[str] = mapped_column(ForeignKey("entries.id"), nullable=False)
    page_id: Mapped[str] = mapped_column(ForeignKey("pages.id"), nullable=False)
    surface_form: Mapped[str] = mapped_column(String, nullable=False)  # name variant as written

    person: Mapped["Person"] = relationship(back_populates="mentions")
    entry: Mapped["Entry"] = relationship(back_populates="mentions")


# --- Admin / activity tracking ---


class ActivitySession(Base):
    __tablename__ = "activity_sessions"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=_uuid)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), nullable=False)
    # Null means time spent on admin tasks (Admin panel / Settings), not
    # inside any specific project -- otherwise that time was invisible to
    # the usage report entirely.
    project_id: Mapped[str | None] = mapped_column(ForeignKey("projects.id"), nullable=True)
    started_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class AuditLog(Base):
    __tablename__ = "audit_log"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=_uuid)
    actor_user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), nullable=False)
    action: Mapped[str] = mapped_column(String, nullable=False)
    target: Mapped[str] = mapped_column(String, nullable=False)
    details: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class CliCallLog(Base):
    """One row per real `claude -p` invocation attempt (success, skip, or
    failure alike -- a bad-credential or malformed-response call still
    used a real turn against the admin's Pro/Max plan, same as a
    successful one) -- see app/services/cli_usage.py, which is the only
    writer and reader. Append-only and owner-scoped (Project.
    credential_owner_id, same meaning as everywhere else multi-admin);
    deliberately not a mutable running counter, so the 5h/day/week
    windows are each just a range query over called_at rather than
    needing their own separate reset bookkeeping.
    """

    __tablename__ = "cli_call_log"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=_uuid)
    owner_id: Mapped[str] = mapped_column(String, nullable=False, index=True)
    called_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)


class IngestRun(Base):
    """One row per ingest attempt (manually triggered from the UI, or the
    worker's auto-discovery tick), updated incrementally as it runs so
    the frontend can poll it for a progress display -- "walking through
    folders" (phase=listing, total_files not set yet), "found N files"
    (total_files set), "adding to database" (phase=adding,
    processed_files ticking up), then done/failed.
    """

    __tablename__ = "ingest_runs"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=_uuid)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id"), nullable=False)
    status: Mapped[str] = mapped_column(String, default="running")  # running | done | failed
    phase: Mapped[str] = mapped_column(String, default="listing")  # listing | adding | done
    total_files: Mapped[int | None] = mapped_column(Integer, nullable=True)
    processed_files: Mapped[int] = mapped_column(Integer, default=0)
    added_count: Mapped[int] = mapped_column(Integer, default=0)
    # Filenames whose underlying source file changed since a previous
    # ingest (Drive modifiedTime mismatch, or a local file's hash
    # changing under an already-known name) -- surfaced as a warning
    # only. Ingest never re-triggers transcription or touches review
    # state on its own; a human decides what, if anything, to do about it.
    changed_files: Mapped[list] = mapped_column(JSON, default=list)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    started_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # Moved on every step; a "running" run that hasn't moved for
    # ingest_run.STALLED_AFTER has stopped (the api restarted under it) and
    # is marked failed rather than shown as running forever.
    last_progress_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
