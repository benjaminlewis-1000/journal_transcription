"""Two-page-spread detection and scoring — pure image code, no API calls.

Mirrors the build outline's algorithm: the spine is the darkest smoothed
column band in the middle 30% of the grayscale image (the spiral binding),
and the split line gets a 0-1 score from gutter clearance, spine contrast,
spine width, and left/right half balance. Gutter clearance is weighted
heaviest since ink there means the cut may slice through words.
"""
from __future__ import annotations

import hashlib
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from PIL import Image

# A hash of this file's own source -- stamped on every Scan at scoring
# time (see Scan.split_algorithm_version), so a later algorithm change
# (like the _smooth() edge-bias fix) can be detected automatically
# instead of requiring someone to remember to re-run scoring by hand.
# score_pending_scans re-scores any "pending" (not yet reviewed, not
# submitted) scan stamped with an old version -- never touches a scan a
# human already approved or one already sent for transcription, since
# that's a deliberate decision, not a stale guess.
SPLIT_ALGORITHM_VERSION = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()[:12]

MIDDLE_BAND_FRACTION = 0.30
SMOOTH_WINDOW = 15
GUTTER_STRIP_WIDTH = 40
TYPICAL_SPINE_WIDTH = 25  # pixels, calibrate per scanner/DPI
# A row/column whose mean brightness falls below this is treated as the
# black background a phone photo often includes around the notebook,
# not page content -- real scans are rarely this dark, so the threshold
# doesn't need to be aggressive. Calibrate alongside TYPICAL_SPINE_WIDTH
# once more real photos are seen.
CONTENT_BRIGHTNESS_THRESHOLD = 40

WEIGHTS = {
    "gutter_clearance": 0.5,
    "spine_contrast": 0.25,
    "spine_width": 0.15,
    "half_balance": 0.10,
}


@dataclass
class SplitResult:
    split_x: int
    score: float
    is_spread_candidate: bool  # width > height, before any score is applied
    width: int  # the rotated image's pixel width -- the frame split_x is expressed in


def _smooth(arr: np.ndarray, window: int) -> np.ndarray:
    """Edge-replicate padding before a 'valid' convolution, not plain
    `mode="same"` -- `np.convolve(..., mode="same")` implicitly
    zero-pads past the array's boundaries, and since real page
    brightness is ~200+/255, meeting that implicit zero near the edges
    of whatever band is being searched drags the smoothed value sharply
    down right there -- a pure numerical artifact, not a real dark
    feature. `_find_spine`'s argmin then gravitates to the edge of its
    search band instead of the genuine spine, regardless of where the
    spine actually is -- confirmed against a real scan where this
    produced a result ~13% of the image width away from the visible
    spine, consistently biased toward the search band's edge.
    """
    kernel = np.ones(window) / window
    pad = window // 2
    padded = np.pad(arr, pad, mode="edge")
    return np.convolve(padded, kernel, mode="valid")[: len(arr)]


def detect_layout(image: Image.Image) -> bool:
    """`width > height` confirms a spread candidate; a mismatch against the
    notebook's declared layout is left for the caller to flag for review.
    """
    width, height = image.size
    return width > height


def apply_rotation(image: Image.Image, rotation: int) -> Image.Image:
    """Degrees clockwise. `expand=True` so a 90/270 rotation correctly
    swaps width/height instead of cropping to the original frame.
    """
    if rotation % 360 == 0:
        return image
    return image.rotate(-rotation, expand=True)


def _crop_to_content(gray: np.ndarray, threshold: float = CONTENT_BRIGHTNESS_THRESHOLD) -> tuple[int, int, int, int]:
    """Returns (x0, y0, x1, y1) trimming black-background rows/columns
    from the edges inward -- a photographed notebook on a dark surface
    otherwise drags the brightness baseline every other score below
    uses far below real paper white, breaking gutter/contrast scoring
    even when the spine itself is found in roughly the right place.
    Interior dark content (the spine itself, ink) is untouched since
    this only trims from the outside in.
    """
    row_means = gray.mean(axis=1)
    col_means = gray.mean(axis=0)

    def _bounds(means: np.ndarray) -> tuple[int, int]:
        above = np.nonzero(means > threshold)[0]
        if len(above) == 0:
            return 0, len(means)
        return int(above[0]), int(above[-1]) + 1

    y0, y1 = _bounds(row_means)
    x0, x1 = _bounds(col_means)
    return x0, y0, x1, y1


def _find_spine(gray: np.ndarray) -> tuple[int, int]:
    """Returns (spine_center_x, spine_width_px)."""
    height, width = gray.shape
    band_half = int(width * MIDDLE_BAND_FRACTION / 2)
    center = width // 2
    lo, hi = max(0, center - band_half), min(width, center + band_half)

    column_mean = gray[:, lo:hi].mean(axis=0)
    smoothed = _smooth(column_mean, SMOOTH_WINDOW)

    darkest_idx = int(np.argmin(smoothed))
    spine_center_x = lo + darkest_idx

    threshold = smoothed.mean() - smoothed.std()
    below = smoothed < threshold
    spine_width = int(below.sum()) or 1

    return spine_center_x, spine_width


