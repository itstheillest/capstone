"""
External Verification: Reverse Image Search (via vision_service) and
Google Fact Check Tools API for user-reviewed claim text.
"""

from datetime import date, datetime
from email.utils import parsedate_to_datetime
import logging
import time
import os
import re
from urllib.parse import urlparse
import requests
from django.conf import settings
from detection.services.vision_service import vision_service, VisionService

logger = logging.getLogger(__name__)

def _extract_domain(url: str) -> str:
    try:
        return urlparse(url).netloc or ""
    except Exception:
        return ""


def _parse_review_date(raw_date: str | None) -> date | None:
    if not raw_date:
        return None
    text = str(raw_date).strip()
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00")).date()
    except ValueError:
        pass
    try:
        return parsedate_to_datetime(text).date()
    except Exception:
        return None


def _sanitize_search_query(query_text: str) -> str:
    # The user can edit OCR before submitting. Preserve the actual claim wording
    # (including Tagalog) instead of reducing it to the first five English-like tokens.
    return re.sub(r"\s+", " ", query_text or "").strip()[:500]


class FactCheckService:
    @staticmethod
    def _prepare_compressed_image(image_path: str, max_size_kb: int = 400):
        return VisionService.prepare_compressed_image(image_path, max_size_kb=max_size_kb)

    @staticmethod
    def perform_reverse_image_search(image_path: str) -> list[dict]:
        """
        Delegates web detection to vision_service (GCP Vision -> SerpApi -> Empty Fallback)
        and formats matches for ReverseImageMatch model persistence.
        """
        if not image_path or not os.path.exists(image_path):
            logger.error("Image not found for reverse search: %s", image_path)
            return []

        payload = vision_service.perform_web_detection(image_path=image_path)
        results = []
        seen_urls = set()

        def _append_match(page_url: str, image_url: str, page_title: str, match_type: str, score: float):
            if not page_url or page_url in seen_urls:
                return
            seen_urls.add(page_url)
            results.append({
                "page_url": page_url,
                "page_title": (page_title or "")[:512],
                "image_url": image_url or "",
                "domain": _extract_domain(page_url)[:255],
                "match_type": match_type,
                "similarity_score": score,
            })

        for page in payload.get("pages_with_matching_images", [])[:5]:
            _append_match(
                page_url=page.get("url", ""),
                image_url=page.get("image_url", ""),
                page_title=page.get("page_title", ""),
                match_type="EXACT",
                score=0.95,
            )

        if not results:
            for img in payload.get("full_matching_images", [])[:5]:
                url = img.get("url", "")
                _append_match(
                    page_url=url,
                    image_url=url,
                    page_title="",
                    match_type="EXACT",
                    score=1.0,
                )

        for img in payload.get("partial_matching_images", [])[:5]:
            url = img.get("url", "")
            _append_match(
                page_url=url,
                image_url=url,
                page_title="",
                match_type="PARTIAL",
                score=0.85,
            )

        for img in payload.get("visually_similar_images", [])[:5]:
            url = img.get("url", "")
            _append_match(
                page_url=url,
                image_url=url,
                page_title="",
                match_type="SIMILAR",
                score=0.75,
            )

        return results

    @staticmethod
    def query_fact_check_tools(query_text: str) -> dict:
        api_key = (
            getattr(settings, "FACT_CHECK_API_KEY", None)
            or os.environ.get("FACT_CHECK_API_KEY")
        )

        if not query_text or not query_text.strip():
            return {"status": "not_searched", "references": []}

        clean_query = _sanitize_search_query(query_text)
        
        if not clean_query:
            return {"status": "not_searched", "references": []}
        
        if not api_key:
            logger.warning("Fact-check lookup unavailable: API key is not configured.")
            return {"status": "unavailable", "references": []}

        url = "https://factchecktools.googleapis.com/v1alpha1/claims:search"
        params = {
            "query": clean_query,
            "key": api_key,
            "pageSize": 5,
        }

        retry_delays = (1, 2, 4)
        retryable_statuses = {429, 500, 502, 503, 504}

        for attempt in range(len(retry_delays) + 1):
            try:
                response = requests.get(url, params=params, timeout=10)
            except requests.RequestException as exc:
                if attempt < len(retry_delays):
                    logger.warning(
                        "Fact-check request failed; retrying (%s).",
                        type(exc).__name__,
                    )
                    time.sleep(retry_delays[attempt])
                    continue
                logger.warning(
                    "Fact-check lookup failed after retries (%s).",
                    type(exc).__name__,
                )
                return {"status": "unavailable", "references": []}

            if response.status_code in retryable_statuses:
                if attempt < len(retry_delays):
                    logger.warning(
                        "Google Fact Check API returned HTTP %s; retrying.",
                        response.status_code,
                    )
                    time.sleep(retry_delays[attempt])
                    continue
                logger.warning(
                    "Google Fact Check API still returned HTTP %s after retries.",
                    response.status_code,
                )
                return {"status": "unavailable", "references": []}

            if response.status_code != 200:
                # Don't log the request URL: it contains the API key.
                logger.warning(
                    "Google Fact Check API returned HTTP %s.",
                    response.status_code,
                )
                return {"status": "unavailable", "references": []}

            try:
                data = response.json()
            except (ValueError, TypeError):
                logger.warning("Google Fact Check API returned invalid JSON.")
                return {"status": "unavailable", "references": []}

            references = []
            for claim in data.get("claims", []):
                for review in claim.get("claimReview", []) or []:
                    publisher_url = review.get("url", "")
                    if not publisher_url.startswith(("https://", "http://")):
                        continue

                    references.append({
                        "claim_text": claim.get("text", ""),
                        "claimant": claim.get("claimant", ""),
                        "publisher_name": (
                            review.get("publisher", {}).get("name", "Unknown")
                        ),
                        "publisher_url": publisher_url,
                        "rating": review.get("textualRating", "Unrated"),
                        "review_date": _parse_review_date(review.get("reviewDate")),
                    })

            return {
                "status": "found" if references else "no_results",
                "references": references[:5],
            }

        return {"status": "unavailable", "references": []}
