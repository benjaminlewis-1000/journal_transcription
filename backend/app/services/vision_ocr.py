"""Google Vision OCR for word-level boxes and a second confidence signal,
run right after a split is approved (see the worker's `run_vision_ocr_pending`).
Its words are stored as-is (`OcrWord` per word, grouped by paragraph as a
line proxy); fuzzy-aligning them to Claude's transcription per line to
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
from app.models import OcrRun, OcrWord, Page
from app.services.drive_client import get_shared_credentials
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
    with open(page.image_path, "rb") as f:
        image = vision.Image(content=f.read())
    response = client.document_text_detection(image=image)
    if response.error.message:
        raise RuntimeError(f"Vision API error: {response.error.message}")

    ocr_run = OcrRun(page_id=page.id, engine="google_vision", raw_json={})
    db.add(ocr_run)
    db.flush()

    line = 0
    for doc_page in response.full_text_annotation.pages:
        for block in doc_page.blocks:
            for paragraph in block.paragraphs:
                words_text = []
                for word in paragraph.words:
                    text = "".join(symbol.text for symbol in word.symbols)
                    words_text.append(text)
                    confidence = word.confidence if word.confidence else None
                    db.add(
                        OcrWord(
                            ocr_run_id=ocr_run.id,
                            line=line,
                            text=text,
                            confidence=confidence,
                            bbox=_bbox(word.bounding_box),
                        )
                    )
                line += 1

    db.commit()
    # Only safe once the OCR run is actually committed -- see
    # app/services/pages_review.py's module docstring. No-ops if this
    # page doesn't have an accepted transcription yet.
    ensure_review_cache(db, page)
    return ocr_run
