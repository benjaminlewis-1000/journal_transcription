"""The order the review screen works through a project's waiting pages, and
which page each reviewer opens next.

The queue is every page waiting for review, in reading order: journal by
journal (by name, numbers read as numbers: "Journal 2" before "Journal
10"), then page by page. Everyone sees the queue list in that same order.
Each reviewer carries on from their own place -- the page they're on, or
else the last page they marked reviewed (`ReviewPosition`) -- to the next
page nobody has open, wrapping from the end of the last journal back to
the start of the first.

Two people starting from the same spot would keep reaching for the same
pages, so other people's places are claims on the pages after them.
Someone's place is a page they have open, or else, for CLAIM_WINDOW after
they marked it reviewed, their last reviewed page. Reaching one -- the
next free page is at or past someone else's place -- means you've caught
up with them, and you move to the middle of the longest run of free pages
between people's places: whoever is working toward that run keeps its
first half, and you take the second. Someone with no place yet starts
there too, or at the start when nobody else is reviewing.

The review screen asks `GET .../pages/review-next` for each page it moves
on to (routers/pages.py). That only says which page; opening it still
takes the page's lease, and if someone took it in between, the screen
asks again.
"""
from __future__ import annotations

from bisect import bisect_right
from datetime import datetime, timedelta
from typing import Iterable

from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.orm import Session

from app.models import Notebook, NotebookPage, Page, ReviewPosition
from app.services.naming import natural_sort_key
from app.services.notebook_pages import notebook_membership_clause, project_membership_clause
from app.timeutil import utcnow

# How long someone's last reviewed page keeps others out of the pages after
# it once they've stopped (with no page open). Long enough that someone who
# takes a few days off comes back to their own stretch; short enough that
# someone who has stopped for good holds nobody back for more than a week.
# It's only a claim on others that runs out: their own place lasts.
CLAIM_WINDOW = timedelta(days=7)

# Why next_page picked its page, so the screen can say so when it isn't
# simply the next one.
NEXT = "next"  # the next free page after your place
CAUGHT_UP = "caught_up"  # you reached someone else's place, so you moved
SPREAD = "spread"  # your first page here, away from the others reviewing


def reading_key(label: str, notebook_id: str, seq: int) -> tuple:
    """Where a page comes in reading order. The notebook's id only splits
    two notebooks with the same name, so their pages don't interleave."""
    return (tuple(natural_sort_key(label)), notebook_id, seq)


class QueuePage:
    """A page as the review queue places it: the notebook it's shown in
    here (its own, or one of this project's that points to it), that
    notebook's label, the page's number there, and who has it open now
    (an unexpired lease), if anyone."""

    __slots__ = ("page_id", "notebook_id", "label", "seq", "held_by", "key")

    def __init__(self, page_id: str, notebook_id: str, label: str, seq: int, held_by: str | None = None):
        self.page_id = page_id
        self.notebook_id = notebook_id
        self.label = label
        self.seq = seq
        self.held_by = held_by
        self.key = reading_key(label, notebook_id, seq)

    def __repr__(self) -> str:  # for test failures
        return f"QueuePage({self.label!r} p{self.seq}, held_by={self.held_by!r})"


def _places(db: Session, project_id: str, notebook_id: str | None, held_since: datetime, *conditions) -> list[QueuePage]:
    """The pages of this project (or of one of its notebooks) that match
    `conditions`, each placed as the review queue shows it. Reads only the
    columns it needs: the queue is every waiting page, 1,450 of them on
    2026-12-30."""
    query = (
        db.query(Page.id, Page.notebook_id, Page.seq, Page.leased_by, Page.leased_at, Notebook.label, Notebook.project_id)
        .join(Notebook, Page.notebook_id == Notebook.id)
        .filter(project_membership_clause(db, project_id), *conditions)
    )
    if notebook_id:
        query = query.filter(notebook_membership_clause(db, notebook_id))
    rows = query.all()

    # Shown here through a pointer: its own notebook is another project's,
    # or isn't the one asked for (resolve_display_notebook's rule). A page
    # pointed to from two of this project's notebooks goes where it comes
    # first.
    pointed = [r.id for r in rows if r.project_id != project_id or (notebook_id and r.notebook_id != notebook_id)]
    links: dict[str, tuple[str, str, int]] = {}
    if pointed:
        link_query = (
            db.query(NotebookPage.page_id, NotebookPage.notebook_id, NotebookPage.seq, Notebook.label)
            .join(Notebook, NotebookPage.notebook_id == Notebook.id)
            .filter(NotebookPage.page_id.in_(pointed), Notebook.project_id == project_id)
        )
        if notebook_id:
            link_query = link_query.filter(NotebookPage.notebook_id == notebook_id)
        for link in link_query.all():
            place = (link.notebook_id, link.label, link.seq)
            best = links.get(link.page_id)
            if best is None or reading_key(place[1], place[0], place[2]) < reading_key(best[1], best[0], best[2]):
                links[link.page_id] = place

    out = []
    for r in rows:
        notebook, label, seq = links.get(r.id, (r.notebook_id, r.label, r.seq))
        held = r.leased_by if r.leased_by and r.leased_at is not None and r.leased_at >= held_since else None
        out.append(QueuePage(r.id, notebook, label, seq, held))
    return out


