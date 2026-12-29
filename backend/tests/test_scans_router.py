import io
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from app.config import Settings
from app.models import Notebook, Page, Project, Scan
from app.routers.scans import score_pending_scans
from app.services import page_image
from tests.conftest import TEST_CROP, auth_headers, local_scans_folder


def _make_project(client, headers, tmp_path, monkeypatch):
    monkeypatch.setattr("app.config._base_settings", lambda: Settings(journal_data_dir=str(tmp_path)))
    resp = client.post(
        "/projects",
        json={"name": "Mission", "source_type": "local", "source_path_or_folder_id": str(local_scans_folder(tmp_path)), "languages": ["en"]},
        headers=headers,
    )
    return resp.json()["id"]


def _spread_image(path, width=1200, height=800, spine_x=600):
    arr = np.full((height, width), 230, dtype=np.uint8)
    arr[:, spine_x - 10:spine_x + 10] = 30
    Image.fromarray(arr, mode="L").convert("RGB").save(path, "JPEG")


def _single_page_image(path, width=700, height=1000):
    arr = np.full((height, width), 230, dtype=np.uint8)
    Image.fromarray(arr, mode="L").convert("RGB").save(path, "JPEG")


def test_a_non_spread_scan_becomes_a_single_page_automatically(client, db_session, tmp_path, monkeypatch):
    headers = auth_headers("root", "journal-admins")
    project_id = _make_project(client, headers, tmp_path, monkeypatch)
    notebook = Notebook(project_id=project_id, label="nb", sort_key="nb", layout="single")
    db_session.add(notebook)
    db_session.flush()

    img_path = tmp_path / "page1.jpg"
    _single_page_image(img_path)
    scan = Scan(notebook_id=notebook.id, filename="page1.jpg", source_ref=str(img_path), file_hash="h1")
    db_session.add(scan)
    db_session.commit()

    score_pending_scans(db_session, notebook.id)

    db_session.refresh(scan)
    assert scan.is_spread is False
    assert scan.split_status == "auto"
    pages = db_session.query(Page).filter_by(scan_id=scan.id).all()
    assert len(pages) == 1
    assert pages[0].side == "single"
    assert pages[0].status == "ready"

    # A Page exists already (no split line to draw), but it's still
    # unreviewed by a human -- shows up in the queue as a "single" kind
    # entry rather than being skipped entirely.
    resp = client.get(f"/projects/{project_id}/scans/split-queue", headers=headers)
    assert [item["scan_id"] for item in resp.json()] == [scan.id]
    assert resp.json()[0]["kind"] == "single"


def test_a_spread_scan_is_left_pending_for_manual_split_review(client, db_session, tmp_path, monkeypatch):
    headers = auth_headers("root", "journal-admins")
    project_id = _make_project(client, headers, tmp_path, monkeypatch)
    notebook = Notebook(project_id=project_id, label="nb", sort_key="nb", layout="single")
    db_session.add(notebook)
    db_session.flush()

    img_path = tmp_path / "spread1.jpg"
    _spread_image(img_path)
    scan = Scan(notebook_id=notebook.id, filename="spread1.jpg", source_ref=str(img_path), file_hash="h2")
    db_session.add(scan)
    db_session.commit()

    score_pending_scans(db_session, notebook.id)

    db_session.refresh(scan)
    assert scan.is_spread is True
    assert scan.split_status == "pending"
    assert db_session.query(Page).filter_by(scan_id=scan.id).count() == 0

    resp = client.get(f"/projects/{project_id}/scans/split-queue", headers=headers)
    assert [item["scan_id"] for item in resp.json()] == [scan.id]


def test_split_queue_surfaces_a_legacy_spread_scan_stuck_at_auto(client, db_session, tmp_path, monkeypatch):
    # Confirmed live (2026-12-14): a batch of legacy spread scans had
    # split_status="auto" -- a value no current code path ever assigns
    # to an is_spread=True scan -- with human_reviewed still False. The
    # old query (split_status == "pending") never surfaced them, so
    # their pages sat at status="ready" forever with no way to reach
    # Split Review at all.
    headers = auth_headers("root", "journal-admins")
    project_id = _make_project(client, headers, tmp_path, monkeypatch)
    notebook = Notebook(project_id=project_id, label="nb", sort_key="nb", layout="single")
    db_session.add(notebook)
    db_session.flush()

    img_path = tmp_path / "legacy_spread.jpg"
    _spread_image(img_path)
    scan = Scan(
        notebook_id=notebook.id,
        filename="legacy_spread.jpg",
        source_ref=str(img_path),
        file_hash="h-legacy",
        is_spread=True,
        split_status="auto",
        split_x=600,
        split_score=0.5,
    )
    db_session.add(scan)
    db_session.commit()

    resp = client.get(f"/projects/{project_id}/scans/split-queue", headers=headers)
    assert [item["scan_id"] for item in resp.json()] == [scan.id]


def test_approve_single_marks_a_non_spread_scan_human_reviewed(client, db_session, tmp_path, monkeypatch):
    headers = auth_headers("root", "journal-admins")
    project_id = _make_project(client, headers, tmp_path, monkeypatch)
    notebook = Notebook(project_id=project_id, label="nb", sort_key="nb", layout="single")
    db_session.add(notebook)
    db_session.flush()

    img_path = tmp_path / "single_needs_review.jpg"
    _single_page_image(img_path)
    scan = Scan(notebook_id=notebook.id, filename="single_needs_review.jpg", source_ref=str(img_path), file_hash="hsingle")
    db_session.add(scan)
    db_session.commit()
    score_pending_scans(db_session, notebook.id)

    db_session.refresh(scan)
    assert scan.human_reviewed is False

    resp = client.post(f"/projects/{project_id}/scans/{scan.id}/approve-single", headers=headers)
    assert resp.status_code == 200

    db_session.refresh(scan)
    assert scan.human_reviewed is True
    # Leaves the queue once reviewed.
    resp = client.get(f"/projects/{project_id}/scans/split-queue", headers=headers)
    assert resp.json() == []


def test_approve_single_rejects_a_spread_scan(client, db_session, tmp_path, monkeypatch):
    headers = auth_headers("root", "journal-admins")
    project_id = _make_project(client, headers, tmp_path, monkeypatch)
    notebook = Notebook(project_id=project_id, label="nb", sort_key="nb", layout="single")
    db_session.add(notebook)
    db_session.flush()

    img_path = tmp_path / "actually_spread.jpg"
    _spread_image(img_path)
    scan = Scan(notebook_id=notebook.id, filename="actually_spread.jpg", source_ref=str(img_path), file_hash="hspread")
    db_session.add(scan)
    db_session.commit()
    score_pending_scans(db_session, notebook.id)

    resp = client.post(f"/projects/{project_id}/scans/{scan.id}/approve-single", headers=headers)
    assert resp.status_code == 400


