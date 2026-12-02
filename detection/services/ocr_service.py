import logging

import pytesseract
from PIL import Image
from pytesseract import Output

logger = logging.getLogger(__name__)

MIN_WORD_CONFIDENCE = 40


def _extract_candidate(image, psm: int) -> dict:
    data = pytesseract.image_to_data(
        image,
        lang="tgl+eng",
        config=f"--psm {psm}",
        output_type=Output.DICT,
    )
    words = []
    confidences = []

    for word, raw_confidence in zip(data["text"], data["conf"]):
        word = word.strip()

        try:
            confidence = float(raw_confidence)
        except (TypeError, ValueError):
            continue

        if word and confidence >= MIN_WORD_CONFIDENCE:
            words.append(word)
            confidences.append(confidence)

    return {
        "text": " ".join(words).strip(),
        "confidence": (
            sum(confidences) / len(confidences) / 100
            if confidences
            else None
        ),
    }


def extract_text(image_path: str) -> dict:
    try:
        with Image.open(image_path) as image:
            candidates = [
                _extract_candidate(image, psm=11),
                _extract_candidate(image, psm=6),
            ]
    except pytesseract.TesseractNotFoundError:
        logger.warning("OCR unavailable: Tesseract executable was not found.")
        return {"status": "unavailable", "text": "", "confidence": None}
    except (OSError, pytesseract.TesseractError):
        logger.exception("OCR failed to process the uploaded image.")
        return {"status": "unavailable", "text": "", "confidence": None}

    best_candidate = max(
        candidates,
        key=lambda candidate: (
            candidate["confidence"]
            if candidate["confidence"] is not None
            else -1
        ),
    )
    text = best_candidate["text"]

    return {
        "status": "text_found" if text else "no_text",
        "text": text[:4000],
        "confidence": best_candidate["confidence"],
    }
