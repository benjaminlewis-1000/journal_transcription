from datetime import date, datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, StringConstraints


class ProjectCreate(BaseModel):
    name: str
    source_type: str  # drive | local
    source_path_or_folder_id: str
    # Captured from the Drive folder picker at selection time (it already
    # has the name in hand) -- meaningless for source_type == "local".
    source_display_name: str | None = None
    grouping_rule: str = "subfolder"
    languages: list[str] = []


class ProjectUpdate(BaseModel):
    """All fields optional, like SettingsUpdate -- an omitted field is
    left unchanged (the route reads this with `exclude_unset=True`).
    Deliberately excludes `credential_owner_id`: transferring a project
    to a different admin isn't something this endpoint does.
    """

    name: str | None = None
    source_type: str | None = None
    source_path_or_folder_id: str | None = None
    source_display_name: str | None = None
    grouping_rule: str | None = None
    languages: list[str] | None = None


class ProjectOut(BaseModel):
    id: str
    name: str
    source_type: str
    source_path_or_folder_id: str
    source_display_name: str | None = None
    grouping_rule: str
    languages: list[str]
    archived: bool
    # Review progress, for the project tile -- filled in by the project
    # list only (see list_my_projects). "Done" = marked reviewed, or set
    # aside as not journal content (deferred): either way a person has
    # decided it and it won't come up for review.
    pages_done: int | None = None
    pages_total: int | None = None
    # The asking person's role in this project (auth.project_roles), so
    # screens can leave out what it doesn't allow (audit #33).
    my_role: str | None = None
    # Whether they may manage it: edit it, add or remove its members
    # (auth.manages_project). The admin screen offers Members only then: a
    # refused members list would send the whole app to /forbidden.
    can_manage: bool | None = None

    model_config = ConfigDict(from_attributes=True)


class MemberIn(BaseModel):
    # An Authelia username. Spaces around it are dropped (a copied name
    # often has one, and the login would never match it); blank is refused.
    auth_subject: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
    # Any other text was saved as given, and then every request that person
    # made failed (auth._ROLE_RANK has no such key; audit #38).
    role: Literal["owner", "editor", "viewer"]


class NotebookOut(BaseModel):
    id: str
    label: str
    layout: str
    # Whether this notebook has at least one "reviewed" page -- the
    # reading screen only ever shows stitched entries (see stitch.py's
    # READY_FOR_STITCH), which are built exclusively from reviewed
    # pages, never merely-transcribed ones. Confirmed live (2026-12-15):
    # gating this on "transcribed or reviewed" instead left Read enabled
    # for notebooks with hundreds of transcribed-but-unreviewed pages
    # and zero actual entries -- enabled, but genuinely empty.
    has_reviewed_pages: bool = False

    model_config = ConfigDict(from_attributes=True)


class NotebookLayoutUpdate(BaseModel):
    layout: str


class SplitFix(BaseModel):
    scan_id: str
    split_x: int
    split_x_bottom: int | None = None


class RotationFix(BaseModel):
    scan_id: str
    rotation: int  # degrees clockwise: 0 | 90 | 180 | 270


class LayoutFix(BaseModel):
    scan_id: str
    is_spread: bool


class DeferPage(BaseModel):
    deferred: bool = True


class PictureBoxIn(BaseModel):
    """A box drawn on a page's picture, in the picture's own pixels (see
    models.PagePicture). `id`, on a create, is made by the browser: the
    same create sent twice (a double-click, a retried request) then makes
    one box, not two."""

    model_config = ConfigDict(extra="forbid")

    id: str | None = None
    x0: int
    y0: int
    x1: int
    y1: int


class SetIncludeImage(BaseModel):
    include_image: bool = True


class ApproveSplitBody(BaseModel):
    defer_left: bool = False
    defer_right: bool = False


class PageTextUpdate(BaseModel):
    text: str


class ReviewLineUpdate(BaseModel):
    # float, not int: an inserted line (see PageLinesUpdate) sits between
    # two existing lines at a fractional n (e.g. 13.5 between 13 and 14)
    # rather than renumbering everything after it.
    n: float
    text: str
    new_paragraph: bool = False


class DateMarkerIn(BaseModel):
    line_n: float
    date: date
    raw_text: str | None = None


class DateMarkerOut(BaseModel):
    id: str
    page_id: str
    line_n: float
    date: date
    raw_text: str | None

    model_config = ConfigDict(from_attributes=True)