def waiting_pages(db: Session, project_id: str, held_since: datetime, notebook_id: str | None = None) -> list[QueuePage]:
    """Every page waiting for review here, in reading order: what the review
    queue lists, and what next_page walks through. `held_since`: a lease
    refreshed at or after this counts as the page being open (the router's
    LEASE_TTL ago)."""
    # A deferred page isn't journal content -- there's nothing to review,
    # even if it was transcribed before being deferred.
    pages = _places(db, project_id, notebook_id, held_since, Page.status == "transcribed", Page.deferred.is_(False))
    pages.sort(key=lambda p: (p.key, p.page_id))
    return pages


def next_page(
    queue: list[QueuePage], start: tuple | None, claims: Iterable[tuple], skip: frozenset[str] = frozenset()
) -> tuple[QueuePage, str] | None:
    """The page to open next, and why (NEXT, CAUGHT_UP or SPREAD), or None
    when every waiting page is open somewhere (or skipped).

    `queue`: waiting_pages. `start`: the reading key of the place to carry
    on from, None for someone with no place yet. `claims`: the reading
    keys of other people's places. `skip`: pages to pass over."""
    claims = list(claims)
    free = [p for p in queue if p.held_by is None and p.page_id not in skip and p.key != start]
    if not free:
        return None
    if start is not None:
        following = next((p for p in free if p.key > start), free[0])
        if not any(_on_the_way(start, claim, following.key) for claim in claims):
            return following, NEXT
        return _most_open(free, claims), CAUGHT_UP
    if not claims:
        return free[0], NEXT
    return _most_open(free, claims), SPREAD


def _on_the_way(start: tuple, claim: tuple, end: tuple) -> bool:
    """Whether `claim` lies between `start` and `end`, both included, going
    forward and wrapping from the end of the queue to its start. Someone
    at your own place counts: carrying on would be right in front of
    them."""
    if start < end:
        return start <= claim <= end
    return claim >= start or claim <= end


def _most_open(free: list[QueuePage], claims: list[tuple]) -> QueuePage:
    """The middle page of the longest run of free pages between people's
    places (`free` in reading order). The run after the last place wraps
    around to the pages before the first. Of equal runs, the first."""
    marks = sorted(set(claims))
    runs: list[list[QueuePage]] = [[] for _ in marks]
    before_first: list[QueuePage] = []
    for page in free:
        after = bisect_right(marks, page.key) - 1
        (runs[after] if after >= 0 else before_first).append(page)
    runs[-1].extend(before_first)
    longest = max(runs, key=len)
    return longest[len(longest) // 2]


def next_page_for(
    db: Session,
    project_id: str,
    user_id: str,
    held_since: datetime,
    after: str | None = None,
    skip: Iterable[str] = (),
    notebook_id: str | None = None,
    now: datetime | None = None,
) -> tuple[QueuePage, str] | None:
    """next_page for this reviewer: carrying on from `after` (the page
    they're leaving) or, with none, from the last page they marked
    reviewed here, past everyone else's places. Raises LookupError if
    `after` isn't a page of this project (or of `notebook_id`)."""
    now = now or utcnow()
    queue = waiting_pages(db, project_id, held_since, notebook_id)
    # A page open in another of your own windows is passed over, but
    # isn't anyone's claim.
    open_by = {p.held_by for p in queue if p.held_by}
    claims = [p.key for p in queue if p.held_by and p.held_by != user_id]
    positions = (
        db.query(ReviewPosition.user_id, ReviewPosition.page_id, ReviewPosition.reviewed_at)
        .filter(ReviewPosition.project_id == project_id, ReviewPosition.page_id.isnot(None))
        .all()
    )
    mine = next((pos.page_id for pos in positions if pos.user_id == user_id), None)
    # Someone with a page open is there, not at their last reviewed page.
    recent = [
        pos.page_id
        for pos in positions
        if pos.user_id != user_id and pos.user_id not in open_by and pos.reviewed_at >= now - CLAIM_WINDOW
    ]
    from_page = after or mine
    wanted = set(recent) | ({from_page} if from_page else set())
    places = {p.page_id: p for p in _places(db, project_id, notebook_id, held_since, Page.id.in_(wanted))} if wanted else {}
    if after and after not in places:
        raise LookupError(after)
    claims += [places[page_id].key for page_id in recent if page_id in places]
    start = places[from_page].key if from_page in places else None
    return next_page(queue, start, claims, frozenset(skip) | ({after} if after else frozenset()))


def record_review(db: Session, project_id: str, user_id: str, page_id: str, now: datetime | None = None) -> None:
    """Remembers `page_id` as this reviewer's place in this project's queue:
    they've just marked it reviewed. Part of the caller's transaction."""
    stmt = insert(ReviewPosition).values(project_id=project_id, user_id=user_id, page_id=page_id, reviewed_at=now or utcnow())
    db.execute(
        stmt.on_conflict_do_update(
            index_elements=[ReviewPosition.project_id, ReviewPosition.user_id],
            set_={"page_id": stmt.excluded.page_id, "reviewed_at": stmt.excluded.reviewed_at},
        )
    )


def forget_reviewer(db: Session, project_id: str, user_id: str) -> None:
    """Drops this person's place in this project (they've been removed from
    it), so it holds nobody back. Part of the caller's transaction."""
    db.query(ReviewPosition).filter_by(project_id=project_id, user_id=user_id).delete(synchronize_session=False)
