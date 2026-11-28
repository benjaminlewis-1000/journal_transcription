import zipfile
from datetime import date

import pytest

from app.models import DateMarker, Notebook, Page, PageText, Project, Run, Scan
from app.services import export as export_service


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
        page = Page(scan_id=scan.id, notebook_id=notebook.id, seq=seq, image_path=f"/x/p{seq}.jpg", status="transcribed")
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


def test_export_html_and_pdf_are_explicit_phase2_stubs(db_session, tmp_path):
    notebook = _build_notebook_with_two_entries(db_session)
    with pytest.raises(NotImplementedError):
        export_service.export_html(db_session, notebook, tmp_path / "nb03.html")
    with pytest.raises(NotImplementedError):
        export_service.export_pdf(db_session, notebook, tmp_path / "nb03.pdf")