def test_approve_split_creates_left_and_right_pages(client, db_session, tmp_path, monkeypatch):
    headers = auth_headers("root", "journal-admins")
    project_id = _make_project(client, headers, tmp_path, monkeypatch)
    notebook = Notebook(project_id=project_id, label="nb", sort_key="nb", layout="single")
    db_session.add(notebook)
    db_session.flush()

    img_path = tmp_path / "spread2.jpg"
    _spread_image(img_path)
    scan = Scan(notebook_id=notebook.id, filename="spread2.jpg", source_ref=str(img_path), file_hash="h3")
    db_session.add(scan)
    db_session.commit()
    score_pending_scans(db_session, notebook.id)

    resp = client.post(f"/projects/{project_id}/scans/{scan.id}/approve-split", headers=headers)
    assert resp.status_code == 200
    pages = db_session.query(Page).filter_by(scan_id=scan.id).order_by(Page.side).all()
    assert [p.side for p in pages] == ["L", "R"]
    db_session.refresh(scan)
    assert scan.split_status == "reviewed"
    assert scan.human_reviewed is True


def test_approve_split_can_defer_one_half_as_a_cover_or_doodle(client, db_session, tmp_path, monkeypatch):
    # A spread's two Pages don't exist until approval -- so "defer this
    # half" (e.g. the right half is blank, the left is a cover doodle)
    # has to be expressed on the approve call itself, not as a separate
    # toggle beforehand.
    headers = auth_headers("root", "journal-admins")
    project_id = _make_project(client, headers, tmp_path, monkeypatch)
    notebook = Notebook(project_id=project_id, label="nb", sort_key="nb", layout="single")
    db_session.add(notebook)
    db_session.flush()

    img_path = tmp_path / "spread_defer.jpg"
    _spread_image(img_path)
    scan = Scan(notebook_id=notebook.id, filename="spread_defer.jpg", source_ref=str(img_path), file_hash="h3defer")
    db_session.add(scan)
    db_session.commit()
    score_pending_scans(db_session, notebook.id)

    resp = client.post(
        f"/projects/{project_id}/scans/{scan.id}/approve-split",
        json={"defer_left": True, "defer_right": False},
        headers=headers,
    )
    assert resp.status_code == 200
    pages = {p.side: p for p in db_session.query(Page).filter_by(scan_id=scan.id).all()}
    assert pages["L"].deferred is True
    assert pages["L"].include_image is True
    assert pages["R"].deferred is False
    assert pages["R"].include_image is False


def test_approving_scans_out_of_filename_order_still_yields_filename_order_seq(client, db_session, tmp_path, monkeypatch):
    # Confirmed live (2026-12-15): split review deliberately queues
    # worst-split-score-first, nothing to do with filename order -- a
    # human approving in queue order used to bake that order straight
    # into Page.seq via "next_notebook_seq" (always append). Here,
    # scan0003 is approved FIRST despite sorting last by filename, and
    # scan0001 LAST despite sorting first -- seq must still end up
    # matching filename order (0001 < 0002 < 0003) regardless.
    headers = auth_headers("root", "journal-admins")
    project_id = _make_project(client, headers, tmp_path, monkeypatch)
    notebook = Notebook(project_id=project_id, label="nb", sort_key="nb", layout="single")
    db_session.add(notebook)
    db_session.flush()

    scans = {}
    for name in ("sixth0001.jpg", "sixth0002.jpg", "sixth0003.jpg"):
        img_path = tmp_path / name
        _spread_image(img_path)
        scan = Scan(notebook_id=notebook.id, filename=name, source_ref=str(img_path), file_hash=f"h-{name}")
        db_session.add(scan)
        scans[name] = scan
    db_session.commit()
    score_pending_scans(db_session, notebook.id)

    # Approved out of filename order: 0003, then 0001, then 0002.
    for name in ("sixth0003.jpg", "sixth0001.jpg", "sixth0002.jpg"):
        resp = client.post(f"/projects/{project_id}/scans/{scans[name].id}/approve-split", headers=headers)
        assert resp.status_code == 200

    for name, expected_l_seq in (("sixth0001.jpg", 0), ("sixth0002.jpg", 2), ("sixth0003.jpg", 4)):
        pages = db_session.query(Page).filter_by(scan_id=scans[name].id).order_by(Page.side).all()
        assert [p.seq for p in pages] == [expected_l_seq, expected_l_seq + 1], name


def test_approve_split_rejects_a_scan_already_approved(client, db_session, tmp_path, monkeypatch):
    # Confirmed live (2026-12-15): a fast double-press of the review
    # screen's approve shortcut called this endpoint twice for the same
    # scan with no guard at all, silently creating a second, fully
    # independent pair of pages for the same photo. human_reviewed is
    # only ever set True by this endpoint (or approve-row), so it's a
    # reliable "already done" check.
    headers = auth_headers("root", "journal-admins")
    project_id = _make_project(client, headers, tmp_path, monkeypatch)
    notebook = Notebook(project_id=project_id, label="nb", sort_key="nb", layout="single")
    db_session.add(notebook)
    db_session.flush()

    img_path = tmp_path / "spread_dup.jpg"
    _spread_image(img_path)
    scan = Scan(notebook_id=notebook.id, filename="spread_dup.jpg", source_ref=str(img_path), file_hash="hdup")
    db_session.add(scan)
    db_session.commit()
    score_pending_scans(db_session, notebook.id)

    first = client.post(f"/projects/{project_id}/scans/{scan.id}/approve-split", headers=headers)
    assert first.status_code == 200

    second = client.post(f"/projects/{project_id}/scans/{scan.id}/approve-split", headers=headers)
    assert second.status_code == 409

    assert db_session.query(Page).filter_by(scan_id=scan.id).count() == 2


def test_approve_row_skips_a_scan_already_approved_instead_of_duplicating_it(client, db_session, tmp_path, monkeypatch):
    headers = auth_headers("root", "journal-admins")
    project_id = _make_project(client, headers, tmp_path, monkeypatch)
    notebook = Notebook(project_id=project_id, label="nb", sort_key="nb", layout="single")
    db_session.add(notebook)
    db_session.flush()

    img_path = tmp_path / "spread_row_dup.jpg"
    _spread_image(img_path)
    scan = Scan(notebook_id=notebook.id, filename="spread_row_dup.jpg", source_ref=str(img_path), file_hash="hrowdup")
    db_session.add(scan)
    db_session.commit()
    score_pending_scans(db_session, notebook.id)

    client.post(f"/projects/{project_id}/scans/{scan.id}/approve-split", headers=headers)
    resp = client.post(f"/projects/{project_id}/scans/approve-row", json=[scan.id], headers=headers)

    assert resp.status_code == 200
    assert resp.json()["approved"] == 0
    assert db_session.query(Page).filter_by(scan_id=scan.id).count() == 2


