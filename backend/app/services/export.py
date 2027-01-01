"""Export formats. Markdown and EPUB work; HTML and PDF are kept as
placeholders, not built yet (export design is still being worked out).
Every export rebuilds from the current `entries` table, so it's always in
sync with the latest stitch, and takes its entries in the same reading
order as the reading screen (`entry_order.notebook_entries`). Boxed
pictures (models.PagePicture) go where stitch put them (Entry.pictures),
via `entry_parts`, in every format -- alongside the text, never instead.
"""
from __future__ import annotations

import html
import io
import os
import re
import uuid
from pathlib import Path

from ebooklib import epub
from sqlalchemy.orm import Session

from PIL import Image

from app.models import Entry, EntryPage, Notebook, Page, PagePicture
from app.services.entry_order import notebook_entries
from app.services.page_image import page_picture

# Camera-resolution originals would bloat the epub hugely if embedded
# as-is -- downscale to this max height before embedding (phase-1.5 TODO
# that was open until this was actually implemented).
MAX_EXPORT_IMAGE_HEIGHT = 1600


def page_number(seq: int | None) -> int | None:
    """The number a page is shown with: where it comes in its journal, the
    first page being page 1, as on the screens (frontend
    utils/pageNumber.ts). A page's seq (Page.seq, or a pointer's) counts
    from 0: the app's own order for a journal's pages, kept as it is."""
    return None if seq is None else seq + 1


def entry_title(entry: Entry) -> str:
    """An entry's heading in every export."""
    return entry.date.isoformat() if entry.date else "Undated"


def entry_parts(entry: Entry) -> list[str | dict]:
    """The entry's text cut at its pictures (see Entry.pictures): text, and
    in between a picture's {"picture_id", "page_id", "page_seq"} where it
    goes. Whitespace at each cut is dropped -- a picture stands on its own."""
    parts: list[str | dict] = []
    cursor = 0
    for picture in entry.pictures or []:
        parts.append(entry.text[cursor : picture["offset"]])
        parts.append(picture)
        cursor = picture["offset"]
    parts.append(entry.text[cursor:])
    if len(parts) == 1:
        return parts
    trimmed = []
    for i, part in enumerate(parts):
        if isinstance(part, str):
            part = part.lstrip() if i > 0 else part
            part = part.rstrip() if i < len(parts) - 1 else part
            if not part:
                continue
        trimmed.append(part)
    return trimmed


FORMATS = ("md", "epub", "html", "pdf")


def export_file_name(label: str, ext: str) -> str:
    """The file an export is saved as: the notebook's label, with anything
    that could take it out of the exports folder (a "/" or "..", from a
    Drive folder's name) or upset a file system turned into "_" (audit
    #37). Letters with accents are kept."""
    stem = re.sub(r"[^\w .,()'-]+", "_", label).strip(" .") or "notebook"
    return f"{stem}.{ext}"


def write_export(db: Session, notebook: Notebook, out_dir: Path, fmt: str, edition: str = "text") -> Path:
    """Exports `notebook` as `fmt` into `out_dir`. It's written to a
    temporary file and then swapped into place, so a download that starts
    meanwhile gets the old file or the new one, never half of one (two
    exports of one notebook at once used to write the same file)."""
    if fmt not in FORMATS:
        raise ValueError(f"unknown format {fmt}")
    final = out_dir / export_file_name(notebook.label, fmt)
    partial = out_dir / f".{final.name}.{uuid.uuid4().hex}.part"
    try:
        if fmt == "md":
            export_markdown(db, notebook, partial)
        elif fmt == "epub":
            export_epub(db, notebook, partial, edition=edition)
        else:
            (export_html if fmt == "html" else export_pdf)(db, notebook, partial)
        os.replace(partial, final)
    finally:
        partial.unlink(missing_ok=True)
    return final


