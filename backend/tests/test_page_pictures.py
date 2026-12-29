"""Boxes drawn on a page's picture (models.PagePicture) and their routes."""
import io
from datetime import datetime

from PIL import Image

from app.timeutil import utcnow
from app.config import Settings
from app.models import Notebook, Page, PagePicture, PageText, Run, Scan, User
from tests.conftest import TEST_CROP, auth_headers, local_scans_folder

HEADERS = auth_headers("root", "journal-admins")


def _project_with_page(client, db, tmp_path, monkeypatch, name="Mission", status="reviewed"):
    monkeypatch.setattr("app.config._base_settings", lambda: Settings(journal_data_dir=str(tmp_path)))
    project_id = client.post(
        "/projects",
        json={"name": name, "source_type": "local", "source_path_or_folder_id": str(local_scans_folder(tmp_path)), "languages": ["en"]},
        headers=HEADERS,
    ).json()["id"]
    original = tmp_path / f"{name}.jpg"
    Image.new("RGB", (400, 600), "white").save(original, "JPEG")
    nb = Notebook(project_id=project_id, label="nb", sort_key="nb")
    db.add(nb)
    db.flush()
    scan = Scan(notebook_id=nb.id, filename=f"{name}.jpg", source_ref=str(original), file_hash=f"h-{name}")
    db.add(scan)
    db.flush()
    page = Page(scan_id=scan.id, notebook_id=nb.id, seq=0, crop=TEST_CROP, status=status)
    db.add(page)
    db.flush()
    run = Run(page_id=page.id, engine="cli", model="m", raw_json={"lines": [{"n": 1, "text": "A line."}]})
    db.add(run)
    db.flush()
    db.add(PageText(page_id=page.id, run_id=run.id, text="A line."))
    db.commit()
    return project_id, page


def _url(project_id, page, rest=""):
    return f"/projects/{project_id}/pages/{page.id}/pictures{rest}"


def test_draw_move_and_delete_a_box(client, db_session, tmp_path, monkeypatch):
    project_id, page = _project_with_page(client, db_session, tmp_path, monkeypatch)

    made = client.post(_url(project_id, page), json={"x0": 50, "y0": 100, "x1": 250, "y1": 160}, headers=HEADERS)
    assert made.status_code == 200
    box = made.json()
    assert (box["x0"], box["y0"], box["x1"], box["y1"]) == (50, 100, 250, 160)
    assert client.get(_url(project_id, page), headers=HEADERS).json() == [box]

    moved = client.put(_url(project_id, page, f"/{box['id']}"), json={"x0": 60, "y0": 110, "x1": 260, "y1": 200}, headers=HEADERS)
    assert moved.json() == {**box, "x0": 60, "y0": 110, "x1": 260, "y1": 200}

    assert client.delete(_url(project_id, page, f"/{box['id']}"), headers=HEADERS).status_code == 200
    assert client.get(_url(project_id, page), headers=HEADERS).json() == []


def test_a_box_dragged_backwards_or_off_the_edge_is_tidied_and_a_tiny_one_refused(client, db_session, tmp_path, monkeypatch):
    project_id, page = _project_with_page(client, db_session, tmp_path, monkeypatch)

    tidied = client.post(_url(project_id, page), json={"x0": 300, "y0": 700, "x1": 350, "y1": 500}, headers=HEADERS).json()
    assert (tidied["x0"], tidied["y0"], tidied["x1"], tidied["y1"]) == (300, 500, 350, 600)  # stops at the 600 px bottom edge

    tiny = client.post(_url(project_id, page), json={"x0": 10, "y0": 10, "x1": 13, "y1": 90}, headers=HEADERS)
    assert tiny.status_code == 400


def test_the_same_create_sent_twice_makes_one_box(client, db_session, tmp_path, monkeypatch):
    project_id, page = _project_with_page(client, db_session, tmp_path, monkeypatch)
    body = {"id": "box-from-the-browser", "x0": 10, "y0": 10, "x1": 100, "y1": 100}

    first = client.post(_url(project_id, page), json=body, headers=HEADERS).json()
    second = client.post(_url(project_id, page), json=body, headers=HEADERS).json()

    assert first == second and first["id"] == "box-from-the-browser"
    assert db_session.query(PagePicture).count() == 1