def test_split_queue_exposes_a_singles_page_id_and_deferring_leaves_the_queue(client, db_session, tmp_path, monkeypatch):
    headers = auth_headers("root", "journal-admins")
    project_id = _make_project(client, headers, tmp_path, monkeypatch)
    notebook = Notebook(project_id=project_id, label="nb", sort_key="nb", layout="single")
    db_session.add(notebook)
    db_session.flush()

    img_path = tmp_path / "single_for_defer.jpg"
    _single_page_image(img_path)
    scan = Scan(notebook_id=notebook.id, filename="single_for_defer.jpg", source_ref=str(img_path), file_hash="hsingledefer")
    db_session.add(scan)
    db_session.commit()
    score_pending_scans(db_session, notebook.id)

    page = db_session.query(Page).filter_by(scan_id=scan.id).one()

    resp = client.get(f"/projects/{project_id}/scans/split-queue", headers=headers)
    item = resp.json()[0]
    assert item["page_id"] == page.id
    assert item["deferred"] is False

    # Deferring is a real decision (skip this one, it's not journal
    # content) -- same as approving, it leaves split review rather than
    # sitting there cluttering the queue forever.
    client.post(f"/projects/{project_id}/pages/{page.id}/defer", json={"deferred": True}, headers=headers)
    resp = client.get(f"/projects/{project_id}/scans/split-queue", headers=headers)
    assert resp.json() == []
    db_session.refresh(scan)
    assert scan.human_reviewed is True


def test_approve_split_and_fix_split_bump_the_projects_split_activity_timestamp(client, db_session, tmp_path, monkeypatch):
    """Drives the Batch API's split-activity cooldown (see
    BATCH_AUTO_SUBMIT_SPLIT_ACTIVITY_COOLDOWN_SECONDS) -- the worker's
    automatic tick checks this to avoid slicing an active split-review
    session into several separately-submitted batches.
    """
    from app.models import Project

    headers = auth_headers("root", "journal-admins")
    project_id = _make_project(client, headers, tmp_path, monkeypatch)
    notebook = Notebook(project_id=project_id, label="nb", sort_key="nb", layout="single")
    db_session.add(notebook)
    db_session.flush()

    project = db_session.get(Project, project_id)
    assert project.last_split_activity_at is None

    img_path = tmp_path / "spread3.jpg"
    _spread_image(img_path)
    scan = Scan(notebook_id=notebook.id, filename="spread3.jpg", source_ref=str(img_path), file_hash="h4")
    db_session.add(scan)
    db_session.commit()
    score_pending_scans(db_session, notebook.id)

    client.post(
        f"/projects/{project_id}/scans/fix-split",
        json={"scan_id": scan.id, "split_x": scan.split_x + 5, "split_x_bottom": None},
        headers=headers,
    )
    db_session.refresh(project)
    after_fix = project.last_split_activity_at
    assert after_fix is not None

    client.post(f"/projects/{project_id}/scans/{scan.id}/approve-split", headers=headers)
    db_session.refresh(project)
    assert project.last_split_activity_at is not None
    assert project.last_split_activity_at >= after_fix


def test_fix_rotation_resets_an_already_reviewed_scan_back_to_pending(client, db_session, tmp_path, monkeypatch):
    """The old split coordinates are meaningless once the image is
    rotated -- even an already-approved scan has to go through review
    again, since the rotated frame is effectively a different image.
    """
    headers = auth_headers("root", "journal-admins")
    project_id = _make_project(client, headers, tmp_path, monkeypatch)
    notebook = Notebook(project_id=project_id, label="nb", sort_key="nb", layout="single")
    db_session.add(notebook)
    db_session.flush()

    img_path = tmp_path / "spread3.jpg"
    _spread_image(img_path, width=1200, height=800, spine_x=600)
    scan = Scan(notebook_id=notebook.id, filename="spread3.jpg", source_ref=str(img_path), file_hash="h4")
    db_session.add(scan)
    db_session.commit()
    score_pending_scans(db_session, notebook.id)
    client.post(f"/projects/{project_id}/scans/{scan.id}/approve-split", headers=headers)

    db_session.refresh(scan)
    assert scan.split_status == "reviewed"

    resp = client.post(
        f"/projects/{project_id}/scans/fix-rotation",
        json={"scan_id": scan.id, "rotation": 90},
        headers=headers,
    )
    assert resp.status_code == 200

    db_session.refresh(scan)
    assert scan.rotation == 90
    # Back in the queue. Turned a quarter, the landscape spread is portrait
    # now, so it's a single: the two halves cut the old way are replaced
    # by one page cut the new way.
    assert scan.human_reviewed is False
    assert scan.is_spread is False
    pages = db_session.query(Page).filter_by(scan_id=scan.id).all()
    assert [(p.side, p.seq, p.crop["rotation"]) for p in pages] == [("single", 0, 90)]
    queue = client.get(f"/projects/{project_id}/scans/split-queue", headers=headers).json()
    assert [item["scan_id"] for item in queue] == [scan.id]


def test_thumbnail_serves_rotated_image_on_the_fly(client, db_session, tmp_path, monkeypatch):
    headers = auth_headers("root", "journal-admins")
    project_id = _make_project(client, headers, tmp_path, monkeypatch)
    notebook = Notebook(project_id=project_id, label="nb", sort_key="nb", layout="single")
    db_session.add(notebook)
    db_session.flush()

    img_path = tmp_path / "rot.jpg"
    _single_page_image(img_path, width=700, height=1000)
    scan = Scan(notebook_id=notebook.id, filename="rot.jpg", source_ref=str(img_path), file_hash="h5", rotation=90)
    db_session.add(scan)
    db_session.commit()

    resp = client.get(f"/projects/{project_id}/scans/{scan.id}/thumbnail", headers=headers)
    assert resp.status_code == 200
    served = Image.open(__import__("io").BytesIO(resp.content))
    assert served.size == (1000, 700)  # width/height swapped by the 90-degree rotation


def test_thumbnail_downscales_when_max_height_is_given(client, db_session, tmp_path, monkeypatch):
    # The split-review grid shows this at 160px CSS height -- without
    # max_height, every tile downloaded the full camera-resolution
    # original regardless of how small it's actually displayed, which
    # was the real cost behind split review still feeling like it
    # "loads everything" even once the grid itself was virtualized.
    headers = auth_headers("root", "journal-admins")
    project_id = _make_project(client, headers, tmp_path, monkeypatch)
    notebook = Notebook(project_id=project_id, label="nb", sort_key="nb", layout="single")
    db_session.add(notebook)
    db_session.flush()

    img_path = tmp_path / "big.jpg"
    _single_page_image(img_path, width=1400, height=2000)
    scan = Scan(notebook_id=notebook.id, filename="big.jpg", source_ref=str(img_path), file_hash="hbig")
    db_session.add(scan)
    db_session.commit()

    resp = client.get(f"/projects/{project_id}/scans/{scan.id}/thumbnail?max_height=400", headers=headers)
    assert resp.status_code == 200
    served = Image.open(__import__("io").BytesIO(resp.content))
    assert served.size == (280, 400)  # aspect ratio preserved


