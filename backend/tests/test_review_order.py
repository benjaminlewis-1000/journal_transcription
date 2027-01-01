"""The review queue's order and each reviewer's next page
(app/services/review_order.py, routers/pages.py's review-next): carry on
from your own place, and when you catch up with someone else, move to the
middle of the most open stretch."""
from datetime import timedelta

import pytest
from sqlalchemy.orm import sessionmaker

from app.config import Settings
from app.models import IngestRun, Notebook, Page, PageText, Project, ProjectMember, ReviewPosition, Run, Scan, User
from app.services import batch_submit
from app.services.project_delete import delete_project
from app.services.review_order import (
    CAUGHT_UP,
    CLAIM_WINDOW,
    NEXT,
    SPREAD,
    QueuePage,
    next_page,
    reading_key,
)
from app.timeutil import utcnow
from app.worker import worker
from tests.conftest import TEST_CROP, add_user, auth_headers
from tests.test_ingest_drive import _FakeDriveClient, _FakeDriveFile, _FakeDriveFolder
from tests.test_scans_router import _single_page_image, _spread_image


# --- next_page on its own: journals as {label: page numbers}.


def _queue(journals: dict[str, range], held: dict[tuple[str, int], str] | None = None) -> list[QueuePage]:
    held = held or {}
    pages = [
        QueuePage(f"{label}:{seq}", f"nb-{label}", label, seq, held.get((label, seq)))
        for label, seqs in journals.items()
        for seq in seqs
    ]
    return sorted(pages, key=lambda p: p.key)


def _at(label: str, seq: int) -> tuple:
    return reading_key(label, f"nb-{label}", seq)


def _where(choice) -> tuple:
    page, reason = choice
    return page.label, page.seq, reason


def test_journal_10_comes_after_journal_2():
    queue = _queue({"Journal 10": range(2), "Journal 2": range(2), "Journal 1": range(1)})
    assert [(p.label, p.seq) for p in queue] == [
        ("Journal 1", 0), ("Journal 2", 0), ("Journal 2", 1), ("Journal 10", 0), ("Journal 10", 1)
    ]


def test_carries_on_after_your_place():
    queue = _queue({"Journal 2": range(6, 10), "Journal 3": range(5)})
    # Your last reviewed page, J2 p5, is out of the queue now.
    assert _where(next_page(queue, _at("Journal 2", 5), [])) == ("Journal 2", 6, NEXT)
    assert _where(next_page(queue, _at("Journal 2", 9), [])) == ("Journal 3", 0, NEXT)


def test_wraps_from_the_end_of_the_last_journal_to_the_start():
    queue = _queue({"Journal 2": range(3), "Journal 7": range(2)})
    assert _where(next_page(queue, _at("Journal 7", 1), [])) == ("Journal 2", 0, NEXT)


def test_a_page_open_in_your_own_other_window_is_passed_over_without_moving_you():
    queue = _queue({"Journal 2": range(10)}, held={("Journal 2", 1): "me"})
    assert _where(next_page(queue, _at("Journal 2", 0), [])) == ("Journal 2", 2, NEXT)


def test_skipped_pages_are_passed_over():
    queue = _queue({"Journal 2": range(10)})
    assert _where(next_page(queue, _at("Journal 2", 0), [], frozenset({"Journal 2:1"}))) == ("Journal 2", 2, NEXT)


def test_nothing_when_every_page_is_open_somewhere():
    queue = _queue({"Journal 2": range(2)}, held={("Journal 2", 0): "a", ("Journal 2", 1): "b"})
    assert next_page(queue, None, [_at("Journal 2", 0), _at("Journal 2", 1)]) is None


def test_catching_up_with_someone_moves_you_to_the_middle_of_the_most_open_stretch():
    # You've done Journal 2; Bea is on J3 p0. The pages after her, all 29,
    # are one stretch (it wraps round to her again): she keeps the first
    # half and you take the second, from J4 p5.
    queue = _queue({"Journal 3": range(10), "Journal 4": range(10), "Journal 5": range(10)}, held={("Journal 3", 0): "bea"})
    assert _where(next_page(queue, _at("Journal 2", 9), [_at("Journal 3", 0)])) == ("Journal 4", 5, CAUGHT_UP)


