from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from datetime import datetime, time, timedelta, timezone
import logging
from zoneinfo import ZoneInfo

from clipper_state import connect_state_db
from common.settings import load_settings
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
    platform: str
    media_id: str
    clip_id: str
    creator: str
    published_at: datetime
    views: int | None = None
    checked_at: datetime | None = None

    @property
    def key(self) -> tuple[str, str, str]:
        return self.account, self.platform, self.media_id


def discover_posts(published: list, cutoff: datetime) -> dict[tuple[str, str, str], Post]:
    local = cutoff.astimezone(REPORT_TZ)
    month_start = datetime.combine(local.date().replace(day=1), time.min, REPORT_TZ)
    lookback = cutoff.astimezone(timezone.utc) - timedelta(days=3)
    earliest = max(month_start.astimezone(timezone.utc), lookback)
    found: dict[tuple[str, str, str], Post] = {}

    for account, run_id, media_id, clip_id, creator, published_at in published:
        if not media_id or published_at is None:
            continue
        if not earliest <= published_at.astimezone(timezone.utc) <= cutoff.astimezone(timezone.utc):
            continue
        post = Post(account, "instagram", media_id, clip_id or run_id, creator or "", published_at)
        found[post.key] = post
    return found


def load_posts(accounts: list[str], cutoff: datetime) -> tuple[dict[tuple[str, str, str], Post], dict[str, str]]:
    month_start = cutoff.astimezone(REPORT_TZ).date().replace(day=1)
    connection = connect_state_db()
    try:
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT account_id, run_id, media_id, clip_id, creator_name, published_at FROM clipper.clip_runs "
                "WHERE account_id = ANY(%s) AND stage = 'published' AND platforms = '[\"instagram\"]'::jsonb "
                "AND published_at >= %s",
                (accounts, datetime.combine(month_start, time.min, REPORT_TZ)),
            )
            published = cursor.fetchall()
            cursor.execute(
                "SELECT account_id, platform, media_id, clip_id, creator_name, published_at, views, checked_at "
                "FROM clipper.eod_top_posts WHERE report_month = %s AND account_id = ANY(%s) AND platform = 'instagram'",
                (month_start, accounts),
            )
            tracked = [Post(*row) for row in cursor.fetchall()]
            cursor.execute(
                "SELECT account_id, instagram_access_token FROM clipper.credential_state WHERE account_id = ANY(%s)",
                (accounts,),
            )
            tokens = {account: (token or "").strip() for account, token in cursor.fetchall()}
    finally:
        connection.close()
    posts = discover_posts(published, cutoff)
    for post in tracked:
        posts[post.key] = post
    return posts, tokens


def save_posts(posts: list[Post], cutoff: datetime) -> None:
    if not posts:
        return
    month = cutoff.astimezone(REPORT_TZ).date().replace(day=1)
    connection = connect_state_db()
    try:
        with connection, connection.cursor() as cursor:
            for post in posts:
                cursor.execute(
                    "INSERT INTO clipper.eod_top_posts AS tracked "
                    "(report_month, account_id, platform, media_id, clip_id, creator_name, published_at, views, checked_at) "
                    "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s) "
                    "ON CONFLICT (report_month, account_id, platform, media_id) DO UPDATE "
                    "SET views = EXCLUDED.views, checked_at = EXCLUDED.checked_at "
                    "WHERE tracked.checked_at <= EXCLUDED.checked_at",
                    (month, post.account, post.platform, post.media_id, post.clip_id, post.creator,
                     post.published_at, post.views, post.checked_at),
                )
    finally:
        connection.close()


def build_top_posts(accounts: list[str], cutoff: datetime) -> list[str]:
    if not accounts:
        return []
    posts, tokens = load_posts(accounts, cutoff)
    if not posts:
        return ["", "Top Instagram posts this month (>1,000 views)", "No qualifying posts found."]
    version = load_settings()["instagram_insights_api_version"]

    counts: dict[tuple[str, str, str], int] = {}
    failed: set[tuple[str, str, str]] = set()

    def instagram(post: Post) -> tuple[tuple[str, str, str], int | None]:
        token = tokens.get(post.account, "")
        if not token:
            logger.warning("Instagram views unavailable for %s: no saved token.", post.account)
            return post.key, None
        try:
            return post.key, fetch_instagram_views(post.media_id, token, version, timeout=(5, 10))
        except (TransientInsightsError, UnavailableInsightsError) as error:
            logger.warning("Instagram views unavailable for %s/%s (%s).", post.account, post.media_id, type(error).__name__)
            return post.key, None

    ig_posts = [post for post in posts.values() if post.platform == "instagram"]
    with ThreadPoolExecutor(max_workers=8) as pool:
        for key, views in pool.map(instagram, ig_posts):
            if views is None:
                failed.add(key)
            else:
                counts[key] = views

    checked_at = datetime.now(timezone.utc)
    updated = [
        replace(post, views=counts[post.key], checked_at=checked_at)
        for post in posts.values()
        if post.key in counts and (post.views is not None or counts[post.key] > 1000)
    ]
    save_posts(updated, cutoff)
    ranked = {post.key: post for post in updated}
    ranked.update({key: posts[key] for key in failed if posts[key].views is not None})
    lines = ["", "Top Instagram posts this month (>1,000 views)"]
    for index, post in enumerate(sorted(ranked.values(), key=lambda p: (-(p.views or 0), p.account, p.platform, p.media_id)), 1):
        creator = f", {post.creator}" if post.creator else ""
        stale = f" [last checked {post.checked_at.astimezone(REPORT_TZ):%Y-%m-%d %H:%M %Z}]" if post.key in failed and post.checked_at else ""
        lines.append(f"{index}. Instagram | {post.views:,} views{stale} | {post.clip_id} ({post.account}{creator}) | Instagram ID {post.media_id}")
    if not ranked:
        lines.append("No qualifying posts found." if not failed else "No qualifying posts confirmed.")
    if failed:
        lines.append(f"View counts unavailable for {len(failed)} Instagram post(s); discovery or ranking may be incomplete.")
    return lines
