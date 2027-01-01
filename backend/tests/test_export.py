import zipfile
from datetime import date

import pytest
from PIL import Image

from app.models import DateMarker, Notebook, Page, PageText, Project, Run, Scan
from app.services import export as export_service
from tests.conftest import TEST_CROP, local_scans_folder


def _write_test_image(path, color=(200, 150, 100)):
    Image.new("RGB", (40, 60), color).save(path, "JPEG")
    return str(path)


def _build_notebook_with_two_entries(db):
    project = Project(name="Mission", source_type="local", source_path_or_folder_id="/x")
    db.add(project)
    db.flush()
    notebook = Notebook(project_id=project.id, label="nb03", sort_key="nb03")
    db.add(notebook)
    db.flush()

    for seq, (iso, text) in enumerate([("2010-03-25", "First day of the week."), ("2010-03-26", "Second day.")]):
        scan = Scan(notebook_id=notebook.id, filename=f"s{seq}.jpg", source_ref=f"/x/s{seq}.jpg", file_hash=f"h{seq}")
        db.add(scan)
        db.flush()
        page = Page(scan_id=scan.id, notebook_id=notebook.id, seq=seq, crop=TEST_CROP, status="reviewed")
        db.add(page)
        db.flush()
        run = Run(page_id=page.id, engine="batch", model="test", raw_json={"lines": [{"n": 1, "text": text}]})
        db.add(run)
        db.flush()
        db.add(PageText(page_id=page.id, run_id=run.id, text=text))
        db.add(DateMarker(page_id=page.id, line_n=1, date=date.fromisoformat(iso)))
        db.flush()

    from app.services.stitch import stitch_notebook

    stitch_notebook(db, notebook)
    return notebook


def test_export_markdown_includes_each_entrys_date_and_text(db_session, tmp_path):
    notebook = _build_notebook_with_two_entries(db_session)
    out_path = export_service.export_markdown(db_session, notebook, tmp_path / "nb03.md")

    content = out_path.read_text()
    assert "2010-03-25" in content
    assert "First day of the week." in content
    assert "2010-03-26" in content
    assert "Second day." in content
    assert content.index("2010-03-25") < content.index("2010-03-26")


def test_export_epub_text_edition_produces_a_valid_zip_with_both_entries(db_session, tmp_path):
    notebook = _build_notebook_with_two_entries(db_session)
    out_path = export_service.export_epub(db_session, notebook, tmp_path / "nb03.epub", edition="text")

    assert out_path.exists()
    with zipfile.ZipFile(out_path) as z:
        names = z.namelist()
        assert any(n.endswith(".xhtml") for n in names)
        combined = "".join(z.read(n).decode("utf-8") for n in names if n.endswith(".xhtml"))
        assert "First day of the week." in combined
        assert "Second day." in combined


def test_export_epub_full_edition_includes_page_markers(db_session, tmp_path):
    notebook = _build_notebook_with_two_entries(db_session)
    out_path = export_service.export_epub(db_session, notebook, tmp_path / "nb03_full.epub", edition="full")

    with zipfile.ZipFile(out_path) as z:
        combined = "".join(
            z.read(n).decode("utf-8") for n in z.namelist() if n.endswith(".xhtml")
        )
        assert "[page" in combined


def test_exports_number_pages_from_1_as_the_screens_do(db_session, tmp_path):
    """A page's seq counts from 0; a reader sees the first page as page 1:
    the full edition's page markers, a page's own picture inset, and a
    deferred page's chapter."""
    notebook = _build_notebook_with_two_entries(db_session)  # its pages are seq 0 and 1
    first = db_session.query(Page).filter_by(notebook_id=notebook.id, seq=0).one()
    first.scan.source_ref = _write_test_image(tmp_path / "inset.jpg")
    first.include_image = True
    back_scan = Scan(notebook_id=notebook.id, filename="back.jpg", source_ref=_write_test_image(tmp_path / "back.jpg"), file_hash="hback")
    db_session.add(back_scan)
    db_session.flush()
    db_session.add(Page(scan_id=back_scan.id, notebook_id=notebook.id, seq=2, crop=TEST_CROP, status="ready", deferred=True, include_image=True))
    db_session.commit()

    out_path = export_service.export_epub(db_session, notebook, tmp_path / "numbers.epub", edition="full")

    with zipfile.ZipFile(out_path) as z:
        chapters = {n: z.read(n).decode("utf-8") for n in z.namelist() if n.endswith(".xhtml")}
    combined = "".join(chapters.values())
    assert "[page 1]" in combined and "[page 2]" in combined and "[page 0]" not in combined
    assert 'alt="page 1"' in combined  # the first page's picture, inset
    assert "<h1>Page 3</h1>" in combined and 'alt="page 3"' in combined  # the back cover's own chapter
    assert ">Page 3<" in next(text for name, text in chapters.items() if "nav" in name)  # ...and its name in the contents