def test_reaching_someones_last_reviewed_page_counts_as_catching_up():
    # Bea stopped after J2 p4 (it's out of the queue), with nothing open.
    queue = _queue({"Journal 2": range(5, 10), "Journal 3": range(10)})
    choice = next_page(queue, _at("Journal 2", 3), [_at("Journal 2", 4)])
    assert choice[1] == CAUGHT_UP
    assert (choice[0].label, choice[0].seq) == ("Journal 3", 2)  # the middle of J2 p5..J3 p9


def test_someone_at_your_own_place_counts_as_catching_up():
    # Bea took the page you were on: carrying on would be right in front of her.
    queue = _queue({"Journal 2": range(10)}, held={("Journal 2", 3): "bea"})
    assert next_page(queue, _at("Journal 2", 3), [_at("Journal 2", 3)])[1] == CAUGHT_UP


def test_someone_well_ahead_of_you_doesnt_move_you():
    queue = _queue({"Journal 2": range(10)}, held={("Journal 2", 8): "bea"})
    assert _where(next_page(queue, _at("Journal 2", 3), [_at("Journal 2", 8)])) == ("Journal 2", 4, NEXT)


def test_catching_up_across_the_wrap_around():
    # From the end of Journal 7 the next page is back at J2 p1, past Bea on p0.
    queue = _queue({"Journal 2": range(10), "Journal 7": range(3)}, held={("Journal 2", 0): "bea"})
    assert next_page(queue, _at("Journal 7", 2), [_at("Journal 2", 0)])[1] == CAUGHT_UP


def test_with_no_place_yet_you_start_at_the_start_when_nobody_else_is_reviewing():
    queue = _queue({"Journal 2": range(6, 10), "Journal 3": range(5)})
    assert _where(next_page(queue, None, [])) == ("Journal 2", 6, NEXT)


def test_with_no_place_yet_you_start_away_from_the_others():
    # Ann is on J2 p0: the rest, 19 pages, are hers to work toward. You
    # start halfway along them.
    queue = _queue({"Journal 2": range(10), "Journal 3": range(10)}, held={("Journal 2", 0): "ann"})
    assert _where(next_page(queue, None, [_at("Journal 2", 0)])) == ("Journal 3", 0, SPREAD)


def test_the_longest_stretch_between_several_people_wins():
    # Ann on J2 p0, Bea on J2 p3, Cy on J4 p0: Bea's stretch (J2 p4..J3 p9,
    # 16 pages) is longer than Ann's (2) or Cy's (J4 p1..p9, then round to
    # before Ann: 9).
    queue = _queue(
        {"Journal 2": range(10), "Journal 3": range(10), "Journal 4": range(10)},
        held={("Journal 2", 0): "ann", ("Journal 2", 3): "bea", ("Journal 4", 0): "cy"},
    )
    claims = [_at("Journal 2", 0), _at("Journal 2", 3), _at("Journal 4", 0)]
    assert _where(next_page(queue, None, claims)) == ("Journal 3", 2, SPREAD)


def test_the_stretch_after_the_last_person_wraps_round_to_the_pages_before_the_first():
    # Only Bea, on J3 p5: her stretch is J3 p6..p9 and then, round from the
    # start, all of Journal 2 -- 14 pages, the middle being J2 p3.
    queue = _queue({"Journal 2": range(10), "Journal 3": range(6, 10)})
    assert _where(next_page(queue, None, [_at("Journal 3", 5)])) == ("Journal 2", 3, SPREAD)


def test_people_dont_collapse_onto_the_same_page_once_the_early_journals_are_done():
    # The worry this was built for: with Journals 2 and 3 finished, two
    # reviewers who both just "start at the first page" would both land
    # on J4 p0 and keep fighting over the next page. Ann, there first,
    # gets J4 p0; Bea starts half the queue away from her.
    queue = _queue({"Journal 4": range(10), "Journal 5": range(10), "Journal 6": range(10)})
    ann, _ = next_page(queue, None, [])
    assert (ann.label, ann.seq) == ("Journal 4", 0)
    ann.held_by = "ann"
    assert _where(next_page(queue, None, [ann.key])) == ("Journal 5", 5, SPREAD)


