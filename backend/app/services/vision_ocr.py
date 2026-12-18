"""Google Vision OCR for word-level boxes and a second confidence signal,
run right after a split is approved (see the worker's `run_vision_ocr_pending`).
Its words are stored as-is, as one list on the run (`OcrRun.words`, each
word tagged with Vision's paragraph number); fuzzy-aligning them to Claude's transcription per line to
feed `app/services/flagging.py`'s disagreement check is a later step, not
done here.

Uses the exact same credential as Drive access (`drive_client.
get_shared_credentials`) -- one Google Cloud project/service account for
both rather than a separate upload for each, since in practice that's
usually a single already-existing project (e.g. one already set up for
handwriting OCR work) rather than two. `drive_client.SCOPES` covers both
APIs for that reason.
"""
from __future__ import annotations

from google.cloud import vision

from app.config import get_settings
from app.models import OcrRun, Page
from app.services.drive_client import get_shared_credentials
from app.services.ocr_align import pack_word
from app.services.page_image import page_jpeg
from app.services.pages_review import ensure_review_cache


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
    """
    settings = get_settings(owner_id)
    if not settings.google_vision_enabled:
        return None

    client = _vision_client(owner_id)
    image = vision.Image(content=page_jpeg(page))
    response = client.document_text_detection(image=image)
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

    ocr_run = OcrRun(page_id=page.id, engine="google_vision", raw_json={}, words=words)
    db.add(ocr_run)
    db.commit()
    # Only safe once the OCR run is actually committed -- see
    # app/services/pages_review.py's module docstring. No-ops if this
    # page doesn't have an accepted transcription yet.
    ensure_review_cache(db, page)
    return ocr_run
