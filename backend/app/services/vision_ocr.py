"""Google Vision OCR for word-level boxes and a second confidence signal,
run right after a split is approved (see the worker's `run_vision_ocr_pending`).
Its words are stored as-is, as one list on the run (`OcrRun.words`, each
word tagged with Vision's paragraph number). They place each transcribed
line and flagged word on the page picture for the review screen (see
`app/services/pages_review.py`); they don't create flags.

Uses the exact same credential as Drive access (`drive_client.
get_shared_credentials`) -- one Google Cloud project/service account for
both rather than a separate upload for each, since in practice that's
usually a single already-existing project (e.g. one already set up for
handwriting OCR work) rather than two. `drive_client.SCOPES` covers both
APIs for that reason.

Google bills per page sent, so no failure may be retried over and over
(audit #10). `run_vision_ocr` tells an account problem (VisionAccountError:
Google refused before doing any work) from everything else, and the
worker counts and limits both -- see the constants below.
"""
from __future__ import annotations

import logging
import time

import google.auth.exceptions
from google.api_core import exceptions as google_errors
from google.cloud import vision
from sqlalchemy.exc import OperationalError

from app.config import get_settings
from app.models import OcrRun, Page
from app.services.drive_client import get_shared_credentials
from app.services.ocr_align import pack_word
from app.services.page_image import page_jpeg
from app.services.pages_review import ensure_review_cache

log = logging.getLogger("journal.vision_ocr")

# A page whose Vision call failed this many times (not counting account
# problems) is left alone until someone retries it from Failed Pages.
MAX_VISION_ATTEMPTS = 3
# This many failed calls in a row, on any pages, pause Vision for one
# admin for VISION_PAUSE_HOURS; then it tries one page, and pauses again
# if that fails too.
MAX_VISION_FAILURES_IN_A_ROW = 3
VISION_PAUSE_HOURS = 6
VISION_TIMEOUT_SECONDS = 120
# A paid result that fails to save (a busy database) gets this many tries,
# this far apart, before it counts as a failure.
SAVE_ATTEMPTS = 2
SAVE_RETRY_SECONDS = 5

# Google turned the request away without reading the page: a bad or
# revoked credential, the API or billing switched off, a quota, or Google
# itself being down or too slow. No page is to blame for these.
_ACCOUNT_ERRORS = (
    google.auth.exceptions.GoogleAuthError,
    google_errors.Unauthorized,
    google_errors.Forbidden,
    google_errors.TooManyRequests,
    google_errors.ServiceUnavailable,
    google_errors.GatewayTimeout,
    google_errors.InternalServerError,
    google_errors.RetryError,
)


class VisionAccountError(Exception):
    """Vision couldn't be used at all -- the credential wouldn't load, or
    Google turned the request away (see _ACCOUNT_ERRORS). Not this page's
    fault, so it isn't counted against the page."""


def _vision_client(user_id: str | None) -> vision.ImageAnnotatorClient:
    return vision.ImageAnnotatorClient(credentials=get_shared_credentials(user_id))


def _bbox(bounding_poly) -> dict:
    return {"vertices": [{"x": v.x, "y": v.y} for v in bounding_poly.vertices]}


def run_vision_ocr(db, page: Page, owner_id: str | None) -> OcrRun | None:
    """DOCUMENT_TEXT_DETECTION is Vision's feature for dense/handwritten
    text (as opposed to TEXT_DETECTION, tuned for short strings in
    photos) -- the right one for a full journal page.

    `owner_id` is the page's project's `credential_owner_id` -- whichever
    admin's Vision toggle/credential applies here, not the identity of
    whoever happens to trigger this (there usually isn't one; the worker
    calls this on a timer).

    Raises VisionAccountError for an account problem; anything else it
    raises (OriginalMissingError aside) is the page's failure.
    """
    settings = get_settings(owner_id)
    if not settings.google_vision_enabled:
        return None

    try:
        client = _vision_client(owner_id)
    except Exception as exc:
        raise VisionAccountError(f"couldn't load the Google credential: {exc}") from exc
    image = vision.Image(content=page_jpeg(page))
    try:
        # 2 minutes, not the library's 10: a stuck call fails (and is counted) sooner.
        # retry=None: never let the library retry a paid call by itself, as
        # BatchEngine's max_retries=0 (it's the default today; audit #51).
        response = client.document_text_detection(image=image, retry=None, timeout=VISION_TIMEOUT_SECONDS)
    except _ACCOUNT_ERRORS as exc:
        raise VisionAccountError(f"Google turned the request away: {exc}") from exc
    if response.error.message:
        raise RuntimeError(f"Vision API error: {response.error.message}")

    # The whole page's words as one list on the run (see OcrRun.words), in
    # Vision's own order -- pages_review re-sorts into reading order itself.
    words = []
    para = 0
    for doc_page in response.full_text_annotation.pages:
        for block in doc_page.blocks:
            for paragraph in block.paragraphs:
                for word in paragraph.words:
                    text = "".join(symbol.text for symbol in word.symbols)
                    confidence = word.confidence if word.confidence else None
                    words.append(pack_word(text, _bbox(word.bounding_box), confidence, para))
                para += 1

    # The call has been paid for: a busy database gets another try after a
    # pause, rather than losing the result and paying for the page again.
    for attempt in range(1, SAVE_ATTEMPTS + 1):
        try:
            ocr_run = OcrRun(page_id=page.id, engine="google_vision", raw_json={}, words=words)
            db.add(ocr_run)
            db.commit()
            break
        except OperationalError:
            db.rollback()
            if attempt == SAVE_ATTEMPTS:
                raise
            log.warning("saving page %s's Vision OCR failed; trying again in %d s", page.id, SAVE_RETRY_SECONDS)
            time.sleep(SAVE_RETRY_SECONDS)
    # Only safe once the OCR run is actually committed -- see
    # app/services/pages_review.py's module docstring. No-ops if this
    # page doesn't have an accepted transcription yet. The run is saved
    # by now, so a failure here isn't a failed Vision call: the review
    # screen builds the cache itself if it's missing.
    try:
        ensure_review_cache(db, page)
    except Exception:
        db.rollback()
        log.exception("building page %s's review cache after Vision OCR failed", page.id)
    return ocr_run