# --- Through the API, with the database.


def _user(db, name: str, role: str | None, project: Project) -> User:
    user = User(auth_subject=name, display_name=name.title())
    db.add(user)
    db.flush()
    if role:
        db.add(ProjectMember(project_id=project.id, user_id=user.id, role=role))
    db.commit()
    return user


def _project(db, tmp_path, journals: dict[str, int], name: str = "p") -> tuple[Project, dict[tuple[str, int], Page]]:
    """A project with these journals ({label: page count}), every page
    transcribed and waiting for review."""
    project = Project(name=name, source_type="local", source_path_or_folder_id=str(tmp_path / name))
    db.add(project)
    db.flush()
    pages = {}
    for label, count in journals.items():
        notebook = Notebook(project_id=project.id, label=label, sort_key=label)
        db.add(notebook)
        db.flush()
        for seq in range(count):
            scan = Scan(notebook_id=notebook.id, filename=f"{seq}.jpg", source_ref=f"/x/{label}/{seq}.jpg", file_hash=f"{label}{seq}")
            db.add(scan)
            db.flush()
            page = Page(scan_id=scan.id, notebook_id=notebook.id, seq=seq, crop=TEST_CROP, status="transcribed")
            db.add(page)
            db.flush()
            run = Run(page_id=page.id, engine="cli", model="claude-sonnet-5-5", raw_json={"lines": [{"n": 1, "text": "x"}]})
            db.add(run)
            db.flush()
            db.add(PageText(page_id=page.id, run_id=run.id, text="x"))
            pages[(label, seq)] = page
    db.commit()
    return project, pages


def _next(client, project, who: str, **params):
    resp = client.get(f"/projects/{project.id}/pages/review-next", params=params, headers=auth_headers(who))
    assert resp.status_code == 200, resp.text
    return resp.json()


def _open(client, project, page_id: str, who: str):
    resp = client.post(f"/projects/{project.id}/pages/{page_id}/lease", headers={**auth_headers(who), "X-Review-Window": f"w-{who}"})
    assert resp.status_code == 200, resp.text


def _mark_reviewed(client, project, page_id: str, who: str, mark_reviewed: bool = True):
    resp = client.put(
        f"/projects/{project.id}/pages/{page_id}/text",
        json={"lines": [{"n": 1, "text": "x", "new_paragraph": True}], "mark_reviewed": mark_reviewed},
        headers={**auth_headers(who), "X-Review-Window": f"w-{who}"},
    )
    assert resp.status_code == 200, resp.text


def _place(db, project, user):
    db.expire_all()
    pos = db.get(ReviewPosition, (project.id, user.id))
    return pos.page_id if pos else None


def test_the_queue_says_which_journal_and_page_each_is(client, db_session, tmp_path):
    project, pages = _project(db_session, tmp_path, {"Journal 10": 1, "Journal 2": 2})
    _user(db_session, "ann", "editor", project)
    resp = client.get(f"/projects/{project.id}/pages/review-queue", headers=auth_headers("ann"))
    assert [(i["notebook_label"], i["seq"]) for i in resp.json()] == [("Journal 2", 0), ("Journal 2", 1), ("Journal 10", 0)]

    page = client.get(f"/projects/{project.id}/pages/{pages[('Journal 2', 1)].id}", headers=auth_headers("ann")).json()
    assert (page["notebook_label"], page["seq"]) == ("Journal 2", 1)


