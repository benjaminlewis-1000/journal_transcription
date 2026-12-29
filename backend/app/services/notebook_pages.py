"""Every "which pages can project X see" / "does this page belong to
project X" check in the app must go through one of these, not a bare
`Page.notebook_id` / `Notebook.project_id` join -- that would silently
miss every page pointed in from another project via `NotebookPage` (see
that model's own docstring for why it exists).
"""
from __future__ import annotations

from sqlalchemy import func, or_, update
from sqlalchemy.orm import Session, selectinload

from app.models import Notebook, NotebookPage, Page, Scan


def next_notebook_seq(db: Session, notebook_id: str) -> int:
    """The next seq value for either a brand-new primary page or a new
    pointer row in this notebook -- both share one counting space (count
    of each table's existing rows for this notebook) so a primary page
    created later can never collide with a pointer's seq, or vice versa.
    Callers must flush after each add before calling this again for the
    same notebook in one batch, same reason scans.py's _next_seq (the
    primary-only predecessor of this) always has.

    Only ever used for a brand-new pointer row (ingest.py sharing a page
    in from another project) -- a scan's own primary page(s) must go
    through `insert_seq_for_scan` instead, below, so their position
    reflects filename order rather than whatever order they happened to
    be approved in. A pointer has no scan of its own in this notebook to
    rank by filename against, so it stays append-only, same as always.
    """
    primary = db.query(Page).filter_by(notebook_id=notebook_id).count()
    pointer = db.query(NotebookPage).filter_by(notebook_id=notebook_id).count()
    return primary + pointer


def insert_seq_for_scan(db: Session, scan: Scan, count: int) -> int:
    """Allocates `count` contiguous seq slots for a scan's new primary
    page(s) (1 for a single, 2 -- L then R -- for a spread), positioned
    by the scan's natural-sort filename rank among every scan in its
    notebook -- never by whatever order scans happen to get approved or
    scored in.

    Confirmed live (2026-12-15): `next_notebook_seq`'s old "always
    append" scheme let page order silently become split-review-queue
    order (itself sorted worst-split-score-first, nothing to do with
    physical page order) the instant two scans' review timing diverged
    from their filename order -- which is the common case, not an edge
    case, since the split-review queue is deliberately NOT filename-
    ordered. This fixes that at the source: wherever this scan's
    natural-sort rank falls among scans that already have pages,
    everything at or after that point shifts up by `count` to make
    room, and the new page(s) land exactly there -- so seq always
    matches filename order regardless of approval order, while staying
    exactly as dense (no gaps) as the old scheme.

    Pointer rows (see NotebookPage) share this notebook's seq space but
    aren't tied to any scan of this notebook's own, so they can't be
    ranked here -- they're shifted right along with everything else at
    or after the insertion point, same as a primary page would be.
    """
    from app.services.naming import natural_sort_key

    all_scans = db.query(Scan.id, Scan.filename, Scan.discovered_at).filter_by(notebook_id=scan.notebook_id).all()
    ranked = sorted(all_scans, key=lambda s: (natural_sort_key(s.filename), s.discovered_at, s.id))
    rank_index = next(i for i, s in enumerate(ranked) if s.id == scan.id)

    # Every scan's page count in one query, not one query per earlier scan:
    # the per-scan version made placing 100 new pages run 5,050 queries,
    # inside score_pending_scans' locked write (audit #11, 2026-12-21).
    pages_per_scan = dict(
        db.query(Page.scan_id, func.count(Page.id))
        .join(Scan, Scan.id == Page.scan_id)
        .filter(Scan.notebook_id == scan.notebook_id)
        .group_by(Page.scan_id)
    )
    insert_at = sum(pages_per_scan.get(earlier.id, 0) for earlier in ranked[:rank_index])

    _shift_seqs(db, scan.notebook_id, insert_at, count)
    return insert_at


def close_seq_gaps(db: Session, notebook_id: str, removed_seqs: list[int]) -> None:
    """Call after deleting pages (flushed) that held `removed_seqs` in this
    notebook: moves everything after each one down, so the notebook's
    seqs stay 0..n-1 with no holes. A hole isn't harmless -- stitch.py
    reads a missing seq as a missing page, splitting the entry there and
    no longer carrying its date across (audit 2026-12-15 #3).
    """
    for seq in sorted(removed_seqs, reverse=True):
        _shift_seqs(db, notebook_id, seq + 1, -1)


def _shift_seqs(db: Session, notebook_id: str, from_seq: int, delta: int) -> None:
    """Moves every primary page and pointer row at `seq >= from_seq` in
    this notebook by `delta` (either direction; the caller makes sure the
    slots it moves into are free).

    In two steps -- out to negative seqs, then back to their new places --
    because each table has a UNIQUE (notebook_id, seq) and SQLite checks
    it row by row in the middle of an UPDATE: a one-step `seq = seq + 2`
    collides as soon as the first row it moves lands on a row that hasn't
    moved yet. Confirmed: approving a scan that sorts before two or more
    already-approved spreads failed with an IntegrityError that way.
    """
    for model in (Page, NotebookPage):
        db.execute(
            update(model)
            .where(model.notebook_id == notebook_id, model.seq >= from_seq)
            .values(seq=-model.seq - 1)
        )
    for model in (Page, NotebookPage):
        db.execute(
            update(model)
            .where(model.notebook_id == notebook_id, model.seq < 0)
            .values(seq=-model.seq - 1 + delta)
        )
    db.flush()


