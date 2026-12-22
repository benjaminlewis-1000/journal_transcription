"""Boxed pictures on a page (models.PagePicture): checking a box drawn on
the page picture, and cutting that part out on request -- never saved as
a file, like page pictures themselves (see page_image.py)."""
from __future__ import annotations

import hashlib
import io

from app.models import Page, PagePicture
from app.services.page_image import JPEG_QUALITY, page_picture, page_picture_etag

# Smaller than this on either side is a slip of the mouse, not a picture.
MIN_SIDE = 8


class BadBox(ValueError):
    pass


def checked_box(page: Page, x0: int, y0: int, x1: int, y1: int) -> tuple[int, int, int, int]:
    """The box with its corners in order and kept inside the picture (a
    drag that ran off the edge stops at it). Raises BadBox if what's left
    is too small to be a picture."""
    width, height = page_picture(page).size
    left, right = sorted((max(0, min(x0, width)), max(0, min(x1, width))))
    top, bottom = sorted((max(0, min(y0, height)), max(0, min(y1, height))))
    if right - left < MIN_SIDE or bottom - top < MIN_SIDE:
        raise BadBox(f"A picture box must be at least {MIN_SIDE} pixels on each side, inside the page.")
    return left, top, right, bottom


def picture_jpeg(page: Page, picture: PagePicture) -> bytes:
    region = page_picture(page).convert("RGB").crop((picture.x0, picture.y0, picture.x1, picture.y1))
    buf = io.BytesIO()
    region.save(buf, "JPEG", quality=JPEG_QUALITY)
    return buf.getvalue()


def picture_etag(page: Page, picture: PagePicture) -> str:
    """Changes when the page's picture or the box does. No rendering."""
    key = repr((page_picture_etag(page), picture.x0, picture.y0, picture.x1, picture.y1))
    return hashlib.sha256(key.encode()).hexdigest()[:32]


def as_dict(picture: PagePicture) -> dict:
    return {"id": picture.id, "x0": picture.x0, "y0": picture.y0, "x1": picture.x1, "y1": picture.y1}