def test_marking_a_page_reviewed_makes_it_your_place_and_you_carry_on_after_it(client, db_session, tmp_path):
    project, pages = _project(db_session, tmp_path, {"Journal 1": 5})
    ann = _user(db_session, "ann", "editor", project)

    assert _next(client, project, "ann")["page_id"] == pages[("Journal 1", 0)].id
    # A page opened from the list and reviewed there is where you are now.
    target = pages[("Journal 1", 2)].id
    _open(client, project, target, "ann")
    _mark_reviewed(client, project, target, "ann", mark_reviewed=False)  # an autosave isn't
    assert _place(db_session, project, ann) is None
    _mark_reviewed(client, project, target, "ann")
    assert _place(db_session, project, ann) == target

    # Coming back later: after your last page, not from the start.
    assert _next(client, project, "ann") == {
        "page_id": pages[("Journal 1", 3)].id, "notebook_label": "Journal 1", "seq": 3, "reason": "next"
    }
    # Saving an already-reviewed page again doesn't move you back.
    _mark_reviewed(client, project, pages[("Journal 1", 3)].id, "ann")
    _mark_reviewed(client, project, target, "ann")
    assert _place(db_session, project, ann) == pages[("Journal 1", 3)].id


def test_a_second_reviewer_starts_away_from_the_first_and_both_carry_on(client, db_session, tmp_path):
    project, pages = _project(db_session, tmp_path, {"Journal 1": 10, "Journal 2": 10})
    _user(db_session, "ann", "owner", project)
    _user(db_session, "bea", "editor", project)

    first = _next(client, project, "ann")
    assert (first["notebook_label"], first["seq"], first["reason"]) == ("Journal 1", 0, "next")
    _open(client, project, first["page_id"], "ann")

    bea = _next(client, project, "bea")
    assert (bea["notebook_label"], bea["seq"], bea["reason"]) == ("Journal 2", 0, "spread")
    _open(client, project, bea["page_id"], "bea")

    # Each carries on from their own page.
    assert _next(client, project, "ann", after=first["page_id"])["seq"] == 1
    after_bea = _next(client, project, "bea", after=bea["page_id"])
    assert (after_bea["notebook_label"], after_bea["seq"]) == ("Journal 2", 1)


def test_two_reviewers_never_share_a_page_and_the_one_who_catches_up_moves(client, db_session, tmp_path):
    """Played out page by page: Ann (owner) and Bea, Journal 1 already done.
    Ann works from Journal 2, Bea is started half the queue away. Each
    finishes a page and opens the next one the server names, Ann a little
    faster. When Ann reaches the pages Bea has done, she's moved to the
    middle of what's left after Bea, never onto Bea's next pages."""
    journals = {f"Journal {n}": 10 for n in range(1, 8)}
    project, pages = _project(db_session, tmp_path, journals)
    for seq in range(10):
        pages[("Journal 1", seq)].status = "reviewed"
    db_session.commit()
    _user(db_session, "ann", "owner", project)
    _user(db_session, "bea", "editor", project)
    where = {page.id: (label, seq) for (label, seq), page in pages.items()}

    on = {}
    for who in ("ann", "bea"):
        choice = _next(client, project, who)
        _open(client, project, choice["page_id"], who)
        on[who] = choice["page_id"]
    assert where[on["ann"]] == ("Journal 2", 0)
    assert where[on["bea"]] == ("Journal 5", 0)  # the middle of J2 p1..J7 p9

    jumps = []
    seen = {"ann": [], "bea": []}
    for step in range(45):
        for who in ("ann", "ann", "bea") if step % 2 else ("ann", "bea"):
            if on[who] is None:
                continue
            _mark_reviewed(client, project, on[who], who)
            choice = _next(client, project, who, after=on[who])
            on[who] = choice["page_id"]
            if on[who] is None:
                continue
            assert on[who] != on["bea" if who == "ann" else "ann"]
            if choice["reason"] == "caught_up":
                jumps.append((who, where[on[who]]))
            _open(client, project, on[who], who)
            seen[who].append(where[on[who]])

    # Ann did Journals 2-4 and then caught up with Bea, who by then had
    # done J5 p0..J6 p8 and had J6 p9 open. All that was left was Journal
    # 7, the stretch Bea was working toward: Ann was moved to its middle.
    assert jumps[0] == ("ann", ("Journal 7", 5))
    assert ("Journal 4", 9) in seen["ann"] and ("Journal 5", 1) not in seen["ann"]