def test_export_epub_full_edition_gives_a_deferred_page_its_own_chapter(db_session, tmp_path):
    """A deferred page (a cover, a doodle -- see Page.deferred) is never
    transcribed, so it never joins any Entry -- export has to walk pages
    directly to find it. Placed at seq 0, before either dated entry's
    lowest-seq page (seq 1), it should become the very first chapter --
    this is the "notebook cover" case: no date of its own, so date-sorting
    alone could never place it correctly.
    """
    notebook = _build_notebook_with_two_entries(db_session)
    # _build_notebook_with_two_entries used seq 0/1 for its two pages --
    # a negative seq keeps the cover before both without having to
    # renumber (and collide with) the existing ones.
    cover_scan = Scan(notebook_id=notebook.id, filename="cover.jpg", source_ref=_write_test_image(tmp_path / "cover.jpg"), file_hash="hcover")
    db_session.add(cover_scan)
    db_session.flush()
    cover = Page(
        scan_id=cover_scan.id,
        notebook_id=notebook.id,
        seq=-1,
        crop=TEST_CROP,
        status="ready",
        deferred=True,
        include_image=True,
    )
    db_session.add(cover)
    db_session.commit()

    out_path = export_service.export_epub(db_session, notebook, tmp_path / "nb03_cover.epub", edition="full")

    with zipfile.ZipFile(out_path) as z:
        names = z.namelist()
        # Chapter files are written in spine order, not alphabetically --
        # the cover's own image-only chapter comes first (anchor seq 0),
        # before either dated entry (anchor seq >= 1).
        xhtml_names = [n for n in names if n.endswith(".xhtml") and "nav" not in n]
        assert any("image" in n for n in xhtml_names)
        first_chapter = xhtml_names[0]
        assert "image" in first_chapter
        assert any(n.endswith(".jpg") for n in names)


def test_export_epub_full_edition_insets_an_image_on_a_transcribed_page_that_opted_in(db_session, tmp_path):
    """Independent of `deferred`: a normally-transcribed page can still
    ask to have its own raw image shown too (Page.include_image), e.g. a
    page that's mostly text but has a sketch worth keeping -- it stays
    part of its entry's chapter (inset), not split into its own chapter.
    """
    notebook = _build_notebook_with_two_entries(db_session)
    page = db_session.query(Page).filter_by(notebook_id=notebook.id, seq=0).one()
    page.scan.source_ref = _write_test_image(tmp_path / "inset.jpg")
    page.include_image = True
    db_session.commit()

    out_path = export_service.export_epub(db_session, notebook, tmp_path / "nb03_inset.epub", edition="full")

    with zipfile.ZipFile(out_path) as z:
        names = z.namelist()
        assert any(n.endswith(".jpg") for n in names)
        combined = "".join(z.read(n).decode("utf-8") for n in names if n.endswith(".xhtml"))
        assert "<img" in combined
        assert "First day of the week." in combined  # still transcribed normally


def test_export_epub_text_edition_never_embeds_images(db_session, tmp_path):
    """"text" edition stays "small, shareable" -- no scans at all, even
    for a deferred/include_image page.
    """
    notebook = _build_notebook_with_two_entries(db_session)
    page = db_session.query(Page).filter_by(notebook_id=notebook.id, seq=0).one()
    page.scan.source_ref = _write_test_image(tmp_path / "inset.jpg")
    page.include_image = True
    db_session.commit()

    out_path = export_service.export_epub(db_session, notebook, tmp_path / "nb03_text.epub", edition="text")

    with zipfile.ZipFile(out_path) as z:
        assert not any(n.endswith(".jpg") for n in z.namelist())


def test_export_html_and_pdf_are_explicit_placeholders(db_session, tmp_path):
    notebook = _build_notebook_with_two_entries(db_session)
    with pytest.raises(NotImplementedError):
        export_service.export_html(db_session, notebook, tmp_path / "nb03.html")
    with pytest.raises(NotImplementedError):
        export_service.export_pdf(db_session, notebook, tmp_path / "nb03.pdf")


@pytest.mark.parametrize("fmt", ["html", "pdf"])
def test_asking_for_html_or_pdf_says_not_built_yet_instead_of_crashing(client, db_session, monkeypatch, tmp_path, fmt):
    from app.config import Settings
    from tests.conftest import auth_headers

    monkeypatch.setattr("app.config._base_settings", lambda: Settings(journal_data_dir=str(tmp_path)))
    headers = auth_headers("root", "journal-admins")
    project_id = client.post(
        "/projects",
        json={"name": "M", "source_type": "local", "source_path_or_folder_id": str(local_scans_folder(tmp_path)), "languages": ["en"]},
        headers=headers,
    ).json()["id"]
    notebook = Notebook(project_id=project_id, label="nb", sort_key="nb")
    db_session.add(notebook)
    db_session.commit()

    resp = client.post(f"/projects/{project_id}/notebooks/{notebook.id}/export?format={fmt}", headers=headers)

    assert resp.status_code == 501
    assert "isn't built yet" in resp.json()["detail"]