class PageLinesUpdate(BaseModel):
    """Per-line review edits -- reassembled server-side into the
    paragraph-flowed text page_text.text actually stores (see
    app/services/pages_review.py's assemble_paragraph_text).

    `mark_reviewed` defaults to True (the explicit "Save & mark
    reviewed" button's long-standing behavior) -- the review screen's
    auto-save-on-line-edit passes False, so editing one line doesn't
    silently pull the whole page out of the review queue before the
    human's actually done with it.
    """

    lines: list[ReviewLineUpdate]
    mark_reviewed: bool = True
    # The page_text.version this edit was made against (from the page
    # detail, or the previous save's response). If the text has changed
    # since, the save is refused (409) instead of overwriting that change.
    # None skips the check -- only clients predating it send that.
    base_version: str | None = None


class NonEnglishFlagCreate(BaseModel):
    line: int
    text: str
    lang: str


class FlagResolve(BaseModel):
    accept_alt: int | None = None
    custom_text: str | None = None
    # ISO 639-1 code -- a human confirming (or correcting) that this span
    # is intentionally non-English. Independent of accept_alt/custom_text:
    # can be set alongside either, or completely on its own ("accept as-is,
    # also it's Portuguese").
    lang: str | None = None
    # Removes the span's language tag -- a model-detected one that's wrong
    # (confirmed live: the English word "Portuguese" detected as
    # Portuguese) or a human's mistaken one. A separate flag rather than
    # `lang: null`, which clients already send to mean "leave it as is".
    clear_lang: bool = False


class EntrySegmentOut(BaseModel):
    # One of an entry's own EntryPage rows, with that page's own slice
    # of text already resolved -- lets the reading screen edit a page's
    # own contribution to an entry in isolation (see PageLineRangeUpdate)
    # rather than editing the entry's combined, derived `text` directly.
    page_id: str
    page_seq: int
    start_line: float | None
    end_line: float | None
    text: str
    # The page's page_text.version when this was read -- sent back as
    # PageLineRangeUpdate.base_version when saving an edit to it.
    text_version: str | None = None


class EntryOut(BaseModel):
    id: str
    date: date | None
    date_source: str
    text: str
    # Assessment-only (see Entry.page_breaks docstring) -- each entry
    # {"offset": <char index into text>, "page_seq": <int | None>} per
    # page-boundary within this entry's text, for a toggleable marker in
    # the reading screen, not meant to affect any exported output.
    page_breaks: list[dict] | None
    # Where each boxed picture goes in `text` (see Entry.pictures) -- part
    # of the output, unlike page_breaks.
    pictures: list[dict] = []
    segments: list[EntrySegmentOut]

    model_config = ConfigDict(from_attributes=True)


class PageLineRangeUpdate(BaseModel):
    # Mirrors an EntryPage's own start_line/end_line exactly -- the
    # half-open interval `[start_line, end_line)` (see
    # pages_review.segment_lines) identifying which of the page's lines
    # this edit replaces. None means unbounded on that side.
    start_line: float | None
    end_line: float | None
    text: str
    mark_reviewed: bool = True
    # Same as PageLinesUpdate.base_version (from EntrySegmentOut.text_version).
    base_version: str | None = None


class HeartbeatIn(BaseModel):
    project_id: str | None = None  # None = time spent on admin tasks, not inside a project


class SettingsUpdate(BaseModel):
    """All fields optional and default to None, which means "leave
    unchanged" -- the route reads this with `exclude_unset=True` so a
    field the client never sent isn't mistaken for "clear this to empty".
    Send an explicit "" to actually clear a string field (e.g. the
    Anthropic key).

    Deliberately absent (audit 2026-12-15 #7), and rejected with a 422
    rather than silently ignored (`extra="forbid"`):
    - the credential *path* fields (google_service_account_file,
      google_oauth_client_secret_file, google_oauth_token_cache,
      claude_credentials_file): they're derived per admin under
      per_admin_secrets_dir(), and letting an admin set them meant
      reading another admin's credential or pointing the upload
      endpoints at any file the api can write (e.g. the database).
    - the app-wide auth fields (authelia_*_header, journal_admin_group):
      env-only, like authelia_verify_url already was. Any admin could
      otherwise lock everyone out, or set the admin group to one every
      user is in. The settings page shows them read-only.
    """

    model_config = ConfigDict(extra="forbid")

    google_auth_mode: str | None = None
    anthropic_api_key: str | None = None
    journal_default_engine: str | None = None
    journal_default_model: str | None = None
    google_vision_enabled: bool | None = None
    transcription_enabled: bool | None = None
    batch_min_pages: int | None = None
    cli_max_calls_per_5h: int | None = None
    cli_max_calls_per_day: int | None = None
    cli_max_calls_per_week: int | None = None
    cli_week_reset_day: str | None = None
    cli_week_reset_time: str | None = None
    cli_timezone: str | None = None
    cli_heartbeat_interval_hours: int | None = None


class UsageOut(BaseModel):
    user_id: str
    project_id: str
    seconds_active: float
    day: str