def test_thumbnail_downscales_a_rotated_image_too(client, db_session, tmp_path, monkeypatch):
    headers = auth_headers("root", "journal-admins")
    project_id = _make_project(client, headers, tmp_path, monkeypatch)
    notebook = Notebook(project_id=project_id, label="nb", sort_key="nb", layout="single")
    db_session.add(notebook)
    db_session.flush()

    img_path = tmp_path / "big_rot.jpg"
    _single_page_image(img_path, width=700, height=1000)
    scan = Scan(notebook_id=notebook.id, filename="big_rot.jpg", source_ref=str(img_path), file_hash="hbigrot", rotation=90)
    db_session.add(scan)
    db_session.commit()

    resp = client.get(f"/projects/{project_id}/scans/{scan.id}/thumbnail?max_height=400", headers=headers)
    assert resp.status_code == 200
    served = Image.open(__import__("io").BytesIO(resp.content))
    # Rotated to (1000, 700) first, same as the unscaled rotation test,
    # then downscaled to max_height=400.
    assert served.height == 400
    assert served.width == 571  # round(1000 * 400/700)


def test_thumbnail_without_max_height_stays_full_resolution(client, db_session, tmp_path, monkeypatch):
    # The expanded/spine-editing view wants full resolution for precise
    # placement -- confirms the default (no max_height) is unchanged.
    headers = auth_headers("root", "journal-admins")
    project_id = _make_project(client, headers, tmp_path, monkeypatch)
    notebook = Notebook(project_id=project_id, label="nb", sort_key="nb", layout="single")
    db_session.add(notebook)
    db_session.flush()

    img_path = tmp_path / "big2.jpg"
    _single_page_image(img_path, width=1400, height=2000)
    scan = Scan(notebook_id=notebook.id, filename="big2.jpg", source_ref=str(img_path), file_hash="hbig2")
    db_session.add(scan)
    db_session.commit()

    resp = client.get(f"/projects/{project_id}/scans/{scan.id}/thumbnail", headers=headers)
    assert resp.status_code == 200
    served = Image.open(__import__("io").BytesIO(resp.content))
    assert served.size == (1400, 2000)


