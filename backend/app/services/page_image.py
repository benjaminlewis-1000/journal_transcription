"""A page's picture is never saved. Whatever needs it -- the review screen,
transcription, Vision OCR, export -- gets it from `page_picture`/`page_jpeg`,
which cut it from the scan's original (`Scan.source_ref`) using the area
saved on the page itself (`Page.crop`).

That area is worked out once, by the split rules as they stand at the time
(`single_page_crop`/`spread_page_crops`), when the page is created or
re-rotated, and after that it is only ever read. This matters because OCR
word boxes and the transcription's line positions are pixel positions on
the page's picture: the picture must never move under them. A change to
the split code (recalibrating GUTTER_STRIP_WIDTH, say) changes only pages
cut after it. Keep `render` that way: its output must depend on nothing
but the original and the saved numbers.
"""
from __future__ import annotations

import hashlib
import io
import math
import os
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from PIL import Image

from app.services.split import GUTTER_STRIP_WIDTH, apply_rotation

# Fills the part of a page's rectangle that lies across a slanted cut.
SPINE_FILL_COLOR = (255, 255, 255)
JPEG_QUALITY = 90

# Changes whenever this file does -- part of the image endpoint's ETag, so
# a browser's cached copy can't outlive a change to how pictures are made.
_RENDER_CODE_VERSION = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()[:12]


@dataclass(frozen=True)
class PageCrop:
    """Where a page sits on its scan's original: turn the original
    `rotation` degrees clockwise, then keep what lies between the `left`
    and `right` edges, top to bottom. Each edge is an x position in the
    turned picture, at the top row and at the bottom row: the same for a
    straight cut, different where the spine was photographed at a slant.
    """

    rotation: int
    left: tuple[int, int]
    right: tuple[int, int]

    def to_json(self) -> dict:
        return {"rotation": self.rotation, "left": list(self.left), "right": list(self.right)}

    @classmethod
    def from_json(cls, data: dict) -> "PageCrop":
        return cls(
            rotation=int(data["rotation"]),
            left=(int(data["left"][0]), int(data["left"][1])),
            right=(int(data["right"][0]), int(data["right"][1])),
        )


class OriginalMissingError(FileNotFoundError):
    """A scan's original isn't on disk. Raised by every reader here (and
    open_original), so the api can answer with a clear message instead of
    a 500 -- see main.py -- and the worker can hold the page back. The
    originals check (app/services/originals_check.py) finds these on its
    own too, within a minute, and tries to repair them."""

    def __init__(self, path: str):
        super().__init__(f"the original scan file {Path(path).name} is missing ({path})")
        self.path = path


def open_original(source_path: str) -> Image.Image:
    try:
        return Image.open(source_path)
    except FileNotFoundError:
        raise OriginalMissingError(source_path) from None


def original_size(source_path: str) -> tuple[int, int]:
    """The original's (width, height), from its header only."""
    with open_original(source_path) as image:
        return image.size


def _turned_width(size: tuple[int, int], rotation: int) -> int:
    width, height = size
    return height if rotation % 180 == 90 else width


def single_page_crop(size: tuple[int, int], rotation: int) -> PageCrop:
    """The whole original, turned. `size` is the original's (width, height)."""
    width = _turned_width(size, rotation)
    return PageCrop(rotation=rotation % 360, left=(0, 0), right=(width, width))


def spread_page_crops(
    size: tuple[int, int], rotation: int, split_x: int, split_x_bottom: int | None = None, trim: int | None = None
) -> tuple[PageCrop, PageCrop]:
    """A spread's left and right pages, cut at `split_x` (and at
    `split_x_bottom` on the bottom row, for a slanted spine -- a straight
    line between the two), with `trim` pixels of spiral binding taken off
    each side of the cut. Both x values are in the turned frame, the one
    score_split works in.
    """
    trim = GUTTER_STRIP_WIDTH // 2 if trim is None else trim
    width = _turned_width(size, rotation)
    bottom = split_x if split_x_bottom is None else split_x_bottom
    rotation %= 360
    left_page = PageCrop(rotation=rotation, left=(0, 0), right=(split_x - trim, bottom - trim))
    right_page = PageCrop(rotation=rotation, left=(split_x + trim, bottom + trim), right=(width, width))
    return left_page, right_page


def _clamp(value: int, low: int, high: int) -> int:
    return max(low, min(high, value))


def _edge_per_row(edge: tuple[int, int], height: int, width: int) -> np.ndarray:
    """The edge's x on every row: a straight line from its top x to its
    bottom x, cut down to whole pixels."""
    rows = np.arange(height)
    top, bottom = edge
    return np.clip(top + (bottom - top) * rows / max(height - 1, 1), 0, width).astype(int)


