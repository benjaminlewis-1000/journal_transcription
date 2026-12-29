"""Page pictures are cut from the scan's original on request, from the area
saved on the page (Page.crop) -- see app/services/page_image.py."""
import io
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from app.config import Settings
from app.models import Notebook, Page, Scan
from app.routers.scans import score_pending_scans
from app.services import page_image
from app.services.page_image import SPINE_FILL_COLOR, PageCrop, page_jpeg, render, single_page_crop, spread_page_crops
from tests.conftest import auth_headers, local_scans_folder


def _spread(width=1000, height=700, spine_x=500, spine_width=20) -> Image.Image:
    arr = np.full((height, width), 230, dtype=np.uint8)
    arr[:, spine_x - spine_width // 2:spine_x + spine_width // 2] = 30
    return Image.fromarray(arr, mode="L").convert("RGB")


def _cut(tmp_path, image, split_x, split_x_bottom=None, rotation=0, trim=None):
    path = tmp_path / "original.png"  # lossless, so pixels compare exactly
    image.save(path)
    left, right = spread_page_crops(image.size, rotation, split_x, split_x_bottom, trim=trim)
    return render(str(path), left), render(str(path), right)


def test_cut_areas_are_plain_numbers():
    left, right = spread_page_crops((1000, 700), 0, 500, trim=20)
    assert left == PageCrop(rotation=0, left=(0, 0), right=(480, 480))
    assert right == PageCrop(rotation=0, left=(520, 520), right=(1000, 1000))
    # A quarter turn swaps width and height: the turned picture is 700 wide.
    assert single_page_crop((1000, 700), 90) == PageCrop(rotation=90, left=(0, 0), right=(700, 700))
    assert PageCrop.from_json(left.to_json()) == left


def test_a_spread_loses_the_binding_off_each_half(tmp_path):
    left, right = _cut(tmp_path, _spread(), split_x=500, trim=20)
    assert left.size == (480, 700)  # 500 - 20
    assert right.size == (480, 700)  # 1000 - (500 + 20)


def test_a_straight_bottom_x_cuts_the_same_as_none(tmp_path):
    left_a, right_a = _cut(tmp_path, _spread(), split_x=500, trim=20)
    left_b, right_b = _cut(tmp_path, _spread(), split_x=500, split_x_bottom=500, trim=20)
    assert np.array_equal(np.asarray(left_a), np.asarray(left_b))
    assert np.array_equal(np.asarray(right_a), np.asarray(right_b))


def test_a_slanted_cut_keeps_outer_edges_and_fills_across_the_slant(tmp_path):
    left, right = _cut(tmp_path, _spread(), split_x=400, split_x_bottom=600, trim=20)

    # Each half is as wide as the spine's furthest position allows.
    assert left.size == (580, 700)  # max(400, 600) - 20
    assert right.size == (580, 700)  # 1000 - (min(400, 600) + 20)

    left_arr, right_arr = np.asarray(left), np.asarray(right)
    # Left half, top row: the cut is at 380, so x=579 lies across it.
    assert tuple(left_arr[0, 579]) == SPINE_FILL_COLOR
    # Bottom row: the cut is at 580 -- x=579 is still page.
    assert tuple(left_arr[699, 579]) != SPINE_FILL_COLOR
    # Right half starts at x=420. Top row: page from there on. Bottom row:
    # the cut is at 620, so local x=0 lies across it.
    assert tuple(right_arr[0, 0]) != SPINE_FILL_COLOR
    assert tuple(right_arr[699, 0]) == SPINE_FILL_COLOR


def test_the_cut_is_made_in_the_turned_picture(tmp_path):
    photo = _spread().rotate(90, expand=True)  # a spread photographed sideways: 700 x 1000
    left, right = _cut(tmp_path, photo, split_x=500, rotation=270, trim=20)
    assert left.size == right.size == (480, 700)  # turned back to 1000 x 700, then cut


def test_rendering_reads_only_the_saved_numbers(tmp_path):
    """Two pages with the same saved area get the same picture whatever the
    split code would say now -- nothing but the original and the numbers."""
    path = tmp_path / "original.png"
    _spread().save(path)
    crop = PageCrop(rotation=0, left=(0, 0), right=(321, 321))
    assert render(str(path), crop).size == (321, 700)


def test_changing_the_split_code_does_not_move_an_existing_page(client, db_session, tmp_path, monkeypatch):
    """The point of saving the area: recalibrating the binding trim (or any
    other split rule) must leave approved pages' pictures exactly as they
    were, or their OCR boxes and line positions would point at the wrong
    spots. Only pages cut afterwards follow the new rule."""
    headers = auth_headers("root", "journal-admins")
    monkeypatch.setattr("app.config._base_settings", lambda: Settings(journal_data_dir=str(tmp_path)))
    project_id = client.post(
        "/projects",
        json={"name": "Mission", "source_type": "local", "source_path_or_folder_id": str(local_scans_folder(tmp_path)), "languages": ["en"]},
        headers=headers,
    ).json()["id"]
    notebook = Notebook(project_id=project_id, label="nb", sort_key="nb")
    db_session.add(notebook)
    db_session.flush()
    scans = []
    for i in range(2):
        path = tmp_path / f"s{i}.jpg"
        _spread(1200, 800, 600).save(path, "JPEG")
        scans.append(Scan(notebook_id=notebook.id, filename=path.name, source_ref=str(path), file_hash=f"pi{i}"))
    db_session.add_all(scans)
    db_session.commit()
    score_pending_scans(db_session, notebook.id)

    client.post(f"/projects/{project_id}/scans/{scans[0].id}/approve-split", headers=headers)
    first = db_session.query(Page).filter_by(scan_id=scans[0].id, side="L").one()
    before = page_jpeg(first)

    monkeypatch.setattr(page_image, "GUTTER_STRIP_WIDTH", 200)
    client.post(f"/projects/{project_id}/scans/{scans[1].id}/approve-split", headers=headers)

    db_session.expire_all()
    assert page_jpeg(first) == before
    later = db_session.query(Page).filter_by(scan_id=scans[1].id, side="L").one()
    assert Image.open(io.BytesIO(page_jpeg(later))).width == Image.open(io.BytesIO(before)).width - 80


@pytest.fixture
def served_page(client, db_session, tmp_path, monkeypatch):
    headers = auth_headers("root", "journal-admins")
    monkeypatch.setattr("app.config._base_settings", lambda: Settings(journal_data_dir=str(tmp_path)))
    project_id = client.post(
        "/projects",
        json={"name": "Mission", "source_type": "local", "source_path_or_folder_id": str(local_scans_folder(tmp_path)), "languages": ["en"]},
        headers=headers,
    ).json()["id"]
    notebook = Notebook(project_id=project_id, label="nb", sort_key="nb")
    db_session.add(notebook)
    db_session.flush()
    path = tmp_path / "single.jpg"
    Image.new("RGB", (70, 100), "white").save(path, "JPEG")
    scan = Scan(notebook_id=notebook.id, filename=path.name, source_ref=str(path), file_hash="served")
    db_session.add(scan)
    db_session.commit()
    score_pending_scans(db_session, notebook.id)
    page = db_session.query(Page).filter_by(scan_id=scan.id).one()
    return f"/projects/{project_id}/pages/{page.id}/image", headers, page


def test_the_image_endpoint_serves_the_cut_picture(client, served_page):
    url, headers, page = served_page
    resp = client.get(url, headers=headers)
    assert resp.status_code == 200
    assert resp.headers["content-type"] == "image/jpeg"
    assert resp.headers["cache-control"] == "private, no-cache"
    assert resp.content == page_jpeg(page)


def test_an_unchanged_picture_is_answered_with_a_304(client, served_page):
    url, headers, _ = served_page
    etag = client.get(url, headers=headers).headers["etag"]
    again = client.get(url, headers={**headers, "If-None-Match": etag})
    assert again.status_code == 304
    assert again.content == b""


def test_a_missing_original_is_answered_plainly_not_with_a_500(client, served_page):
    url, headers, page = served_page
    Path(page.scan.source_ref).unlink()

    resp = client.get(url, headers=headers)

    assert resp.status_code == 404
    assert resp.headers["x-original-missing"] == "single.jpg"
    assert "single.jpg is missing" in resp.json()["detail"]


def test_a_missing_original_is_answered_plainly_on_the_scan_thumbnail_too(client, served_page):
    url, headers, page = served_page
    Path(page.scan.source_ref).unlink()
    project_url = url.split("/pages/")[0]

    for params in ("", "?max_height=50"):
        resp = client.get(f"{project_url}/scans/{page.scan_id}/thumbnail{params}", headers=headers)
        assert resp.status_code == 404
        assert resp.headers["x-original-missing"] == "single.jpg"


def test_a_new_cut_gets_a_new_etag(client, db_session, served_page):
    url, headers, page = served_page
    etag = client.get(url, headers=headers).headers["etag"]
    page.crop = single_page_crop((70, 100), 90).to_json()
    db_session.commit()
    resp = client.get(url, headers={**headers, "If-None-Match": etag})
    assert resp.status_code == 200
    assert resp.headers["etag"] != etag
    assert Image.open(io.BytesIO(resp.content)).size == (100, 70)


class _FakePage:
    """Just what page_image reads: the scan's original and the saved area."""

    def __init__(self, source, crop, page_id="p1"):
        self.id = page_id
        self.scan = type("FakeScan", (), {"source_ref": str(source)})()
        self.crop = crop.to_json()


def _jpeg(path, size=(70, 100), mode="L", **save_args):
    Image.new(mode, size, 200).save(path, "JPEG", **save_args)
    return path


def test_an_unrotated_single_is_sent_as_the_original_file(tmp_path):
    original = _jpeg(tmp_path / "plain.jpg")
    page = _FakePage(original, single_page_crop((70, 100), 0))
    assert page_image.unchanged_original(page) == str(original)
    assert page_jpeg(page) == original.read_bytes()


@pytest.mark.parametrize("case", ["rotated", "spread half", "exif tag", "png", "cmyk"])
def test_anything_else_is_cut_and_compressed_afresh(tmp_path, case):
    path = tmp_path / ("orig.png" if case == "png" else "orig.jpg")
    crop = single_page_crop((70, 100), 0)
    if case == "rotated":
        _jpeg(path)
        crop = single_page_crop((70, 100), 180)
    elif case == "spread half":
        _jpeg(path, size=(200, 100))
        crop = spread_page_crops((200, 100), 0, 100, trim=10)[0]
    elif case == "exif tag":
        exif = Image.Exif()
        exif[0x0112] = 6  # "turn me 90 degrees when displaying" -- browsers obey, saved positions don't
        _jpeg(path, exif=exif.tobytes())
    elif case == "png":
        Image.new("L", (70, 100), 200).save(path, "PNG")
    elif case == "cmyk":
        _jpeg(path, mode="CMYK")
    page = _FakePage(path, crop)

    assert page_image.unchanged_original(page) is None
    data = page_jpeg(page)
    assert data != path.read_bytes()
    cut = Image.open(io.BytesIO(data))
    assert cut.format == "JPEG" and "exif" not in cut.info


def test_claude_p_reads_an_unchanged_original_where_it_is_and_never_deletes_it(tmp_path, monkeypatch):
    from app.services import transcribe

    monkeypatch.setattr(transcribe, "get_settings", lambda user_id=None: Settings(journal_data_dir=str(tmp_path)))
    (tmp_path / "originals" / "p").mkdir(parents=True)
    original = _jpeg(tmp_path / "originals" / "p" / "a.jpg")
    page_input = transcribe.PageInput.for_page(_FakePage(original, single_page_crop((70, 100), 0)), [])
    assert page_input.file_path == str(original)

    with transcribe._shared_picture_file(page_input) as path:
        assert path == str(original)
    assert original.exists()
    assert not (tmp_path / "tmp").exists()  # no temporary copy was made


def test_an_original_outside_the_data_volume_still_goes_through_a_temporary_file(tmp_path, monkeypatch):
    """A local-folder project's originals are read in place, outside the
    data volume -- the claude_cli container can't see them."""
    from app.services import transcribe

    data_dir = tmp_path / "data"
    data_dir.mkdir()
    monkeypatch.setattr(transcribe, "get_settings", lambda user_id=None: Settings(journal_data_dir=str(data_dir)))
    original = _jpeg(tmp_path / "elsewhere.jpg")
    page_input = transcribe.PageInput.for_page(_FakePage(original, single_page_crop((70, 100), 0)), [])
    assert page_input.file_path is None

    with transcribe._shared_picture_file(page_input) as path:
        assert path.startswith(str(data_dir / "tmp"))
        assert open(path, "rb").read() == original.read_bytes()
    assert original.exists() and list((data_dir / "tmp").iterdir()) == []