def test_a_last_reviewed_page_holds_others_back_only_for_the_claim_window(client, db_session, tmp_path):
    project, pages = _project(db_session, tmp_path, {"Journal 2": 10})
    ann = _user(db_session, "ann", "owner", project)
    bea = _user(db_session, "bea", "editor", project)
    for seq in (3, 4):
        pages[("Journal 2", seq)].status = "reviewed"
    db_session.add(ReviewPosition(project_id=project.id, user_id=ann.id, page_id=pages[("Journal 2", 3)].id, reviewed_at=utcnow()))
    bea_place = ReviewPosition(
        project_id=project.id, user_id=bea.id, page_id=pages[("Journal 2", 4)].id, reviewed_at=utcnow() - CLAIM_WINDOW + timedelta(hours=1)
    )
    db_session.add(bea_place)
    db_session.commit()

    # Bea stopped after p4 yesterday-ish: Ann, after p3, has caught up with her.
    assert _next(client, project, "ann")["reason"] == "caught_up"

    bea_place.reviewed_at = utcnow() - CLAIM_WINDOW - timedelta(hours=1)
    db_session.commit()
    # A week on, Bea's stretch is open to anyone.
    assert _next(client, project, "ann") == {
        "page_id": pages[("Journal 2", 5)].id, "notebook_label": "Journal 2", "seq": 5, "reason": "next"
    }
    # ...and Bea herself still carries on after her own page.
    assert _next(client, project, "bea")["seq"] == 5


def test_someone_with_a_page_open_is_there_not_at_their_last_reviewed_page(client, db_session, tmp_path):
    project, pages = _project(db_session, tmp_path, {"Journal 2": 10, "Journal 3": 10})
    ann = _user(db_session, "ann", "owner", project)
    bea = _user(db_session, "bea", "editor", project)
    pages[("Journal 2", 3)].status = "reviewed"
    pages[("Journal 2", 4)].status = "reviewed"
    db_session.add(ReviewPosition(project_id=project.id, user_id=ann.id, page_id=pages[("Journal 2", 3)].id, reviewed_at=utcnow()))
    db_session.add(ReviewPosition(project_id=project.id, user_id=bea.id, page_id=pages[("Journal 2", 4)].id, reviewed_at=utcnow()))
    db_session.commit()
    _open(client, project, pages[("Journal 3", 5)].id, "bea")  # Bea moved on, to J3 p5

    assert _next(client, project, "ann")["page_id"] == pages[("Journal 2", 5)].id


def test_a_page_open_in_your_other_window_isnt_someone_elses_place(client, db_session, tmp_path):
    project, pages = _project(db_session, tmp_path, {"Journal 2": 4})
    _user(db_session, "ann", "owner", project)
    for seq, window in ((0, "a"), (1, "b")):
        resp = client.post(
            f"/projects/{project.id}/pages/{pages[('Journal 2', seq)].id}/lease",
            headers={**auth_headers("ann"), "X-Review-Window": window},
        )
        assert resp.status_code == 200
    # Window a, after p0: p1 is open in window b, so p2 -- carrying on, not moved.
    assert _next(client, project, "ann", after=pages[("Journal 2", 0)].id) == {
        "page_id": pages[("Journal 2", 2)].id, "notebook_label": "Journal 2", "seq": 2, "reason": "next"
    }


def test_a_reservation_left_to_run_out_isnt_anyone_being_there(client, db_session, tmp_path):
    project, pages = _project(db_session, tmp_path, {"Journal 2": 4})
    _user(db_session, "ann", "owner", project)
    bea = _user(db_session, "bea", "editor", project)
    page = pages[("Journal 2", 1)]
    page.leased_by, page.leased_at = bea.id, utcnow() - timedelta(minutes=10)  # past LEASE_TTL
    db_session.commit()
    assert _next(client, project, "ann", after=pages[("Journal 2", 0)].id) == {
        "page_id": page.id, "notebook_label": "Journal 2", "seq": 1, "reason": "next"
    }


def test_review_next_passes_over_skipped_pages(client, db_session, tmp_path):
    project, pages = _project(db_session, tmp_path, {"Journal 2": 4})
    _user(db_session, "ann", "owner", project)
    skip = [pages[("Journal 2", 0)].id, pages[("Journal 2", 1)].id]
    assert _next(client, project, "ann", skip=skip)["page_id"] == pages[("Journal 2", 2)].id


