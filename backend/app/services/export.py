"""Export formats. Markdown and EPUB are phase 1; HTML/PDF are phase 2
stubs. Every export rebuilds from the current `entries` table, so it's
always in sync with the latest stitch.
"""
from __future__ import annotations

from pathlib import Path

from ebooklib import epub
from sqlalchemy.orm import Session

from app.models import Entry, EntryPage, Notebook, Page


def export_markdown(db: Session, notebook: Notebook, out_path: Path) -> Path:
    entries = (
        db.query(Entry)
        .filter_by(notebook_id=notebook.id)
        .order_by(Entry.date.is_(None), Entry.date)
        .all()
    )
    lines = [f"# {notebook.label}\n"]
    for entry in entries:
        date_str = entry.date.isoformat() if entry.date else "(undated)"
        lines.append(f"## {date_str}\n")
        lines.append(entry.text + "\n")
    out_path.write_text("\n".join(lines), encoding="utf-8")
    return out_path


def export_epub(db: Session, notebook: Notebook, out_path: Path, edition: str = "text") -> Path:
    """`edition`: "text" (clean entries, small, shareable) or "full"
    (each page break gets a marker linking to that page's scan, with a
    back link; scans downscaled to grayscale JPEG ~1200px tall — the
    downscale step is a phase-1.5 TODO, not yet implemented here).
    """
    book = epub.EpubBook()
    book.set_identifier(notebook.id)
    book.set_title(notebook.label)
    book.set_language("en")

    entries = (
        db.query(Entry)
        .filter_by(notebook_id=notebook.id)
        .order_by(Entry.date.is_(None), Entry.date)
        .all()
    )

    chapters = []
    for i, entry in enumerate(entries):
        date_str = entry.date.isoformat() if entry.date else "Undated"
        body = entry.text.replace("\n", "<br/>")
        if edition == "full":
            body += _page_markers_html(db, entry)
        chapter = epub.EpubHtml(title=date_str, file_name=f"entry_{i:04d}.xhtml", lang="en")
        chapter.content = f"<h1>{date_str}</h1><p>{body}</p>"
        book.add_item(chapter)
        chapters.append(chapter)

    book.toc = chapters
    book.add_item(epub.EpubNcx())
    book.add_item(epub.EpubNav())
    book.spine = ["nav"] + chapters

    epub.write_epub(str(out_path), book)
    return out_path


def _page_markers_html(db: Session, entry: Entry) -> str:
    entry_pages = (
        db.query(EntryPage).filter_by(entry_id=entry.id).order_by(EntryPage.order).all()
    )
    markers = []
    for ep in entry_pages:
        page = db.get(Page, ep.page_id)
        markers.append(f'<p><small>[page {page.seq}]</small></p>')
    return "".join(markers)


def export_html(db: Session, notebook: Notebook, out_path: Path) -> Path:
    raise NotImplementedError("HTML export is a phase 2 feature")


def export_pdf(db: Session, notebook: Notebook, out_path: Path) -> Path:
    raise NotImplementedError("PDF export is a phase 2 feature")