def render(source_path: str, crop: PageCrop) -> Image.Image:
    """The page's picture: the original turned by `crop.rotation`, cut to
    the smallest rectangle holding both edges. Along a slanted edge,
    whatever in that rectangle lies outside the page is SPINE_FILL_COLOR.
    """
    turned = apply_rotation(open_original(source_path), crop.rotation)
    width, height = turned.size
    x0 = _clamp(min(crop.left), 0, width)
    x1 = _clamp(max(crop.right), x0, width)
    region = turned.crop((x0, 0, x1, height))
    if crop.left[0] == crop.left[1] and crop.right[0] == crop.right[1]:
        return region

    cols = np.arange(x1 - x0)
    starts = _edge_per_row(crop.left, height, width) - x0
    ends = _edge_per_row(crop.right, height, width) - x0
    inside = (cols[None, :] >= starts[:, None]) & (cols[None, :] < ends[:, None])
    fill = Image.new("RGB", region.size, SPINE_FILL_COLOR)
    return Image.composite(region.convert("RGB"), fill, Image.fromarray(inside))


def page_picture(page) -> Image.Image:
    return render(page.scan.source_ref, PageCrop.from_json(page.crop))


def unchanged_original(page) -> str | None:
    """The original's path when the page's picture is exactly that file, so
    it can be sent as-is with no cutting or re-compressing: an unrotated,
    uncut single page whose original is a plain JPEG (RGB or greyscale)
    carrying no photo metadata. No metadata matters twice over: a browser
    turns a photo with an EXIF orientation tag on display, while every
    saved position assumes its stored pixels; and a re-cut picture carries
    none, so sending as-is must not send anything more (a phone's GPS
    location, say) to the browser, Claude or Google.
    """
    crop = PageCrop.from_json(page.crop)
    if crop.rotation != 0 or crop.left != (0, 0) or crop.right[0] != crop.right[1]:
        return None
    source = page.scan.source_ref
    with open_original(source) as original:
        if not _plain_jpeg(original):
            return None
        if crop.right[0] < original.width:  # render clamps a wider edge to the whole width
            return None
    return source


def plain_jpeg_file(source: str) -> bool:
    """True when the file at `source` may be sent to a browser as it is: a
    plain JPEG (RGB or greyscale) with no photo metadata. See
    unchanged_original for why metadata rules it out."""
    with open_original(source) as original:
        return _plain_jpeg(original)


def _plain_jpeg(original: Image.Image) -> bool:
    return original.format == "JPEG" and original.mode in ("RGB", "L") and not any(key in original.info for key in ("exif", "xmp", "photoshop"))


def page_jpeg(page) -> bytes:
    """The page's picture as JPEG bytes, built in memory (never written to
    disk) -- or the original file's own bytes, when it is the picture."""
    original = unchanged_original(page)
    if original is not None:
        try:
            return Path(original).read_bytes()
        except FileNotFoundError:
            raise OriginalMissingError(original) from None
    buf = io.BytesIO()
    page_picture(page).convert("RGB").save(buf, "JPEG", quality=JPEG_QUALITY)
    return buf.getvalue()


def page_picture_etag(page) -> str:
    """Changes whenever the picture could: a different original file, a
    different cut, or a change to this code. Cheap -- no rendering."""
    source = page.scan.source_ref
    try:
        stat = os.stat(source)
    except FileNotFoundError:
        raise OriginalMissingError(source) from None
    key = repr((source, stat.st_mtime_ns, stat.st_size, sorted(page.crop.items()), _RENDER_CODE_VERSION))
    return hashlib.sha256(key.encode()).hexdigest()[:32]


def scan_preview_etag(scan, max_height: int | None) -> str:
    """The same for a whole scan's preview (Split Review): a different
    original file, rotation or size asked for, or a change to this code."""
    source = scan.source_ref
    try:
        stat = os.stat(source)
    except FileNotFoundError:
        raise OriginalMissingError(source) from None
    key = repr((source, stat.st_mtime_ns, stat.st_size, scan.rotation, max_height, _RENDER_CODE_VERSION))
    return hashlib.sha256(key.encode()).hexdigest()[:32]


def scan_preview_jpeg(scan, max_height: int | None) -> bytes:
    """The whole scan turned by its rotation: at most `max_height` tall
    when that's given (the Split Review grid's tiles), full size
    otherwise (the spine-editing view)."""
    image = apply_rotation(_open_for_height(scan.source_ref, scan.rotation, max_height), scan.rotation)
    if max_height is not None and image.height > max_height:
        scale = max_height / image.height
        image = image.resize((round(image.width * scale), max_height))
    buf = io.BytesIO()
    image.convert("RGB").save(buf, "JPEG", quality=90 if max_height is None else 80)
    return buf.getvalue()


def _open_for_height(source_path: str, rotation: int, max_height: int | None) -> Image.Image:
    """The original, set to decode at the smallest size JPEG allows (1/2,
    1/4 or 1/8) that's still at least `max_height` tall once turned:
    61 ms to 20 ms for a 400px tile, measured on this collection's scans
    (audit #16). Any other format decodes whole, as before."""
    image = open_original(source_path)
    if max_height is None:
        return image
    width, height = image.size
    upright_height = width if rotation % 180 == 90 else height
    if upright_height > max_height:
        scale = max_height / upright_height
        image.draft(image.mode, (math.ceil(width * scale), math.ceil(height * scale)))
    return image