def test_review_next_says_so_when_nothing_is_free(client, db_session, tmp_path):
    project, pages = _project(db_session, tmp_path, {"Journal 2": 1})
    _user(db_session, "ann", "owner", project)
    _user(db_session, "bea", "editor", project)
    _open(client, project, pages[("Journal 2", 0)].id, "bea")
    assert _next(client, project, "ann") == {"page_id": None}


def test_review_next_refuses_a_page_of_another_project_and_a_viewer(client, db_session, tmp_path):
    project, _ = _project(db_session, tmp_path, {"Journal 2": 2})
    other, other_pages = _project(db_session, tmp_path, {"Journal 9": 1}, name="other")
    _user(db_session, "ann", "editor", project)
    viewer = _user(db_session, "vic", "viewer", project)
    assert viewer

    resp = client.get(
        f"/projects/{project.id}/pages/review-next", params={"after": other_pages[("Journal 9", 0)].id}, headers=auth_headers("ann")
    )
    assert resp.status_code == 404
    assert client.get(f"/projects/{project.id}/pages/review-next", headers=auth_headers("vic")).status_code == 403
    assert client.get(f"/projects/{other.id}/pages/review-next", headers=auth_headers("ann")).status_code == 403


def test_removing_someone_from_a_project_forgets_their_place(client, db_session, tmp_path):
    project, pages = _project(db_session, tmp_path, {"Journal 2": 3})
    bea = _user(db_session, "bea", "editor", project)
    db_session.add(ReviewPosition(project_id=project.id, user_id=bea.id, page_id=pages[("Journal 2", 1)].id, reviewed_at=utcnow()))
    db_session.commit()

    resp = client.delete(f"/admin/projects/{project.id}/members/{bea.id}", headers=auth_headers("root", "journal-admins"))
    assert resp.status_code == 200
    assert _place(db_session, project, bea) is None


def test_deleting_a_project_deletes_its_places(db_session, tmp_path):
    project, pages = _project(db_session, tmp_path, {"Journal 2": 2})
    bea = _user(db_session, "bea", "editor", project)
    db_session.add(ReviewPosition(project_id=project.id, user_id=bea.id, page_id=pages[("Journal 2", 0)].id, reviewed_at=utcnow()))
    db_session.commit()

    delete_project(db_session, project)
    db_session.commit()
    assert db_session.query(ReviewPosition).count() == 0


@pytest.mark.parametrize("where", ["primary", "pointer"])
def test_a_place_is_where_this_project_shows_the_page(client, db_session, tmp_path, where):
    """A page another project owns but this one points to is placed by the
    pointer (resolve_display_notebook's rule), in the queue and next page."""
    from app.models import NotebookPage

    project, pages = _project(db_session, tmp_path, {"Journal 2": 2})
    _user(db_session, "ann", "owner", project)
    if where == "pointer":
        owner, owned = _project(db_session, tmp_path, {"Elsewhere": 1}, name="owner")
        notebook = db_session.query(Notebook).filter_by(project_id=project.id).one()
        db_session.add(NotebookPage(notebook_id=notebook.id, page_id=owned[("Elsewhere", 0)].id, seq=5))
        db_session.commit()
    queue = client.get(f"/projects/{project.id}/pages/review-queue", headers=auth_headers("ann")).json()
    expected = [("Journal 2", 0), ("Journal 2", 1)] + ([("Journal 2", 5)] if where == "pointer" else [])
    assert [(i["notebook_label"], i["seq"]) for i in queue] == expected
    last = _next(client, project, "ann", after=pages[("Journal 2", 1)].id)
    assert (last["notebook_label"], last["seq"]) == (("Journal 2", 5) if where == "pointer" else ("Journal 2", 0))


# --- As pages keep arriving: the worker's own Drive check, Split Review,
# and claude -p (a stand-in: nothing is sent), then the review screen's own
# requests.

ADMIN = auth_headers("root", "journal-admins")


