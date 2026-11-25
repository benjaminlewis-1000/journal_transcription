import numpy as np
from PIL import Image

from app.services.split import detect_layout, score_split, split_image


def _spread_with_dark_spine(width=1000, height=700, spine_x=None, spine_width=20) -> Image.Image:
    """A synthetic two-page spread: light background, a dark vertical band
    for the spine, and no ink in the gutter either side of it.
    """
    spine_x = spine_x if spine_x is not None else width // 2
    arr = np.full((height, width), 230, dtype=np.uint8)  # light page background
    lo, hi = spine_x - spine_width // 2, spine_x + spine_width // 2
    arr[:, lo:hi] = 30  # dark spine
    return Image.fromarray(arr, mode="L").convert("RGB")


def test_detect_layout_flags_wide_images_as_spread_candidates():
    assert detect_layout(_spread_with_dark_spine(1000, 700)) is True
    assert detect_layout(_spread_with_dark_spine(700, 1000)) is False


def test_score_split_finds_the_spine_near_its_true_location():
    image = _spread_with_dark_spine(width=1200, height=800, spine_x=620)
    result = score_split(image)
    assert abs(result.split_x - 620) <= 5
    assert result.is_spread_candidate is True


def test_score_split_scores_clean_spine_higher_than_ink_in_the_gutter():
    clean = _spread_with_dark_spine(width=1200, height=800, spine_x=600)

    arr = np.asarray(clean).copy()
    # Simulate ink bleeding across the gutter right beside the spine.
    arr[100:120, 560:640, :] = 40
    dirty = Image.fromarray(arr)

    clean_score = score_split(clean).score
    dirty_score = score_split(dirty).score
    assert clean_score > dirty_score


def test_split_image_trims_the_gutter_off_each_half():
    image = _spread_with_dark_spine(width=1000, height=700, spine_x=500)
    left, right = split_image(image, split_x=500, trim=20)
    assert left.size[0] == 480  # 500 - 20
    assert right.size[0] == 480  # 1000 - (500 + 20)
    assert left.size[1] == right.size[1] == 700


def test_split_image_with_straight_split_x_bottom_matches_vertical_cut():
    image = _spread_with_dark_spine(width=1000, height=700, spine_x=500)
    left_a, right_a = split_image(image, split_x=500, trim=20)
    left_b, right_b = split_image(image, split_x=500, split_x_bottom=500, trim=20)
    assert np.array_equal(np.asarray(left_a), np.asarray(left_b))
    assert np.array_equal(np.asarray(right_a), np.asarray(right_b))


def test_split_image_diagonal_keeps_outer_edges_aligned_and_pads_gutter_side():
    image = _spread_with_dark_spine(width=1000, height=700, spine_x=500)
    left, right = split_image(image, split_x=400, split_x_bottom=600, trim=20)

    # Outer edges: left half is as wide as the furthest (bottom) spine
    # position allows, right half as wide as the furthest (top) position.
    assert left.size == (580, 700)  # max(400, 600) - 20
    assert right.size == (580, 700)  # 1000 - (min(400, 600) + 20)
    assert left.size[1] == right.size[1] == 700

    left_arr = np.asarray(left)
    right_arr = np.asarray(right)
    from app.services.split import SPINE_FILL_COLOR

    # Top row: real spine is at x=400, well left of this half's max width
    # (580) -- the gutter-side margin beyond the real top-row edge must be
    # padding, not sampled image content.
    assert tuple(left_arr[0, 579]) == SPINE_FILL_COLOR
    # Bottom row: real spine is at x=600, i.e. right at this half's edge --
    # no padding needed there.
    assert tuple(left_arr[699, 579]) != SPINE_FILL_COLOR

    # Right half: canvas starts at x=min(400,600)+20=420. At the top row
    # the real spine is at x=400, so content already starts right at this
    # canvas's local x=0 -- no padding. At the bottom row the spine is at
    # x=600, so everything from local x=0 up to (600-420)=180 is outside
    # the real page and must be padding.
    assert tuple(right_arr[0, 0]) != SPINE_FILL_COLOR
    assert tuple(right_arr[699, 0]) == SPINE_FILL_COLOR


def _spread_on_black_background(width=1200, height=800, border=150, spine_x=600, spine_width=20) -> Image.Image:
    """Simulates a phone photo of an open notebook sitting on a dark
    surface, with a black border framing the actual page content --
    the real failure mode found against live scans.
    """
    full = np.zeros((height + border * 2, width + border * 2), dtype=np.uint8)  # black background
    page = np.asarray(_spread_with_dark_spine(width, height, spine_x, spine_width).convert("L"))
    full[border:border + height, border:border + width] = page
    return Image.fromarray(full, mode="L").convert("RGB")


def test_score_split_ignores_a_black_photo_background():
    """The real bug: a black border around the page content drags the
    brightness baseline down, which used to tank gutter/contrast
    scoring even when the spine was found in the right place.
    """
    clean = _spread_with_dark_spine(width=1200, height=800, spine_x=600)
    bordered = _spread_on_black_background(width=1200, height=800, spine_x=600)

    clean_score = score_split(clean).score
    bordered_score = score_split(bordered).score
    assert bordered_score > clean_score * 0.8  # not tanked by the border


def test_score_split_maps_spine_x_back_to_full_image_coordinates():
    bordered = _spread_on_black_background(width=1200, height=800, border=150, spine_x=600)
    result = score_split(bordered)
    # spine sits at border + 600 in the full (uncropped) frame
    assert abs(result.split_x - 750) <= 10


def test_score_split_applies_rotation_before_scoring():
    # A spine at x=620 in a 1200x800 image, rotated 90 degrees clockwise,
    # should be found at its new location in the rotated frame.
    image = _spread_with_dark_spine(width=1200, height=800, spine_x=620)
    rotated = image.rotate(90, expand=True)  # what a 90-degree-off photo looks like

    result = score_split(rotated, rotation=90)  # correcting back: 90 clockwise undoes the 90 CCW photo rotation
    assert result.is_spread_candidate is True
    assert abs(result.split_x - 620) <= 5


def test_split_image_applies_rotation_to_match_score_split():
    image = _spread_with_dark_spine(width=1000, height=700, spine_x=500)
    rotated = image.rotate(90, expand=True)

    left, right = split_image(rotated, split_x=500, rotation=270, trim=20)
    assert left.size[1] == right.size[1] == 700  # back to the original (un-rotated) height


def test_score_split_finds_a_spine_near_the_edge_of_the_search_band_not_snapped_to_it():
    """Regression: np.convolve(..., mode="same") implicitly zero-pads
    past the array's edges, and real page brightness (~200+/255)
    dropping toward that implicit zero made _smooth() falsely read as
    very dark right at the edges of the band _find_spine searches --
    argmin then always gravitated to the band's edge instead of the
    real spine, regardless of where it actually was. A spine placed
    off-center (but still within the search band) is the case that
    actually exercises this -- a dead-center spine wouldn't.
    """
    # Width 1200: center=600, MIDDLE_BAND_FRACTION=0.30 -> band is [420, 780].
    # Placing the spine near 440 sits close to that band's left edge.
    image = _spread_with_dark_spine(width=1200, height=800, spine_x=440)
    result = score_split(image)
    assert abs(result.split_x - 440) <= 10
