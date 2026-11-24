"""Characterization tests against real (partially redacted) journal
photos, not just synthetic images -- catches regressions synthetic
fixtures can't, since real photos have real noise, real black-
background framing, and real spiral-binding texture.

Fixtures in tests/fixtures/real_scans/ are downscaled crops of real
Brazil mission journal pages, redacted before being committed: the bulk
of each page (where the handwriting itself is) is heavily Gaussian-
blurred and then given an UnsharpMask pass to restore macro-level
contrast without recovering any letter-level detail the blur already
destroyed. A margin strip around the photo's outer border and a strip
around the spine are left as real, unblurred pixels -- by the user's
own explicit choice, made with full knowledge that this leaves some
words, a date header, and a closing sentence legible in those strips
(see the conversation this was built in). Never re-derive these
fixtures from a less-redacted version without that same explicit
sign-off.

Expected split_x/score values below are the algorithm's own output
against these exact fixture files, captured when they were added --
this is a regression/characterization check ("did a later change move
this"), not a claim about the true spine location in the original
photo. Tolerance is expressed as a fraction of image width, not a flat
pixel count, per the user's own request -- so it scales the same way
on a differently-sized fixture.
"""
from pathlib import Path

from PIL import Image

from app.services.split import score_split

FIXTURES_DIR = Path(__file__).parent / "fixtures" / "real_scans"
MAX_DRIFT_FRACTION = 0.02  # "a couple percent of the image"


def _assert_split_x_within_tolerance(result, expected_split_x: int) -> None:
    max_drift_px = result.width * MAX_DRIFT_FRACTION
    assert abs(result.split_x - expected_split_x) <= max_drift_px, (
        f"split_x drifted {abs(result.split_x - expected_split_x)}px "
        f"(> {MAX_DRIFT_FRACTION:.0%} of width={result.width})"
    )


def test_first0081_known_divergence_case():
    """NOT a "this is correct" assertion -- confirmed elsewhere in this
    session that this image's true spine sits at ~48% of width (visible
    in the original, unblurred photo), but blurring this particular
    image washes out the real gutter contrast enough that the algorithm
    lands on a different dark region instead (~36%). Tracked here so a
    future change that moves this further is still noticed, not because
    the current value is the right answer.
    """
    image = Image.open(FIXTURES_DIR / "first0081.jpg")
    result = score_split(image)
    _assert_split_x_within_tolerance(result, 322)
    assert result.is_spread_candidate is True


def test_sixth0046_heavy_black_background_on_all_sides():
    """The actual bug case: a spiral-bound journal photographed on a
    dark surface with black framing on every side, which used to tank
    gutter/contrast scoring even when the spine was found in roughly
    the right place (see _crop_to_content's docstring). This one's
    detected position does match the true spine closely.
    """
    image = Image.open(FIXTURES_DIR / "sixth0046.jpg")
    result = score_split(image)
    _assert_split_x_within_tolerance(result, 438)
    assert result.is_spread_candidate is True


def test_third0052_plain_bound_notebook_thin_border():
    """A different, non-spiral notebook with a much thinner black
    border -- the "clean" case that scored well even before the
    content-cropping fix. Detected position is close to the true spine.
    """
    image = Image.open(FIXTURES_DIR / "third0052.jpg")
    result = score_split(image)
    _assert_split_x_within_tolerance(result, 467)
    assert result.is_spread_candidate is True