def page_belongs_to_project(db: Session, page: Page, project_id: str) -> bool:
    """True if `page` is reachable from `project_id`, whether that's its
    own primary notebook or a pointer into one of this project's
    notebooks. `page.notebook` must already be loaded/loadable (it
    always is -- every Page has exactly one primary notebook).
    """
    if page.notebook.project_id == project_id:
        return True
    return (
        db.query(NotebookPage)
        .join(Notebook, NotebookPage.notebook_id == Notebook.id)
        .filter(NotebookPage.page_id == page.id, Notebook.project_id == project_id)
        .first()
        is not None
    )


def project_membership_clause(db: Session, project_id: str):
    """A Page-level filter, for use on a query that's already joined
    `Page` to `Notebook` via `Page.notebook_id == Notebook.id` -- matches
    a page whose primary notebook belongs to this project, OR that's
    pointer-linked into some notebook of this project.
    """
    return or_(
        Notebook.project_id == project_id,
        db.query(NotebookPage)
        .join(Notebook, NotebookPage.notebook_id == Notebook.id)
        .filter(NotebookPage.page_id == Page.id, Notebook.project_id == project_id)
        .exists(),
    )


def notebook_membership_clause(db: Session, notebook_id: str):
    """Same idea, narrowed to one specific notebook rather than a whole
    project: primary ownership of this exact notebook, OR a pointer link
    into exactly this notebook.
    """
    return or_(
        Page.notebook_id == notebook_id,
        db.query(NotebookPage).filter(NotebookPage.page_id == Page.id, NotebookPage.notebook_id == notebook_id).exists(),
    )


def pages_with_seq_for_notebook(db: Session, notebook_id: str) -> list[tuple[Page, int]]:
    """Every page visible to this notebook -- its own primary pages
    (`Page.seq`) plus anything pointed in from another project
    (`NotebookPage.seq`) -- as (page, seq) pairs, seq-ordered.

    Deliberately returns pairs rather than mutating `page.seq` itself:
    a pointer's seq is only valid *within this notebook*, and writing it
    onto the page's own mapped `seq` column would silently corrupt that
    page's real primary ordering the next time anything commits. Every
    caller that needs "this notebook's page order" (stitch.py,
    entries.py, export.py) must go through this, carrying the seq
    alongside the page rather than reading `page.seq` directly once a
    pointer page might be in the mix.
    """
    primary = [(p, p.seq) for p in db.query(Page).filter_by(notebook_id=notebook_id).options(*_page_parts()).all()]
    pointer = [
        (np.page, np.seq)
        for np in db.query(NotebookPage).filter_by(notebook_id=notebook_id).options(*_page_parts(NotebookPage.page)).all()
    ]
    return sorted(primary + pointer, key=lambda t: t[1])


def _page_parts(via=None) -> list:
    """What stitch, the reading screen and the exports read from every
    page -- its text, date markers and pictures -- loaded for all of a
    notebook's pages at once, one query each, rather than page by page as
    each is touched (audit #44: stitching the biggest notebook once
    reviewed took 1,600 queries and 1.3 s, all of it under the write
    lock). `via`: the relationship the pages are reached through."""
    parts = (Page.text, Page.date_markers, Page.pictures)
    return [selectinload(via).selectinload(part) if via is not None else selectinload(part) for part in parts]


def notebook_ids_showing(db: Session, page: Page) -> list[str]:
    """Every notebook whose entries this page is part of: its own, then
    any that point to it."""
    pointers = db.query(NotebookPage.notebook_id).filter(NotebookPage.page_id == page.id).all()
    return [page.notebook_id, *sorted({notebook_id for (notebook_id,) in pointers} - {page.notebook_id})]


def resolve_display_notebook(db: Session, page: Page, project_id: str, notebook_id: str | None = None) -> tuple[str, str, int]:
    """Which (notebook_id, notebook_label, seq) to show for this page
    within this project's (and, if given, this notebook's) context --
    the primary one if it already satisfies that, otherwise whichever
    pointer-linked notebook matches. Callers should only ever see a page
    here that `project_membership_clause`/`notebook_membership_clause`
    already matched, so the fallback below is defensive, not expected.
    """
    if page.notebook.project_id == project_id and (notebook_id is None or page.notebook_id == notebook_id):
        return page.notebook_id, page.notebook.label, page.seq
    query = (
        db.query(NotebookPage)
        .join(Notebook, NotebookPage.notebook_id == Notebook.id)
        .filter(NotebookPage.page_id == page.id, Notebook.project_id == project_id)
    )
    if notebook_id:
        query = query.filter(NotebookPage.notebook_id == notebook_id)
    link = query.first()
    if link is None:
        return page.notebook_id, page.notebook.label, page.seq
    return link.notebook_id, link.notebook.label, link.seq
