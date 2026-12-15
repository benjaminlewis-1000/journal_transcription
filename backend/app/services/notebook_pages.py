"""Every "which pages can project X see" / "does this page belong to
project X" check in the app must go through one of these, not a bare
`Page.notebook_id` / `Notebook.project_id` join -- that would silently
miss every page pointed in from another project via `NotebookPage` (see
that model's own docstring for why it exists and what it deliberately
does NOT cover: stitching/entries/export stay primary-notebook-only).
"""
from __future__ import annotations

from sqlalchemy import or_, update
from sqlalchemy.orm import Session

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

    all_scans = db.query(Scan).filter_by(notebook_id=scan.notebook_id).all()
    ranked = sorted(all_scans, key=lambda s: (natural_sort_key(s.filename), s.discovered_at, s.id))
    rank_index = next(i for i, s in enumerate(ranked) if s.id == scan.id)

    insert_at = 0
    for earlier in ranked[:rank_index]:
        insert_at += db.query(Page).filter_by(scan_id=earlier.id).count()

    db.execute(
        update(Page)
        .where(Page.notebook_id == scan.notebook_id, Page.seq >= insert_at)
        .values(seq=Page.seq + count)
    )
    db.execute(
        update(NotebookPage)
        .where(NotebookPage.notebook_id == scan.notebook_id, NotebookPage.seq >= insert_at)
        .values(seq=NotebookPage.seq + count)
    )
    db.flush()
    return insert_at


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
    caller that needs "this notebook's page order" (stitch.py, dates.py,
    entries.py, export.py) must go through this, carrying the seq
    alongside the page rather than reading `page.seq` directly once a
    pointer page might be in the mix.
    """
    primary = [(p, p.seq) for p in db.query(Page).filter_by(notebook_id=notebook_id).all()]
    pointer = [
        (np.page, np.seq) for np in db.query(NotebookPage).filter_by(notebook_id=notebook_id).all()
    ]
    return sorted(primary + pointer, key=lambda t: t[1])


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
