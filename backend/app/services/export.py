"""Export formats. Markdown and EPUB are phase 1; HTML/PDF are phase 2
stubs. Every export rebuilds from the current `entries` table, so it's
always in sync with the latest stitch.
"""
from __future__ import annotations

import io
from pathlib import Path

from ebooklib import epub
from sqlalchemy.orm import Session

from app.models import Entry, EntryPage, Notebook, Page
from app.services.notebook_pages import pages_with_seq_for_notebook
from app.services.page_image import page_picture

# Camera-resolution originals would bloat the epub hugely if embedded
# as-is -- downscale to this max height before embedding (phase-1.5 TODO
# that was open until this was actually implemented).
MAX_EXPORT_IMAGE_HEIGHT = 1600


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
    """`edition`: "text" (clean entries, small, shareable, no images at
    all) or "full" (each page break gets a marker linking to that
    page's scan; deferred pages -- covers, doodles, anything marked
    "not journal content" in split review, see Page.deferred -- get
    their own image-only chapter instead of being transcribed; and any
    page with `include_image` set, deferred or not, gets its raw
    (downscaled) image embedded -- inset right after a transcribed
    page's own text, or as the entirety of a deferred page's chapter).

    Chapter order for "full" is each chapter's anchor page `seq`
    (an entry's lowest-seq page; a deferred image chapter's own seq),
    not `Entry.date` -- deferred pages have no date of their own (most
    commonly a notebook's front cover, before any dated entry exists at
    all), so date-sorting can't place them correctly. In practice this
    matches the date order anyway, since inferred dates track physical
    page order. "text" edition has no images to place, so it keeps the
    plain date sort.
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
    # Includes pages pointed in from another project, not just this
    # notebook's own primary ones -- see pages_with_seq_for_notebook.
    # `seq_by_id` is this page's position *within this notebook*; a
    # pointer page's own Page.seq would reflect its primary notebook's
    # ordering instead, so it's threaded through explicitly rather than
    # read off `page.seq` anywhere below.
    pages_with_seq = pages_with_seq_for_notebook(db, notebook.id)
    pages_by_id = {page.id: page for page, _ in pages_with_seq}
    seq_by_id = {page.id: seq for page, seq in pages_with_seq}

    # (anchor_seq, "entry", (entry, ordered entry_pages)) or
    # (anchor_seq, "image", page) -- sorted together below for "full".
    chapter_specs: list[tuple[float, str, object]] = []
    for entry in entries:
        entry_pages = db.query(EntryPage).filter_by(entry_id=entry.id).order_by(EntryPage.order).all()
        seqs = [seq_by_id[ep.page_id] for ep in entry_pages if ep.page_id in seq_by_id]
        anchor_seq = min(seqs) if seqs else float("inf")
        chapter_specs.append((anchor_seq, "entry", (entry, entry_pages)))

    if edition == "full":
        for page in pages_by_id.values():
            if page.deferred and page.include_image:
                chapter_specs.append((seq_by_id[page.id], "image", page))
        chapter_specs.sort(key=lambda spec: spec[0])

    chapters = []
    for i, (_anchor_seq, kind, payload) in enumerate(chapter_specs):
        if kind == "entry":
            entry, entry_pages = payload
            date_str = entry.date.isoformat() if entry.date else "Undated"
            body = entry.text.replace("\n", "<br/>")
            if edition == "full":
                body += _entry_pages_html(book, pages_by_id, seq_by_id, entry_pages)
            chapter = epub.EpubHtml(title=date_str, file_name=f"entry_{i:04d}.xhtml", lang="en")
            chapter.content = f"<h1>{date_str}</h1><p>{body}</p>"
        else:
            page = payload
            seq = seq_by_id[page.id]
            book.add_item(_epub_image_item(page, seq))
            chapter = epub.EpubHtml(title=f"Page {seq}", file_name=f"image_{i:04d}.xhtml", lang="en")
            chapter.content = f'<h1>Page {seq}</h1><img src="{_image_file_name(seq)}" alt="page {seq}"/>'
        book.add_item(chapter)
        chapters.append(chapter)

    book.toc = chapters
    book.add_item(epub.EpubNcx())
    book.add_item(epub.EpubNav())
    book.spine = ["nav"] + chapters

    epub.write_epub(str(out_path), book)
    return out_path


def _image_file_name(seq: int) -> str:
    return f"images/page_{seq:04d}.jpg"


def _downscaled_jpeg_bytes(page: Page) -> bytes:
    image = page_picture(page).convert("RGB")
    if image.height > MAX_EXPORT_IMAGE_HEIGHT:
        scale = MAX_EXPORT_IMAGE_HEIGHT / image.height
        image = image.resize((round(image.width * scale), MAX_EXPORT_IMAGE_HEIGHT))
    buf = io.BytesIO()
    image.save(buf, "JPEG", quality=85)
    return buf.getvalue()


def _epub_image_item(page: Page, seq: int) -> epub.EpubImage:
    item = epub.EpubImage(uid=f"img-page-{seq}", file_name=_image_file_name(seq), media_type="image/jpeg")
    item.content = _downscaled_jpeg_bytes(page)
    return item


def _entry_pages_html(book: epub.EpubBook, pages_by_id: dict[str, Page], seq_by_id: dict[str, int], entry_pages: list[EntryPage]) -> str:
    markers = []
    for ep in entry_pages:
        page = pages_by_id.get(ep.page_id)
        if page is None:
            continue
        seq = seq_by_id[page.id]
        markers.append(f'<p><small>[page {seq}]</small></p>')
        if page.include_image:
            # An "inset" image on an otherwise normally-transcribed page
            # -- independent of `deferred`, see Page.include_image.
            book.add_item(_epub_image_item(page, seq))
            markers.append(f'<img src="{_image_file_name(seq)}" alt="page {seq}"/>')
    return "".join(markers)


def export_html(db: Session, notebook: Notebook, out_path: Path) -> Path:
    raise NotImplementedError("HTML export is a phase 2 feature")


def export_pdf(db: Session, notebook: Notebook, out_path: Path) -> Path:
    raise NotImplementedError("PDF export is a phase 2 feature")