def _thumbnail_scan(client, db_session, tmp_path, monkeypatch, width=1400, height=2000, rotation=0):
    """A project with one scan whose original is a real JPEG with some
    colour and detail in it. Returns (thumbnail url, scan, headers)."""
    headers = auth_headers("root", "journal-admins")
    project_id = _make_project(client, headers, tmp_path, monkeypatch)
    notebook = Notebook(project_id=project_id, label="nb", sort_key="nb", layout="single")
    db_session.add(notebook)
    db_session.flush()
    ys, xs = np.mgrid[0:height, 0:width]
    arr = np.stack([xs * 255 // width, ys * 255 // height, np.full_like(xs, 200)], axis=-1).astype(np.uint8)
    for y in range(100, height, 160):  # dark "lines of writing"
        arr[y:y + 24, 80:width - 80] = (40, 30, 90)
    img_path = tmp_path / "scan.jpg"
    Image.fromarray(arr, mode="RGB").save(img_path, "JPEG", quality=95)
    scan = Scan(notebook_id=notebook.id, filename="scan.jpg", source_ref=str(img_path), file_hash="hthumb", rotation=rotation)
    db_session.add(scan)
    db_session.commit()
    return f"/projects/{project_id}/scans/{scan.id}/thumbnail", scan, headers


@pytest.mark.parametrize("rotation", [0, 90, 180, 270])
def test_a_thumbnail_is_decoded_small_but_never_smaller_than_asked(client, db_session, tmp_path, monkeypatch, rotation):
    url, scan, headers = _thumbnail_scan(client, db_session, tmp_path, monkeypatch, rotation=rotation)
    decoded = []
    turn = page_image.apply_rotation
    monkeypatch.setattr(page_image, "apply_rotation", lambda image, degrees: decoded.append(image.size) or turn(image, degrees))

    resp = client.get(f"{url}?max_height=400", headers=headers)

    assert resp.status_code == 200
    [(width, height)] = decoded
    sideways = rotation % 180 == 90
    upright_height, full_height = (width, 1400) if sideways else (height, 2000)
    assert 400 <= upright_height < full_height  # smaller than the original, still sharp at 400
    assert Image.open(io.BytesIO(resp.content)).height == 400


def test_a_thumbnail_decoded_small_looks_like_one_decoded_whole(client, db_session, tmp_path, monkeypatch):
    url, scan, headers = _thumbnail_scan(client, db_session, tmp_path, monkeypatch, rotation=90)

    served = Image.open(io.BytesIO(client.get(f"{url}?max_height=400", headers=headers).content)).convert("RGB")

    whole = Image.open(scan.source_ref).rotate(-90, expand=True).resize(served.size)
    difference = np.abs(np.asarray(served, dtype=int) - np.asarray(whole, dtype=int))
    assert difference.mean() < 3, difference.mean()


@pytest.mark.parametrize(
    "params, rotation",
    [("?max_height=400", 0), ("?max_height=400", 90), ("", 0), ("", 90)],  # "", 0: the original file itself
)
def test_a_browser_that_has_the_thumbnail_is_told_it_hasnt_changed(client, db_session, tmp_path, monkeypatch, params, rotation):
    url, scan, headers = _thumbnail_scan(client, db_session, tmp_path, monkeypatch, rotation=rotation)
    first = client.get(f"{url}{params}", headers=headers)
    assert first.status_code == 200 and first.headers["cache-control"] == "private, no-cache"
    etag = first.headers["etag"]

    def must_not_decode(path):
        raise AssertionError("decoded a picture the browser already has")

    monkeypatch.setattr(page_image, "open_original", must_not_decode)
    again = client.get(f"{url}{params}", headers={**headers, "If-None-Match": etag})

    assert again.status_code == 304 and again.content == b""
    assert again.headers["etag"] == etag


def test_the_thumbnail_etag_changes_whenever_the_picture_could(client, db_session, tmp_path, monkeypatch):
    url, scan, headers = _thumbnail_scan(client, db_session, tmp_path, monkeypatch)
    small = f"{url}?max_height=400"
    etag = client.get(small, headers=headers).headers["etag"]
    asking = {**headers, "If-None-Match": etag}

    assert client.get(f"{url}?max_height=200", headers=asking).status_code == 200  # another size
    assert client.get(url, headers=asking).status_code == 200  # full size

    scan.rotation = 90
    db_session.commit()
    turned = client.get(small, headers=asking)
    assert turned.status_code == 200 and turned.headers["etag"] != etag

    scan.rotation = 0
    db_session.commit()
    _single_page_image(scan.source_ref, width=1000, height=1400)  # the original replaced
    assert client.get(small, headers=asking).status_code == 200


def test_not_changed_still_needs_the_scan_to_be_in_the_project(client, db_session, tmp_path, monkeypatch):
    url, scan, headers = _thumbnail_scan(client, db_session, tmp_path, monkeypatch)
    etag = client.get(url, headers=headers).headers["etag"]
    other = Project(name="Other", source_type="local", source_path_or_folder_id=str(tmp_path))
    db_session.add(other)
    db_session.commit()

    resp = client.get(f"/projects/{other.id}/scans/{scan.id}/thumbnail", headers={**headers, "If-None-Match": etag})

    assert resp.status_code == 404


def test_not_changed_isnt_said_about_a_missing_original(client, db_session, tmp_path, monkeypatch):
    url, scan, headers = _thumbnail_scan(client, db_session, tmp_path, monkeypatch)
    etag = client.get(url, headers=headers).headers["etag"]
    Path(scan.source_ref).unlink()

    resp = client.get(url, headers={**headers, "If-None-Match": etag})

    assert resp.status_code == 404 and resp.headers["x-original-missing"] == "scan.jpg"


def test_multiple_non_spread_scans_in_one_notebook_get_distinct_seq_numbers(client, db_session, tmp_path, monkeypatch):
    """Regression: _next_seq's COUNT query doesn't see pages added
    earlier in the same uncommitted batch (autoflush is off, see
    app/db.py) unless each page-creating call flushes before the next
    one queries -- without that, every non-spread scan in a notebook
    got the same seq=0 and the second insert violated the
    (notebook_id, seq) unique constraint.
    """
    headers = auth_headers("root", "journal-admins")
    project_id = _make_project(client, headers, tmp_path, monkeypatch)
    notebook = Notebook(project_id=project_id, label="nb", sort_key="nb", layout="single")
    db_session.add(notebook)
    db_session.flush()

    for i in range(3):
        img_path = tmp_path / f"page{i}.jpg"
        _single_page_image(img_path)
        db_session.add(Scan(notebook_id=notebook.id, filename=f"page{i}.jpg", source_ref=str(img_path), file_hash=f"h{i}"))
    db_session.commit()

    score_pending_scans(db_session, notebook.id)  # must not raise IntegrityError

    pages = db_session.query(Page).filter_by(notebook_id=notebook.id).order_by(Page.seq).all()
    assert [p.seq for p in pages] == [0, 1, 2]


def test_fix_layout_single_to_spread_undoes_the_auto_page_and_enters_the_queue(client, db_session, tmp_path, monkeypatch):
    headers = auth_headers("root", "journal-admins")
    project_id = _make_project(client, headers, tmp_path, monkeypatch)
    notebook = Notebook(project_id=project_id, label="nb", sort_key="nb", layout="single")
    db_session.add(notebook)
    db_session.flush()

    img_path = tmp_path / "wrongly_single.jpg"
    _spread_image(img_path, width=1200, height=800, spine_x=600)  # genuinely a spread
    scan = Scan(notebook_id=notebook.id, filename="wrongly_single.jpg", source_ref=str(img_path), file_hash="h1", is_spread=False, split_status="auto")
    db_session.add(scan)
    db_session.flush()
    from app.routers.scans import _create_single_page

    _create_single_page(db_session, scan)
    db_session.commit()
    assert db_session.query(Page).filter_by(scan_id=scan.id).count() == 1

    resp = client.post(
        f"/projects/{project_id}/scans/fix-layout",
        json={"scan_id": scan.id, "is_spread": True},
        headers=headers,
    )
    assert resp.status_code == 200
    assert resp.json()["is_spread"] is True

    db_session.refresh(scan)
    assert scan.is_spread_override is True
    assert scan.split_status == "pending"
    assert scan.split_x is not None
    assert db_session.query(Page).filter_by(scan_id=scan.id).count() == 0  # auto page undone


def test_fix_layout_spread_to_single_creates_the_page_and_leaves_the_queue(client, db_session, tmp_path, monkeypatch):
    headers = auth_headers("root", "journal-admins")
    project_id = _make_project(client, headers, tmp_path, monkeypatch)
    notebook = Notebook(project_id=project_id, label="nb", sort_key="nb", layout="single")
    db_session.add(notebook)
    db_session.flush()

    img_path = tmp_path / "wrongly_spread.jpg"
    _spread_image(img_path, width=1200, height=800, spine_x=600)
    scan = Scan(notebook_id=notebook.id, filename="wrongly_spread.jpg", source_ref=str(img_path), file_hash="h2", is_spread=True, split_status="pending", split_x=600, split_score=0.5)
    db_session.add(scan)
    db_session.commit()

    resp = client.post(
        f"/projects/{project_id}/scans/fix-layout",
        json={"scan_id": scan.id, "is_spread": False},
        headers=headers,
    )
    assert resp.status_code == 200
    assert resp.json()["is_spread"] is False

    db_session.refresh(scan)
    assert scan.is_spread_override is False
    assert scan.split_status == "auto"
    pages = db_session.query(Page).filter_by(scan_id=scan.id).all()
    assert len(pages) == 1
    assert pages[0].side == "single"


def test_fix_layout_refuses_to_discard_a_transcribed_page(client, db_session, tmp_path, monkeypatch):
    from app.models import PageText, Run

    headers = auth_headers("root", "journal-admins")
    project_id = _make_project(client, headers, tmp_path, monkeypatch)
    notebook = Notebook(project_id=project_id, label="nb", sort_key="nb", layout="single")
    db_session.add(notebook)
    db_session.flush()

    img_path = tmp_path / "already_done.jpg"
    _single_page_image(img_path)
    scan = Scan(notebook_id=notebook.id, filename="already_done.jpg", source_ref=str(img_path), file_hash="h3", is_spread=False, split_status="auto")
    db_session.add(scan)
    db_session.flush()
    page = Page(scan_id=scan.id, notebook_id=notebook.id, seq=0, side="single", crop=TEST_CROP, status="transcribed")
    db_session.add(page)
    db_session.flush()
    run = Run(page_id=page.id, engine="batch", model="m")
    db_session.add(run)
    db_session.flush()
    db_session.add(PageText(page_id=page.id, run_id=run.id, text="hello"))
    db_session.commit()

    resp = client.post(
        f"/projects/{project_id}/scans/fix-layout",
        json={"scan_id": scan.id, "is_spread": True},
        headers=headers,
    )
    assert resp.status_code == 400
    assert "already has a page" in resp.json()["detail"]
    assert db_session.query(Page).filter_by(scan_id=scan.id).count() == 1  # untouched


def test_unapprove_split_puts_a_spread_scan_back_in_the_queue(client, db_session, tmp_path, monkeypatch):
    headers = auth_headers("root", "journal-admins")
    project_id = _make_project(client, headers, tmp_path, monkeypatch)
    notebook = Notebook(project_id=project_id, label="nb", sort_key="nb", layout="single")
    db_session.add(notebook)
    db_session.flush()

    img_path = tmp_path / "oops_spread.jpg"
    _spread_image(img_path)
    scan = Scan(notebook_id=notebook.id, filename="oops_spread.jpg", source_ref=str(img_path), file_hash="hundo1")
    db_session.add(scan)
    db_session.commit()
    score_pending_scans(db_session, notebook.id)

    client.post(f"/projects/{project_id}/scans/{scan.id}/approve-split", headers=headers)
    db_session.refresh(scan)
    assert scan.human_reviewed is True
    assert db_session.query(Page).filter_by(scan_id=scan.id).count() == 2

    resp = client.post(f"/projects/{project_id}/scans/{scan.id}/unapprove-split", headers=headers)
    assert resp.status_code == 200

    db_session.refresh(scan)
    assert scan.human_reviewed is False
    assert scan.split_status == "pending"
    assert db_session.query(Page).filter_by(scan_id=scan.id).count() == 0
    # Back in the queue, as if never approved.
    resp = client.get(f"/projects/{project_id}/scans/split-queue", headers=headers)
    assert [item["scan_id"] for item in resp.json()] == [scan.id]


def test_unapprove_split_on_a_single_page_scan_keeps_its_page(client, db_session, tmp_path, monkeypatch):
    """approve-single never creates a page (score_pending_scans already
    did, with zero human involvement) -- undoing it just flips
    human_reviewed back, it doesn't delete the page that was already
    there before review.
    """
    headers = auth_headers("root", "journal-admins")
    project_id = _make_project(client, headers, tmp_path, monkeypatch)
    notebook = Notebook(project_id=project_id, label="nb", sort_key="nb", layout="single")
    db_session.add(notebook)
    db_session.flush()

    img_path = tmp_path / "oops_single.jpg"
    _single_page_image(img_path)
    scan = Scan(notebook_id=notebook.id, filename="oops_single.jpg", source_ref=str(img_path), file_hash="hundo2")
    db_session.add(scan)
    db_session.commit()
    score_pending_scans(db_session, notebook.id)
    client.post(f"/projects/{project_id}/scans/{scan.id}/approve-single", headers=headers)

    resp = client.post(f"/projects/{project_id}/scans/{scan.id}/unapprove-split", headers=headers)
    assert resp.status_code == 200

    db_session.refresh(scan)
    assert scan.human_reviewed is False
    assert db_session.query(Page).filter_by(scan_id=scan.id).count() == 1
    resp = client.get(f"/projects/{project_id}/scans/split-queue", headers=headers)
    assert [item["scan_id"] for item in resp.json()] == [scan.id]


def test_unapprove_split_refuses_once_a_page_has_been_transcribed(client, db_session, tmp_path, monkeypatch):
    from app.models import PageText, Run

    headers = auth_headers("root", "journal-admins")
    project_id = _make_project(client, headers, tmp_path, monkeypatch)
    notebook = Notebook(project_id=project_id, label="nb", sort_key="nb", layout="single")
    db_session.add(notebook)
    db_session.flush()

    img_path = tmp_path / "already_transcribed.jpg"
    _spread_image(img_path)
    scan = Scan(notebook_id=notebook.id, filename="already_transcribed.jpg", source_ref=str(img_path), file_hash="hundo3")
    db_session.add(scan)
    db_session.commit()
    score_pending_scans(db_session, notebook.id)
    client.post(f"/projects/{project_id}/scans/{scan.id}/approve-split", headers=headers)

    page = db_session.query(Page).filter_by(scan_id=scan.id, side="L").one()
    page.status = "transcribed"
    run = Run(page_id=page.id, engine="batch", model="m")
    db_session.add(run)
    db_session.flush()
    db_session.add(PageText(page_id=page.id, run_id=run.id, text="hello"))
    db_session.commit()

    resp = client.post(f"/projects/{project_id}/scans/{scan.id}/unapprove-split", headers=headers)
    assert resp.status_code == 400
    assert "already has a page" in resp.json()["detail"]
    db_session.refresh(scan)
    assert scan.human_reviewed is True  # untouched
    assert db_session.query(Page).filter_by(scan_id=scan.id).count() == 2


def test_unapprove_split_refuses_a_scan_that_was_never_approved(client, db_session, tmp_path, monkeypatch):
    headers = auth_headers("root", "journal-admins")
    project_id = _make_project(client, headers, tmp_path, monkeypatch)
    notebook = Notebook(project_id=project_id, label="nb", sort_key="nb", layout="single")
    db_session.add(notebook)
    db_session.flush()

    img_path = tmp_path / "never_approved.jpg"
    _spread_image(img_path)
    scan = Scan(notebook_id=notebook.id, filename="never_approved.jpg", source_ref=str(img_path), file_hash="hundo4")
    db_session.add(scan)
    db_session.commit()
    score_pending_scans(db_session, notebook.id)

    resp = client.post(f"/projects/{project_id}/scans/{scan.id}/unapprove-split", headers=headers)
    assert resp.status_code == 400


def test_delete_pages_if_untouched_also_cleans_up_an_ocr_run(client, db_session, tmp_path, monkeypatch):
    """The actual bug this guards against: a page that had already gone
    through Vision OCR (a separate phase-2 pass that leaves status/text
    alone, so the untouched-ness check above doesn't flag it) used to
    hit an IntegrityError on delete (ocr_runs.page_id is NOT NULL,
    not cascaded) instead of actually undoing the approval.
    """
    from app.models import OcrRun

    headers = auth_headers("root", "journal-admins")
    project_id = _make_project(client, headers, tmp_path, monkeypatch)
    notebook = Notebook(project_id=project_id, label="nb", sort_key="nb", layout="single")
    db_session.add(notebook)
    db_session.flush()

    img_path = tmp_path / "ocrd_spread.jpg"
    _spread_image(img_path)
    scan = Scan(notebook_id=notebook.id, filename="ocrd_spread.jpg", source_ref=str(img_path), file_hash="hundo5")
    db_session.add(scan)
    db_session.commit()
    score_pending_scans(db_session, notebook.id)
    client.post(f"/projects/{project_id}/scans/{scan.id}/approve-split", headers=headers)

    page = db_session.query(Page).filter_by(scan_id=scan.id, side="L").one()
    db_session.add(OcrRun(page_id=page.id, engine="google_vision"))
    db_session.commit()

    resp = client.post(f"/projects/{project_id}/scans/{scan.id}/unapprove-split", headers=headers)
    assert resp.status_code == 200
    assert db_session.query(Page).filter_by(scan_id=scan.id).count() == 0
    assert db_session.query(OcrRun).filter_by(page_id=page.id).count() == 0


def test_score_pending_scans_rescues_stale_pending_scans_on_algorithm_change(client, db_session, tmp_path, monkeypatch):
    """The actual point: a later algorithm tweak (like the _smooth()
    edge-bias fix) should get picked up automatically next time
    scoring runs, without anyone having to remember a manual re-run --
    but only for scans still awaiting review.
    """
    headers = auth_headers("root", "journal-admins")
    project_id = _make_project(client, headers, tmp_path, monkeypatch)
    notebook = Notebook(project_id=project_id, label="nb", sort_key="nb", layout="single")
    db_session.add(notebook)
    db_session.flush()

    img_path = tmp_path / "stale.jpg"
    _spread_image(img_path, width=1200, height=800, spine_x=600)
    pending_scan = Scan(
        notebook_id=notebook.id, filename="stale.jpg", source_ref=str(img_path), file_hash="h4",
        is_spread=True, split_status="pending", split_x=1, split_score=0.1, split_algorithm_version="old-version",
    )
    reviewed_scan = Scan(
        notebook_id=notebook.id, filename="stale2.jpg", source_ref=str(img_path), file_hash="h5",
        is_spread=True, split_status="reviewed", split_x=1, split_score=0.1, split_algorithm_version="old-version",
    )
    db_session.add_all([pending_scan, reviewed_scan])
    db_session.commit()

    score_pending_scans(db_session, notebook.id)

    db_session.refresh(pending_scan)
    db_session.refresh(reviewed_scan)
    from app.services.split import SPLIT_ALGORITHM_VERSION

    assert pending_scan.split_algorithm_version == SPLIT_ALGORITHM_VERSION
    assert abs(pending_scan.split_x - 600) <= 10  # re-scored for real this time

    # A human already reviewed this one -- an algorithm change must not
    # silently revert their decision.
    assert reviewed_scan.split_algorithm_version == "old-version"
    assert reviewed_scan.split_x == 1


def test_approving_a_scan_that_sorts_before_approved_spreads_makes_room(client, db_session, tmp_path, monkeypatch):
    """Positions shift up to make room, and the database's one-page-per-seq
    rule must not trip halfway through the shift (it did: approving s0
    last, after s1..s3, failed with an IntegrityError)."""
    headers = auth_headers("root", "journal-admins")
    project_id = _make_project(client, headers, tmp_path, monkeypatch)
    notebook = Notebook(project_id=project_id, label="nb", sort_key="nb", layout="single")
    db_session.add(notebook)
    db_session.flush()
    scans = []
    for i in range(4):
        img_path = tmp_path / f"s{i}.jpg"
        _spread_image(img_path)
        scans.append(Scan(notebook_id=notebook.id, filename=f"s{i}.jpg", source_ref=str(img_path), file_hash=f"order{i}"))
    db_session.add_all(scans)
    db_session.commit()
    score_pending_scans(db_session, notebook.id)

    for scan in (scans[1], scans[2], scans[3], scans[0]):
        resp = client.post(f"/projects/{project_id}/scans/{scan.id}/approve-split", headers=headers)
        assert resp.status_code == 200, resp.text

    db_session.expire_all()
    order = [(p.scan_id, p.side) for p in db_session.query(Page).filter_by(notebook_id=notebook.id).order_by(Page.seq)]
    assert order == [(s.id, side) for s in scans for side in ("L", "R")]
    assert sorted(p.seq for p in db_session.query(Page).filter_by(notebook_id=notebook.id)) == list(range(8))


def test_undoing_a_middle_approval_closes_the_gap(client, db_session, tmp_path, monkeypatch):
    headers = auth_headers("root", "journal-admins")
    project_id = _make_project(client, headers, tmp_path, monkeypatch)
    notebook = Notebook(project_id=project_id, label="nb", sort_key="nb", layout="single")
    db_session.add(notebook)
    db_session.flush()
    scans = []
    for i in range(3):
        img_path = tmp_path / f"g{i}.jpg"
        _spread_image(img_path)
        scans.append(Scan(notebook_id=notebook.id, filename=f"g{i}.jpg", source_ref=str(img_path), file_hash=f"gap{i}"))
    db_session.add_all(scans)
    db_session.commit()
    score_pending_scans(db_session, notebook.id)
    for scan in scans:
        client.post(f"/projects/{project_id}/scans/{scan.id}/approve-split", headers=headers)

    resp = client.post(f"/projects/{project_id}/scans/{scans[1].id}/unapprove-split", headers=headers)
    assert resp.status_code == 200

    db_session.expire_all()
    order = [(p.scan_id, p.seq) for p in db_session.query(Page).filter_by(notebook_id=notebook.id).order_by(Page.seq)]
    assert order == [(scans[0].id, 0), (scans[0].id, 1), (scans[2].id, 2), (scans[2].id, 3)]


def test_a_scan_ingested_late_lands_between_its_neighbours(client, db_session, tmp_path, monkeypatch):
    """Images 1 and 3 ingested, 3 (a spread) approved, then image 2 arrives
    in a later ingest: its page goes between them by filename, and the
    pages after it move up one -- which used to fail outright (#25), on
    every worker tick, once two or more pages sat after it."""
    headers = auth_headers("root", "journal-admins")
    project_id = _make_project(client, headers, tmp_path, monkeypatch)
    notebook = Notebook(project_id=project_id, label="nb", sort_key="nb", layout="single")
    db_session.add(notebook)
    db_session.flush()
    _single_page_image(tmp_path / "img1.jpg")
    _spread_image(tmp_path / "img3.jpg")
    first = Scan(notebook_id=notebook.id, filename="img1.jpg", source_ref=str(tmp_path / "img1.jpg"), file_hash="late1")
    third = Scan(notebook_id=notebook.id, filename="img3.jpg", source_ref=str(tmp_path / "img3.jpg"), file_hash="late3")
    db_session.add_all([first, third])
    db_session.commit()
    score_pending_scans(db_session, notebook.id)
    client.post(f"/projects/{project_id}/scans/{third.id}/approve-split", headers=headers)

    _single_page_image(tmp_path / "img2.jpg")
    second = Scan(notebook_id=notebook.id, filename="img2.jpg", source_ref=str(tmp_path / "img2.jpg"), file_hash="late2")
    db_session.add(second)
    db_session.commit()
    score_pending_scans(db_session, notebook.id)

    db_session.expire_all()
    order = [(p.scan_id, p.side, p.seq) for p in db_session.query(Page).filter_by(notebook_id=notebook.id).order_by(Page.seq)]
    assert order == [(first.id, "single", 0), (second.id, "single", 1), (third.id, "L", 2), (third.id, "R", 3)]


def test_rotating_a_single_recuts_its_page_in_place_and_drops_its_ocr(client, db_session, tmp_path, monkeypatch):
    from app.models import OcrRun

    headers = auth_headers("root", "journal-admins")
    project_id = _make_project(client, headers, tmp_path, monkeypatch)
    notebook = Notebook(project_id=project_id, label="nb", sort_key="nb", layout="single")
    db_session.add(notebook)
    db_session.flush()
    _single_page_image(tmp_path / "a.jpg")
    _single_page_image(tmp_path / "b.jpg")
    scans = [Scan(notebook_id=notebook.id, filename=n, source_ref=str(tmp_path / n), file_hash=n) for n in ("a.jpg", "b.jpg")]
    db_session.add_all(scans)
    db_session.commit()
    score_pending_scans(db_session, notebook.id)
    page = db_session.query(Page).filter_by(scan_id=scans[0].id).one()
    page_id, seq = page.id, page.seq
    db_session.add(OcrRun(page_id=page.id, engine="vision", words=[]))
    db_session.commit()

    resp = client.post(f"/projects/{project_id}/scans/fix-rotation", json={"scan_id": scans[0].id, "rotation": 180}, headers=headers)
    assert resp.status_code == 200

    db_session.expire_all()
    page = db_session.query(Page).filter_by(scan_id=scans[0].id).one()
    assert (page.id, page.seq) == (page_id, seq)
    assert page.crop["rotation"] == 180
    assert db_session.query(OcrRun).filter_by(page_id=page.id).count() == 0
    assert sorted(p.seq for p in db_session.query(Page).filter_by(notebook_id=notebook.id)) == [0, 1]


def test_rotating_an_upside_down_spread_puts_its_halves_the_right_way_round(client, db_session, tmp_path, monkeypatch):
    """Photographed upside down, the real left page is on the photo's right.
    Cut in the turned frame, L is the real left page -- and comes first."""
    from app.services.page_image import page_picture

    headers = auth_headers("root", "journal-admins")
    project_id = _make_project(client, headers, tmp_path, monkeypatch)
    notebook = Notebook(project_id=project_id, label="nb", sort_key="nb", layout="single")
    db_session.add(notebook)
    db_session.flush()
    arr = np.full((800, 1200), 230, dtype=np.uint8)
    arr[100:300, 100:500] = 60  # a dark block on the real LEFT page only
    arr[:, 590:610] = 30
    Image.fromarray(arr, mode="L").rotate(180).convert("RGB").save(tmp_path / "upside.jpg", "JPEG")
    scan = Scan(notebook_id=notebook.id, filename="upside.jpg", source_ref=str(tmp_path / "upside.jpg"), file_hash="ud")
    db_session.add(scan)
    db_session.commit()
    score_pending_scans(db_session, notebook.id)

    # Approved the wrong way first, then noticed: rotating discards that cut.
    client.post(f"/projects/{project_id}/scans/{scan.id}/approve-split", headers=headers)
    resp = client.post(f"/projects/{project_id}/scans/fix-rotation", json={"scan_id": scan.id, "rotation": 180}, headers=headers)
    assert resp.status_code == 200
    db_session.expire_all()
    assert db_session.query(Page).filter_by(scan_id=scan.id).count() == 0
    assert [i["scan_id"] for i in client.get(f"/projects/{project_id}/scans/split-queue", headers=headers).json()] == [scan.id]

    client.post(f"/projects/{project_id}/scans/{scan.id}/approve-split", headers=headers)

    db_session.expire_all()
    left, right = db_session.query(Page).filter_by(scan_id=scan.id).order_by(Page.seq).all()
    assert (left.side, right.side) == ("L", "R")
    left_arr = np.asarray(page_picture(left).convert("L"))
    right_arr = np.asarray(page_picture(right).convert("L"))
    assert left_arr[100:300, 100:500].mean() < 100  # the block, upright, top-left of the left page
    assert right_arr.mean() > 200


def test_rotation_is_refused_once_a_page_has_transcription(client, db_session, tmp_path, monkeypatch):
    headers = auth_headers("root", "journal-admins")
    project_id = _make_project(client, headers, tmp_path, monkeypatch)
    notebook = Notebook(project_id=project_id, label="nb", sort_key="nb", layout="single")
    db_session.add(notebook)
    db_session.flush()
    _single_page_image(tmp_path / "done.jpg")
    scan = Scan(notebook_id=notebook.id, filename="done.jpg", source_ref=str(tmp_path / "done.jpg"), file_hash="done")
    db_session.add(scan)
    db_session.commit()
    score_pending_scans(db_session, notebook.id)
    page = db_session.query(Page).filter_by(scan_id=scan.id).one()
    page.status = "transcribed"
    crop_before = dict(page.crop)
    db_session.commit()

    resp = client.post(f"/projects/{project_id}/scans/fix-rotation", json={"scan_id": scan.id, "rotation": 90}, headers=headers)
    assert resp.status_code == 400
    assert "re-rotate" in resp.json()["detail"]

    db_session.expire_all()
    assert scan.rotation == 0
    assert db_session.query(Page).filter_by(scan_id=scan.id).one().crop == crop_before


def test_moving_the_split_line_of_an_already_approved_scan_is_refused(client, db_session, tmp_path, monkeypatch):
    """Audit #18: a nudge that lands after its scan's approval (requests go
    to different api workers) would change the line on a scan whose pages
    were already cut at the old one, with nothing to show it hadn't taken."""
    headers = auth_headers("root", "journal-admins")
    project_id = _make_project(client, headers, tmp_path, monkeypatch)
    notebook = Notebook(project_id=project_id, label="nb", sort_key="nb", layout="single")
    db_session.add(notebook)
    db_session.flush()
    img_path = tmp_path / "spread_late.jpg"
    _spread_image(img_path)
    scan = Scan(notebook_id=notebook.id, filename="spread_late.jpg", source_ref=str(img_path), file_hash="h-late")
    db_session.add(scan)
    db_session.commit()
    score_pending_scans(db_session, notebook.id)
    db_session.refresh(scan)
    approved_at = scan.split_x
    assert client.post(f"/projects/{project_id}/scans/{scan.id}/approve-split", headers=headers).status_code == 200

    resp = client.post(
        f"/projects/{project_id}/scans/fix-split",
        json={"scan_id": scan.id, "split_x": approved_at + 40, "split_x_bottom": None},
        headers=headers,
    )

    assert resp.status_code == 409
    db_session.refresh(scan)
    assert scan.split_x == approved_at