class _Drive(_FakeDriveClient):
    """A Drive folder with a subfolder per journal. A file downloads as a
    made-up picture, a tall page or a wide two-page spread, each a little
    wider than the last so no two have the same content."""

    def __init__(self):
        super().__init__({"top": {"files": [], "folders": []}})
        self.spreads: set[str] = set()

    def add(self, journal: str, *names: str, spreads: set[str] = frozenset()):
        folder = f"folder-{journal}"
        if folder not in self.tree:
            self.tree["top"]["folders"].append(_FakeDriveFolder(folder, journal))
            self.tree[folder] = {"files": [], "folders": []}
        self.tree[folder]["files"] += [_FakeDriveFile(f"id-{name}", name) for name in names]
        self.spreads |= {f"id-{name}" for name in spreads}

    def download(self, file_id, dest_path):
        n = len(self.downloaded)
        self.downloaded.append(file_id)
        if file_id in self.spreads:
            _spread_image(dest_path, width=1200 + 2 * n, spine_x=600 + n)
        else:
            _single_page_image(dest_path, width=700 + n)


@pytest.fixture
def drive_project(client, db_session, tmp_path, monkeypatch):
    """A Drive project with nothing in it yet, and its Drive."""
    drive = _Drive()
    settings = Settings(journal_data_dir=str(tmp_path), transcription_enabled=True)
    monkeypatch.setattr("app.config._base_settings", lambda: settings)
    monkeypatch.setattr("app.services.drive_client.DriveClient", lambda user_id=None: drive)
    monkeypatch.setattr("app.services.ingest_run.SessionLocal", sessionmaker(bind=db_session.bind, autoflush=False))

    class StandIn:  # for claude -p
        def __init__(self, owner_id=None):
            pass

        def transcribe_one(self, page_input, model=None):
            return {"lines": [{"n": 1, "text": "x", "new_paragraph": True}], "uncertain": []}

    monkeypatch.setattr("app.services.batch_submit.CliEngine", StandIn)
    project = Project(
        name="p", source_type="drive", source_path_or_folder_id="top", grouping_rule="subfolder", credential_owner_id=add_user(db_session, "root").id
    )
    db_session.add(project)
    db_session.commit()
    return project, drive


def _drive_check(db, project):
    """The worker's daily Drive check, made due: as if the last one were
    two days ago."""
    for run in db.query(IngestRun).filter_by(project_id=project.id):
        run.started_at -= timedelta(days=2)
        run.finished_at -= timedelta(days=2)
    db.commit()
    worker.run_auto_discovery(db)
    db.expire_all()
    assert db.query(IngestRun).filter_by(project_id=project.id).order_by(IngestRun.started_at.desc()).first().status == "done"


def _split_review(client, project, only=None):
    """Approves what Split Review lists, in its order (spreads worst split
    first, then single pages), or only the files named."""
    for item in client.get(f"/projects/{project.id}/scans/split-queue", headers=ADMIN).json():
        if only is None or item["filename"] in only:
            action = "approve-split" if item["kind"] == "spread" else "approve-single"
            assert client.post(f"/projects/{project.id}/scans/{item['scan_id']}/{action}", headers=ADMIN).status_code == 200


def _transcribe(db, project):
    batch_submit.submit_ready_pages_via_cli(db, project)
    db.expire_all()


def _file(db, page_id) -> str:
    """Which scan a page is, and which half of it: "img06a L"."""
    db.expire_all()
    page = db.get(Page, page_id)
    return page.scan.filename.removesuffix(".jpg") + ("" if page.side == "single" else f" {page.side}")


def _listed(client, db, project) -> list[str]:
    """The review queue, as files."""
    queue = client.get(f"/projects/{project.id}/pages/review-queue", headers=auth_headers("ann")).json()
    return [_file(db, item["page_id"]) for item in queue]


def _seq(db, page_id) -> int:
    db.expire_all()
    return db.get(Page, page_id).seq