def score_split(image: Image.Image, rotation: int = 0) -> SplitResult:
    """`rotation` (degrees clockwise) is applied first -- a phone photo's
    orientation has to be correct before spine detection means anything,
    and the caller re-scores from scratch whenever rotation changes
    rather than trying to adjust a stale result.
    """
    image = apply_rotation(image, rotation)
    gray_full = np.asarray(image.convert("L"), dtype=np.float32)
    is_spread_candidate = detect_layout(image)
    full_width = gray_full.shape[1]

    # Scored entirely within the actual page content, not the full
    # photographed frame -- a black background around the notebook
    # would otherwise drag gutter/contrast scoring off a meaningless
    # baseline (see CONTENT_BRIGHTNESS_THRESHOLD). split_x is converted
    # back to full-image coordinates at the end, since that's the
    # space split_image() and the frontend's overlay both work in.
    x0, y0, x1, y1 = _crop_to_content(gray_full)
    gray = gray_full[y0:y1, x0:x1]
    height, width = gray.shape

    spine_x_local, spine_width = _find_spine(gray)

    gutter_lo = max(0, spine_x_local - GUTTER_STRIP_WIDTH)
    gutter_hi = min(width, spine_x_local + GUTTER_STRIP_WIDTH)
    gutter_ink = gray[:, gutter_lo:gutter_hi].mean()
    page_ink = gray.mean()
    # Clear gutter -> gutter_ink close to or above page background; dense ink -> lower score.
    gutter_clearance = float(np.clip((gutter_ink - page_ink * 0.5) / (page_ink * 0.5 + 1e-6), 0, 1))

    neighbor_lo = max(0, spine_x_local - GUTTER_STRIP_WIDTH * 2)
    neighbor_hi = min(width, spine_x_local + GUTTER_STRIP_WIDTH * 2)
    neighbors_mean = gray[:, neighbor_lo:neighbor_hi].mean()
    spine_band_mean = gray[:, max(0, spine_x_local - spine_width):spine_x_local + spine_width].mean()
    spine_contrast = float(np.clip((neighbors_mean - spine_band_mean) / (neighbors_mean + 1e-6), 0, 1))

    spine_width_score = float(np.clip(1 - abs(spine_width - TYPICAL_SPINE_WIDTH) / TYPICAL_SPINE_WIDTH, 0, 1))

    half_balance = float(np.clip(1 - abs(spine_x_local - width / 2) / (width / 2), 0, 1))

    score = (
        WEIGHTS["gutter_clearance"] * gutter_clearance
        + WEIGHTS["spine_contrast"] * spine_contrast
        + WEIGHTS["spine_width"] * spine_width_score
        + WEIGHTS["half_balance"] * half_balance
    )

    split_x = x0 + spine_x_local
    return SplitResult(split_x=split_x, score=round(score, 4), is_spread_candidate=is_spread_candidate, width=full_width)


SPINE_FILL_COLOR = (255, 255, 255)  # padding color for the gutter-side margin a diagonal cut leaves exposed


def split_image(
    image: Image.Image,
    split_x: int,
    split_x_bottom: int | None = None,
    rotation: int = 0,
    trim: int | None = None,
) -> tuple[Image.Image, Image.Image]:
    """Cuts at split_x and trims the spiral binding off each half.
    `rotation` must match whatever score_split() was called with --
    split_x is only meaningful in that same, already-rotated frame.

    `split_x_bottom` (defaults to split_x -- a straight vertical cut, the
    common case) lets the spine be a straight line tilted between the top
    and bottom of the image, for a photo that wasn't trued up. Each half
    still comes out as a plain rectangle: the true outer page edge (left
    edge of the left half, right edge of the right half) stays aligned
    exactly as a vertical cut would leave it, and the gutter-side edge --
    the only one that actually varies row to row with the tilt -- is
    padded with SPINE_FILL_COLOR wherever a given row has less real page
    content than the row where the spine sits furthest from that edge.
    """
    image = apply_rotation(image, rotation)
    trim = trim if trim is not None else GUTTER_STRIP_WIDTH // 2
    width, height = image.size
    if split_x_bottom is None or split_x_bottom == split_x:
        left = image.crop((0, 0, max(0, split_x - trim), height))
        right = image.crop((min(width, split_x + trim), 0, width, height))
        return left, right

    arr = np.asarray(image.convert("RGB"))
    rows = np.arange(height)
    # Per-row spine x, linearly interpolated between the top and bottom
    # endpoints -- a straight tilted line, not a curve.
    local_x = split_x + (split_x_bottom - split_x) * rows / max(height - 1, 1)
    local_edge_left = np.clip(local_x - trim, 0, width).astype(int)  # per-row right boundary of real content on the left half
    local_edge_right = np.clip(local_x + trim, 0, width).astype(int)  # per-row left boundary of real content on the right half

    max_x = max(split_x, split_x_bottom)
    min_x = min(split_x, split_x_bottom)

    left_width = max(0, max_x - trim)
    left_canvas = np.full((height, left_width, 3), SPINE_FILL_COLOR, dtype=np.uint8)
    col_idx = np.arange(left_width)
    left_mask = col_idx[None, :] < local_edge_left[:, None]
    left_canvas[left_mask] = arr[:, :left_width][left_mask]

    right_offset = min(width, min_x + trim)
    right_width = max(0, width - right_offset)
    right_canvas = np.full((height, right_width, 3), SPINE_FILL_COLOR, dtype=np.uint8)
    col_idx = np.arange(right_offset, width)
    right_mask = col_idx[None, :] >= local_edge_right[:, None]
    right_canvas[right_mask] = arr[:, right_offset:][right_mask]

    return Image.fromarray(left_canvas), Image.fromarray(right_canvas)
