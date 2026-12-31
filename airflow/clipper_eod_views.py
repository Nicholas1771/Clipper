from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from datetime import datetime, time, timedelta, timezone
import logging
from zoneinfo import ZoneInfo

from clipper_state import connect_state_db
from common.settings import load_settings
from common.credential_crypto import decrypt_token
from clippublisher.youtube_replay import (
    TransientInsightsError,
    UnavailableInsightsError,
    fetch_instagram_views,
)

logger = logging.getLogger(__name__)
REPORT_TZ = ZoneInfo("America/New_York")


@dataclass(frozen=True)
class Post:
    account: str
    run_id: str
    post_id: str
    post_url: str
    clip_id: str
    creator: str
    published_at: datetime
    views: int | None = None
    checked_at: datetime | None = None


def discover_posts(published: list[Post], cutoff: datetime) -> dict[str, Post]:
    """This month's posts to check: those published in the last three days and those already tracked."""
    local = cutoff.astimezone(REPORT_TZ)
    month_start = datetime.combine(local.date().replace(day=1), time.min, REPORT_TZ)
    lookback = cutoff.astimezone(timezone.utc) - timedelta(days=3)
    earliest = max(month_start.astimezone(timezone.utc), lookback)
    found: dict[str, Post] = {}

    for post in published:
        if not post.post_id or post.published_at is None:
            continue
        posted = post.published_at.astimezone(timezone.utc)
        if posted < month_start or posted > cutoff.astimezone(timezone.utc):
            continue
        if post.views is None and posted < earliest:
            continue
        found[post.run_id] = post
    return found


def load_posts(accounts: list[str], cutoff: datetime) -> tuple[dict[str, Post], dict[str, str]]:
    month_start = cutoff.astimezone(REPORT_TZ).date().replace(day=1)
    connection = connect_state_db()
    try:
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT account_id, run_id, post_id, post_url, source_clip_id, creator_name, published_at, "
                "post_view_count, post_views_checked_at FROM clipper.clip "
                "WHERE account_id = ANY(%s) AND stage = 'published' AND platform = 'instagram' "
                "AND published_at >= %s",
                (accounts, datetime.combine(month_start, time.min, REPORT_TZ)),
            )
            published = [
                Post(account, run_id, post_id or "", post_url or "", clip_id or run_id, creator or "",
                     published_at, views, checked_at)
                for account, run_id, post_id, post_url, clip_id, creator, published_at, views, checked_at
                in cursor.fetchall()
            ]
            cursor.execute(
                "SELECT account_id, instagram_access_token FROM clipper.account WHERE account_id = ANY(%s)",
                (accounts,),
            )
            tokens = {
                account: decrypt_token(account, "instagram_access_token", token).strip()
                for account, token in cursor.fetchall() if token
            }
    finally:
        connection.close()
    return discover_posts(published, cutoff), tokens


def save_posts(posts: list[Post]) -> None:
    if not posts:
        return
    connection = connect_state_db()
    try:
        with connection, connection.cursor() as cursor:
            for post in posts:
                cursor.execute(
                    "UPDATE clipper.clip SET post_view_count = %s, post_views_checked_at = %s, updated_at = now() "
                    "WHERE run_id = %s AND (post_views_checked_at IS NULL OR post_views_checked_at <= %s)",
                    (post.views, post.checked_at, post.run_id, post.checked_at),
                )
    finally:
        connection.close()


def build_top_posts(accounts: list[str], cutoff: datetime) -> list[str]:
    if not accounts:
        return []
    settings = load_settings()
    threshold = settings["post_view_threshold"]
    heading = f"Top Instagram posts this month (>{threshold:,} views)"
    posts, tokens = load_posts(accounts, cutoff)
    if not posts:
        return ["", heading, "No qualifying posts found."]
    version = settings["instagram_insights_api_version"]

    counts: dict[str, int] = {}
    failed: set[str] = set()

    def instagram(post: Post) -> tuple[str, int | None]:
        token = tokens.get(post.account, "")
        if not token:
            logger.warning("Instagram views unavailable for %s: no saved token.", post.account)
            return post.run_id, None
        try:
            return post.run_id, fetch_instagram_views(post.post_id, token, version, timeout=(5, 10))
        except (TransientInsightsError, UnavailableInsightsError) as error:
            logger.warning("Instagram views unavailable for %s/%s (%s).", post.account, post.post_id, type(error).__name__)
            return post.run_id, None

    with ThreadPoolExecutor(max_workers=8) as pool:
        for run_id, views in pool.map(instagram, posts.values()):
            if views is None:
                failed.add(run_id)
            else:
                counts[run_id] = views

    checked_at = datetime.now(timezone.utc)
    updated = [
        replace(post, views=counts[post.run_id], checked_at=checked_at)
        for post in posts.values()
        if post.run_id in counts and (post.views is not None or counts[post.run_id] > threshold)
    ]
    save_posts(updated)
    ranked = {post.run_id: post for post in updated}
    ranked.update({run_id: posts[run_id] for run_id in failed if posts[run_id].views is not None})
    lines = ["", heading]
    for index, post in enumerate(sorted(ranked.values(), key=lambda p: (-(p.views or 0), p.account, p.post_id)), 1):
        creator = f", {post.creator}" if post.creator else ""
        stale = (f" [last checked {post.checked_at.astimezone(REPORT_TZ):%Y-%m-%d %H:%M %Z}]"
                 if post.run_id in failed and post.checked_at else "")
        link = post.post_url or f"Instagram ID {post.post_id}"
        lines.append(f"{index}. Instagram | {post.views:,} views{stale} | {post.clip_id} ({post.account}{creator}) | {link}")
    if not ranked:
        lines.append("No qualifying posts found." if not failed else "No qualifying posts confirmed.")
    if failed:
        lines.append(f"View counts unavailable for {len(failed)} Instagram post(s); discovery or ranking may be incomplete.")
    return lines