def test_the_cut_out_is_that_part_of_the_page_and_cached_like_the_page(client, db_session, tmp_path, monkeypatch):
    project_id, page = _project_with_page(client, db_session, tmp_path, monkeypatch)
    box = client.post(_url(project_id, page), json={"x0": 50, "y0": 100, "x1": 250, "y1": 160}, headers=HEADERS).json()

    resp = client.get(_url(project_id, page, f"/{box['id']}/image"), headers=HEADERS)

    assert resp.headers["content-type"] == "image/jpeg"
    assert Image.open(io.BytesIO(resp.content)).size == (200, 60)
    again = client.get(_url(project_id, page, f"/{box['id']}/image"), headers={**HEADERS, "If-None-Match": resp.headers["etag"]})
    assert again.status_code == 304


def test_boxes_are_only_reachable_through_their_own_project(client, db_session, tmp_path, monkeypatch):
    project_id, page = _project_with_page(client, db_session, tmp_path, monkeypatch)
    other_id, other_page = _project_with_page(client, db_session, tmp_path, monkeypatch, name="Other")
    box = client.post(_url(project_id, page), json={"x0": 50, "y0": 100, "x1": 250, "y1": 160}, headers=HEADERS).json()

    assert client.get(_url(other_id, page), headers=HEADERS).status_code == 404
    assert client.get(f"/projects/{project_id}/pages/{other_page.id}/pictures/{box['id']}/image", headers=HEADERS).status_code == 404
    assert client.delete(f"/projects/{other_id}/pages/{other_page.id}/pictures/{box['id']}", headers=HEADERS).status_code == 404


def test_a_page_open_on_someone_elses_review_screen_cant_get_a_box(client, db_session, tmp_path, monkeypatch):
    project_id, page = _project_with_page(client, db_session, tmp_path, monkeypatch, status="transcribed")
    someone = User(auth_subject="someone", display_name="Someone")
    db_session.add(someone)
    db_session.flush()
    page.leased_by, page.leased_at, page.lease_window = someone.id, utcnow(), "their-window"
    db_session.commit()

    resp = client.post(_url(project_id, page), json={"x0": 50, "y0": 100, "x1": 250, "y1": 160}, headers=HEADERS)

    assert resp.status_code == 409
    assert db_session.query(PagePicture).count() == 0


def test_deleting_the_project_takes_its_boxes_with_it(client, db_session, tmp_path, monkeypatch):
    project_id, page = _project_with_page(client, db_session, tmp_path, monkeypatch)
    client.post(_url(project_id, page), json={"x0": 50, "y0": 100, "x1": 250, "y1": 160}, headers=HEADERS)

    resp = client.delete(f"/projects/{project_id}?confirm_name=Mission", headers=HEADERS)

    assert resp.status_code in (200, 204), resp.text
    assert db_session.query(PagePicture).count() == 0


def test_a_box_on_a_reviewed_page_shows_up_in_its_entry_straight_away(client, db_session, tmp_path, monkeypatch):
    project_id, page = _project_with_page(client, db_session, tmp_path, monkeypatch)

    box = client.post(_url(project_id, page), json={"x0": 50, "y0": 100, "x1": 250, "y1": 160}, headers=HEADERS).json()
    entries = client.get(f"/projects/{project_id}/notebooks/{page.notebook_id}/entries", headers=HEADERS).json()

    assert [p["picture_id"] for p in entries[0]["pictures"]] == [box["id"]]
    assert entries[0]["text"] == "A line."  # the text is all still there

    client.delete(_url(project_id, page, f"/{box['id']}"), headers=HEADERS)
    entries = client.get(f"/projects/{project_id}/notebooks/{page.notebook_id}/entries", headers=HEADERS).json()
    assert entries[0]["pictures"] == []
