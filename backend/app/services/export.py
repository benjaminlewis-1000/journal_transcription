"""Export formats. Markdown and EPUB work; HTML and PDF are kept as
placeholders, not built yet (export design is still being worked out). Every export rebuilds from the current `entries` table, so it's
always in sync with the latest stitch, and takes its entries in the same
reading order as the reading screen (`entry_order.notebook_entries`).
"""
from __future__ import annotations

import io
from pathlib import Path

from ebooklib import epub
from sqlalchemy.orm import Session

from app.models import Entry, EntryPage, Notebook, Page
from app.services.entry_order import notebook_entries
from app.services.page_image import page_picture

# Camera-resolution originals would bloat the epub hugely if embedded
# as-is -- downscale to this max height before embedding (phase-1.5 TODO
# that was open until this was actually implemented).
MAX_EXPORT_IMAGE_HEIGHT = 1600


def entry_title(entry: Entry) -> str:
    """An entry's heading in every export."""
    return entry.date.isoformat() if entry.date else "Undated"


def export_markdown(db: Session, notebook: Notebook, out_path: Path) -> Path:
    lines = [f"# {notebook.label}\n"]
    for item in notebook_entries(db, notebook.id).entries:
        lines.append(f"## {entry_title(item.entry)}\n")
        lines.append(item.entry.text + "\n")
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

    Both editions take entries in reading order (`notebook_entries`).
    "full" slots each deferred image chapter in at its page's `seq`:
    deferred pages have no date of their own (most commonly a notebook's
    front cover, before any dated entry exists at all).
    """
    book = epub.EpubBook()
    book.set_identifier(notebook.id)
    book.set_title(notebook.label)
    book.set_language("en")

    ordered = notebook_entries(db, notebook.id)
    pages_by_id, seq_by_id = ordered.pages_by_id, ordered.seq_by_id

    # (anchor_seq, "entry", (entry, ordered entry_pages)) or
    # (anchor_seq, "image", page), already in reading order.
    chapter_specs: list[tuple[float, str, object]] = [
        (item.anchor_seq, "entry", (item.entry, item.entry_pages)) for item in ordered.entries
    ]
    if edition == "full":
        for page in pages_by_id.values():
            if page.deferred and page.include_image:
                chapter_specs.append((seq_by_id[page.id], "image", page))
        # Stable, so entries starting on the same page keep their order.
        chapter_specs.sort(key=lambda spec: spec[0])

    chapters = []
    for i, (_anchor_seq, kind, payload) in enumerate(chapter_specs):
        if kind == "entry":
            entry, entry_pages = payload
            date_str = entry_title(entry)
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
    raise NotImplementedError("HTML export isn't built yet")


def export_pdf(db: Session, notebook: Notebook, out_path: Path) -> Path:
    raise NotImplementedError("PDF export isn't built yet")