def export_markdown(db: Session, notebook: Notebook, out_path: Path) -> Path:
    lines = [f"# {notebook.label}\n"]
    for item in notebook_entries(db, notebook.id).entries:
        lines.append(f"## {entry_title(item.entry)}\n")
        # A Markdown file can't carry the picture itself: it says one is there.
        body = "\n\n".join(part if isinstance(part, str) else f"[picture, page {page_number(part['page_seq'])}]" for part in entry_parts(item.entry))
        lines.append(body + "\n")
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
    added_pictures: set[str] = set()
    # A page in two entries (one ends on it, the next starts there) is
    # inset in both: its picture goes into the book once, or the book has
    # two files with one name, which strict readers refuse (audit #41).
    added_pages: set[str] = set()
    for i, (_anchor_seq, kind, payload) in enumerate(chapter_specs):
        if kind == "entry":
            entry, entry_pages = payload
            date_str = entry_title(entry)
            # Escaped: an "&" or "<" in a journal line would otherwise break
            # the chapter's XHTML (and some readers refuse the whole book).
            body = ""
            for part in entry_parts(entry):
                if isinstance(part, str):
                    body += html.escape(part, quote=False).replace("\n", "<br/>")
                else:
                    body += _epub_picture_html(db, book, part, added_pictures)
            if edition == "full":
                body += _entry_pages_html(book, pages_by_id, seq_by_id, entry_pages, added_pages)
            chapter = epub.EpubHtml(title=date_str, file_name=f"entry_{i:04d}.xhtml", lang="en")
            chapter.content = f"<h1>{date_str}</h1><p>{body}</p>"
        else:
            page = payload
            seq = seq_by_id[page.id]
            _add_page_image(book, page, seq, added_pages)
            chapter = epub.EpubHtml(title=f"Page {page_number(seq)}", file_name=f"image_{i:04d}.xhtml", lang="en")
            chapter.content = f'<h1>Page {page_number(seq)}</h1><img src="{_image_file_name(seq)}" alt="page {page_number(seq)}"/>'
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


def _epub_picture_html(db: Session, book: epub.EpubBook, part: dict, added: set[str]) -> str:
    """A boxed picture in an EPUB chapter: its own paragraph, between the
    text before and after it. The image goes into the book once."""
    picture = db.get(PagePicture, part["picture_id"])
    if picture is None:  # deleted since the last stitch
        return ""
    file_name = f"images/picture_{picture.id}.jpg"
    if picture.id not in added:
        item = epub.EpubImage(uid=f"img-picture-{picture.id}", file_name=file_name, media_type="image/jpeg")
        region = page_picture(picture.page).crop((picture.x0, picture.y0, picture.x1, picture.y1))
        item.content = _downscaled_jpeg(region)
        book.add_item(item)
        added.add(picture.id)
    return f'</p><p class="picture"><img src="{file_name}" alt="A picture from page {page_number(part["page_seq"])}"/></p><p>'


def _downscaled_jpeg_bytes(page: Page) -> bytes:
    return _downscaled_jpeg(page_picture(page))


def _downscaled_jpeg(image: Image.Image) -> bytes:
    image = image.convert("RGB")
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


def _add_page_image(book: epub.EpubBook, page: Page, seq: int, added: set[str]) -> None:
    if page.id not in added:
        book.add_item(_epub_image_item(page, seq))
        added.add(page.id)


def _entry_pages_html(book: epub.EpubBook, pages_by_id: dict[str, Page], seq_by_id: dict[str, int], entry_pages: list[EntryPage], added_pages: set[str]) -> str:
    markers = []
    for ep in entry_pages:
        page = pages_by_id.get(ep.page_id)
        if page is None:
            continue
        seq = seq_by_id[page.id]
        markers.append(f'<p><small>[page {page_number(seq)}]</small></p>')
        if page.include_image:
            # An "inset" image on an otherwise normally-transcribed page
            # -- independent of `deferred`, see Page.include_image.
            _add_page_image(book, page, seq, added_pages)
            markers.append(f'<img src="{_image_file_name(seq)}" alt="page {page_number(seq)}"/>')
    return "".join(markers)


def export_html(db: Session, notebook: Notebook, out_path: Path) -> Path:
    raise NotImplementedError("HTML export isn't built yet")


def export_pdf(db: Session, notebook: Notebook, out_path: Path) -> Path:
    raise NotImplementedError("PDF export isn't built yet")