def _sit_down(client, db, project, who, pages=None) -> list[tuple[str, str]]:
    """`who` reviews, moving on the way the review screen does: first from
    their own place, then each time from the page they're leaving. Stops
    after `pages` pages, or else at the first move that isn't simply the
    next page (listed, not reviewed). Each page's file and why it came."""
    done, after = [], None
    while pages is None or len(done) < pages:
        choice = _next(client, project, who, **({"after": after} if after else {}))
        if choice["page_id"] is None:
            break
        done.append((_file(db, choice["page_id"]), choice["reason"]))
        if pages is None and choice["reason"] != NEXT:
            break
        _open(client, project, choice["page_id"], who)
        _mark_reviewed(client, project, choice["page_id"], who)
        after = choice["page_id"]
    return done


def test_places_hold_while_drive_checks_and_split_review_add_pages(client, db_session, drive_project):
    """Pages keep arriving: a Drive check finds new scans, Split Review
    approves them in its own order, claude -p transcribes them. Each page
    lands in file-name order and renumbers the pages after it, but a place
    is the page itself, so each reviewer carries on right after their own.
    What lands behind everyone comes up once someone goes round from the
    end."""
    project, drive = drive_project
    db = db_session
    ann = _user(db, "ann", "editor", project)
    bob = _user(db, "bob", "editor", project)

    # Day 1: Journal 2's first 16 scans; img04 and img12 are two-page spreads.
    drive.add("Journal 2", *[f"img{i:02}.jpg" for i in range(1, 17)], spreads={"img04.jpg", "img12.jpg"})
    _drive_check(db, project)
    _split_review(client, project)
    _transcribe(db, project)
    assert _sit_down(client, db, project, "ann", pages=6)[-1] == ("img05", NEXT)
    assert _sit_down(client, db, project, "bob", pages=2) == [("img12 L", SPREAD), ("img12 R", NEXT)]
    ann_place, bob_place = _place(db, project, ann), _place(db, project, bob)
    numbers = [_seq(db, bob_place)]

    # Day 2: a page before Journal 2's first, a spread behind Ann and one
    # just ahead of her, and a journal either side of Journal 2.
    drive.add("Journal 2", "img00.jpg", "img02a.jpg", "img06a.jpg", spreads={"img02a.jpg", "img06a.jpg"})
    drive.add("Journal 1", "first01.jpg")
    drive.add("Journal 3", "third01.jpg", "third02.jpg")
    _drive_check(db, project)
    numbers.append(_seq(db, bob_place))  # img00, a single page, gets its page now, before approval
    _split_review(client, project, only={"img06a.jpg", "third01.jpg", "third02.jpg"})
    _transcribe(db, project)
    numbers.append(_seq(db, bob_place))  # img06a, a spread, gets its two on approval
    # On the list once approved and transcribed, not before (img00, first01).
    assert _listed(client, db, project) == [
        "img06", "img06a L", "img06a R", "img07", "img08", "img09", "img10", "img11", "img13", "img14", "img15", "img16", "third01", "third02"
    ]

    # Ann comes back: on from img05, through the new spread where it goes.
    assert _place(db, project, ann) == ann_place
    assert _sit_down(client, db, project, "ann", pages=5) == [
        ("img06", NEXT), ("img06a L", NEXT), ("img06a R", NEXT), ("img07", NEXT), ("img08", NEXT)
    ]

    # The rest of Split Review, later: all of it behind both of them.
    _split_review(client, project)
    _transcribe(db, project)
    numbers.append(_seq(db, bob_place))
    assert numbers == [13, 14, 16, 18]  # renumbered, but the same page all along
    assert _listed(client, db, project) == [
        "first01", "img00", "img02a L", "img02a R", "img09", "img10", "img11", "img13", "img14", "img15", "img16", "third01", "third02"
    ]

    # Bob comes back: on from his own page to the end, then round to what
    # landed behind everyone, until he reaches Ann's place and is moved.
    assert _place(db, project, bob) == bob_place
    assert _sit_down(client, db, project, "bob") == [
        ("img13", NEXT), ("img14", NEXT), ("img15", NEXT), ("img16", NEXT), ("third01", NEXT), ("third02", NEXT),
        ("first01", NEXT), ("img00", NEXT), ("img02a L", NEXT), ("img02a R", NEXT), ("img10", CAUGHT_UP),
    ]
