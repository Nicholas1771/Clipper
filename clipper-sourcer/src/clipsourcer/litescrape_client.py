from __future__ import annotations

from datetime import datetime, timezone
import logging
import random
import time
from typing import Any

import requests

from clipsourcer.config import AppConfig
from common.reporting import record_search_usage


API_URL = "https://api.litescrape.com/api/tiktok/search-hashtag"
PAGE_SIZE = 30
# Hashtag feeds ended after 5-6 pages when probed; this only bounds a runaway cursor.
MAX_PAGES = 10
ATTEMPTS = 5
RETRY_STATUSES = {429, 500, 502, 503, 504}
logger = logging.getLogger(__name__)


def normalize_item(item: dict[str, Any]) -> dict[str, Any] | None:
    author = item.get("author") or {}
    handle = str(author.get("uniqueId") or "")
    clip_id = str(item.get("id") or "")
    if not handle or not clip_id or not item.get("createTime"):
        return None
    stats = item.get("stats") or {}
    return {
        "id": clip_id,
        "webVideoUrl": f"https://www.tiktok.com/@{handle}/video/{clip_id}",
        "text": item.get("desc") or "",
        "createTimeISO": datetime.fromtimestamp(int(item["createTime"]), timezone.utc).isoformat(),
        "authorMeta": {"name": handle, "nickName": author.get("nickname") or ""},
        "hashtags": [{"name": tag.get("title") or ""} for tag in item.get("challenges") or []],
        "videoMeta": {"duration": (item.get("video") or {}).get("duration") or 0},
        "playCount": stats.get("playCount") or 0,
        "diggCount": stats.get("diggCount") or 0,
        "shareCount": stats.get("shareCount") or 0,
        "commentCount": stats.get("commentCount") or 0,
        "collectCount": stats.get("collectCount") or 0,
    }


def _fetch_page(api_key: str, hashtag: str, cursor: str) -> dict[str, Any]:
    for attempt in range(1, ATTEMPTS + 1):
        delay = 2.0 ** attempt
        try:
            response = requests.get(
                API_URL,
                headers={"Authorization": f"Bearer {api_key}"},
                params={"hashtag": hashtag, "count": PAGE_SIZE, "cursor": cursor, "timeout": 50},
                timeout=(10, 60),
            )
        except (requests.ConnectionError, requests.Timeout) as error:
            failure: Exception = error
        else:
            if response.status_code == 402:
                raise requests.HTTPError("Litescrape is out of credits (HTTP 402).", response=response)
            if response.status_code not in RETRY_STATUSES:
                response.raise_for_status()
                body = response.json()
                if not isinstance(body, dict) or not isinstance(body.get("items"), list):
                    raise ValueError("Litescrape response did not contain an item list.")
                return body
            failure = requests.HTTPError(f"Litescrape returned HTTP {response.status_code}.", response=response)
            retry_after = response.headers.get("Retry-After", "")
            if retry_after.isdigit():
                delay = min(float(retry_after), 30.0)
        if attempt == ATTEMPTS:
            raise failure
        logger.warning("Litescrape attempt %s/%s failed (%s); retrying.", attempt, ATTEMPTS, failure)
        time.sleep(delay + random.random())
    raise AssertionError("unreachable")


def fetch_tiktok_items(config: AppConfig) -> list[dict[str, Any]]:
    """Read each hashtag feed in source_hashtag (comma-separated) from page one; no cursor is kept between runs."""
    hashtags = [tag.strip().lstrip("#") for tag in config.source_hashtag.split(",") if tag.strip()]
    items: dict[str, dict[str, Any]] = {}
    total_pages = 0
    failure: Exception | None = None
    try:
        for hashtag in hashtags:
            cursor = "0"
            for page_number in range(1, MAX_PAGES + 1):
                try:
                    body = _fetch_page(config.litescrape_api_key, hashtag, cursor)
                except (requests.RequestException, ValueError) as error:
                    failure = error
                    logger.warning("Litescrape #%s page %s failed: %s", hashtag, page_number, error)
                    break
                total_pages += 1
                for raw in body["items"]:
                    item = normalize_item(raw) if isinstance(raw, dict) else None
                    if item:
                        items.setdefault(item["id"], item)
                next_cursor = str(body.get("cursor") or "")
                if not body.get("has_more") or not next_cursor or next_cursor == cursor:
                    break
                cursor = next_cursor
    finally:
        # Only successful pages are billed.
        record_search_usage(config.output_dir, total_pages)
    if failure and not total_pages:
        raise failure
    logger.info("Litescrape returned %s clip(s) for %s from %s page(s).",
                len(items), ", ".join(f"#{tag}" for tag in hashtags), total_pages)
    return list(items.values())
