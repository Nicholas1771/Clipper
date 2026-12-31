from __future__ import annotations

from datetime import date
import json
import re
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from psycopg2.extras import Json

from clipdashboard import data

ACCOUNT_FIELDS = (
    "account_id", "instagram_account_name", "youtube_account_name", "status",
    "source_youtube_from_instagram_ranked", "instagram_user_id", "instagram_caption_file",
    "instagram_cover_image", "caption_prefix", "youtube_privacy_status", "youtube_category_id",
    "timezone", "instagram_start_hour", "instagram_end_hour", "youtube_start_hour",
    "youtube_end_hour", "min_gap_minutes", "queue_dir", "s3_key_prefix", "platform_start_date",
)
CREATOR_FIELDS = (
    "account_id", "creator_id", "streamer_name", "streamer_hashtag", "instagram_posts_per_day",
    "youtube_posts_per_day", "source_hashtags", "keyword_filter", "lookback_hours",
    "minimum_view_count", "download_video_files", "authorized_download_profiles",
    "require_source_kick_branding", "kick_branding_path",
)
ACCOUNT_REQUIRED = (
    "account_id", "status", "source_youtube_from_instagram_ranked", "youtube_privacy_status",
    "youtube_category_id", "timezone", "instagram_start_hour", "instagram_end_hour",
    "youtube_start_hour", "youtube_end_hour", "min_gap_minutes",
)
CREATOR_REQUIRED = (
    "account_id", "creator_id", "streamer_name", "streamer_hashtag", "instagram_posts_per_day",
    "youtube_posts_per_day", "source_hashtags", "lookback_hours", "minimum_view_count",
    "download_video_files", "require_source_kick_branding",
)
IDENTIFIER = re.compile(r"[a-z0-9][a-z0-9_-]{0,47}\Z")
STATUSES = ("pending", "deploying", "active", "paused", "disabled", "failed")

SCHEMA = {
    "account": {
        "account_id": "identifier",
        "instagram_account_name": "text?",
        "youtube_account_name": "text?",
        "status": {"type": "choice", "choices": list(STATUSES)},
        "source_youtube_from_instagram_ranked": "boolean",
        "instagram_user_id": "text?",
        "instagram_caption_file": "text?",
        "instagram_cover_image": "text?",
        "caption_prefix": "text?",
        "youtube_privacy_status": {"type": "choice", "choices": ["public", "private", "unlisted"]},
        "youtube_category_id": "text",
        "timezone": "timezone",
        "instagram_start_hour": "integer",
        "instagram_end_hour": "integer",
        "youtube_start_hour": "integer",
        "youtube_end_hour": "integer",
        "min_gap_minutes": "integer",
        "queue_dir": "text?",
        "s3_key_prefix": "text?",
        "platform_start_date": "date?",
    },
    "creator": {
        "account_id": "identifier",
        "creator_id": "identifier",
        "streamer_name": "text",
        "streamer_hashtag": "text",
        "instagram_posts_per_day": "integer",
        "youtube_posts_per_day": "number",
        "source_hashtags": "text[]",
        "keyword_filter": "text?",
        "lookback_hours": "integer",
        "minimum_view_count": "integer",
        "download_video_files": "boolean",
        "authorized_download_profiles": "text[]",
        "require_source_kick_branding": "boolean",
        "kick_branding_path": "text?",
    },
}


def _required(payload: Any, fields: tuple[str, ...], label: str) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise ValueError(f"{label} must be an object.")
    unknown = set(payload) - set(fields)
    if unknown:
        raise ValueError(f"Unsupported {label} fields: {', '.join(sorted(unknown))}.")
    return payload


def _identifier(value: Any, field: str) -> str:
    if not isinstance(value, str) or not IDENTIFIER.fullmatch(value):
        raise ValueError(f"{field} must use lowercase letters, digits, underscores, or hyphens.")
    return value


def _integer(value: Any, field: str, low: int, high: int) -> int:
    if isinstance(value, bool):
        raise ValueError(f"{field} must be an integer.")
    try:
        result = int(value)
    except (TypeError, ValueError) as error:
        raise ValueError(f"{field} must be an integer.") from error
    if result != value and str(result) != str(value):
        raise ValueError(f"{field} must be an integer.")
    if not low <= result <= high:
        raise ValueError(f"{field} must be from {low} to {high}.")
    return result


def _number(value: Any, field: str, low: float, high: float) -> float:
    if isinstance(value, bool):
        raise ValueError(f"{field} must be a number.")
    try:
        result = float(value)
    except (TypeError, ValueError) as error:
        raise ValueError(f"{field} must be a number.") from error
    if result < low or result > high:
        raise ValueError(f"{field} must be from {low} to {high}.")
    return result


def _boolean(value: Any, field: str) -> bool:
    if not isinstance(value, bool):
        raise ValueError(f"{field} must be true or false.")
    return value


def _text(value: Any, field: str, nullable: bool = False) -> str | None:
    if value in (None, "") and nullable:
        return None
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field} must be nonempty text.")
    return value.strip()


def _array(value: Any, field: str) -> list[str]:
    if not isinstance(value, list) or any(not isinstance(item, str) or not item.strip() for item in value):
        raise ValueError(f"{field} must be a list of nonempty strings.")
    return [item.strip() for item in value]


def account_payload(payload: Any) -> dict[str, Any]:
    payload = _required(payload, ACCOUNT_FIELDS, "account")
    missing = set(ACCOUNT_REQUIRED) - set(payload)
    if missing:
        raise ValueError(f"Missing account fields: {', '.join(sorted(missing))}.")
    normalized = {field: payload.get(field) for field in ACCOUNT_FIELDS}
    normalized["account_id"] = _identifier(normalized["account_id"], "account_id")
    for field in ("instagram_account_name", "youtube_account_name", "instagram_user_id",
                  "instagram_caption_file", "instagram_cover_image", "caption_prefix",
                  "queue_dir", "s3_key_prefix"):
        normalized[field] = _text(normalized[field], field, True)
    normalized["status"] = _text(normalized["status"], "status")
    if normalized["status"] not in STATUSES:
        raise ValueError("status is invalid.")
    normalized["source_youtube_from_instagram_ranked"] = _boolean(
        normalized["source_youtube_from_instagram_ranked"], "source_youtube_from_instagram_ranked",
    )
    privacy = _text(normalized["youtube_privacy_status"], "youtube_privacy_status")
    if privacy not in ("public", "private", "unlisted"):
        raise ValueError("youtube_privacy_status is invalid.")
    normalized["youtube_privacy_status"] = privacy
    normalized["youtube_category_id"] = _text(normalized["youtube_category_id"], "youtube_category_id")
    normalized["timezone"] = _text(normalized["timezone"], "timezone")
    try:
        ZoneInfo(normalized["timezone"])
    except ZoneInfoNotFoundError as error:
        raise ValueError("timezone is not an IANA timezone.") from error
    for field in ("instagram_start_hour", "instagram_end_hour", "youtube_start_hour", "youtube_end_hour"):
        normalized[field] = _integer(normalized[field], field, 0, 24)
    normalized["min_gap_minutes"] = _integer(normalized["min_gap_minutes"], "min_gap_minutes", 1, 1440)
    if normalized["instagram_start_hour"] >= normalized["instagram_end_hour"]:
        raise ValueError("Instagram end hour must be later than its start hour.")
    if normalized["youtube_start_hour"] >= normalized["youtube_end_hour"]:
        raise ValueError("YouTube end hour must be later than its start hour.")
    if normalized["instagram_account_name"] and not normalized["instagram_user_id"]:
        raise ValueError("instagram_user_id is required for an Instagram account.")
    start = normalized["platform_start_date"]
    if start in (None, ""):
        normalized["platform_start_date"] = None
    elif isinstance(start, str):
        try:
            normalized["platform_start_date"] = date.fromisoformat(start)
        except ValueError as error:
            raise ValueError("platform_start_date must be YYYY-MM-DD.") from error
    elif not isinstance(start, date):
        raise ValueError("platform_start_date must be YYYY-MM-DD.")
    return normalized


def creator_payload(payload: Any) -> dict[str, Any]:
    payload = _required(payload, CREATOR_FIELDS, "creator")
    missing = set(CREATOR_REQUIRED) - set(payload)
    if missing:
        raise ValueError(f"Missing creator fields: {', '.join(sorted(missing))}.")
    normalized = {field: payload.get(field) for field in CREATOR_FIELDS}
    normalized["account_id"] = _identifier(normalized["account_id"], "account_id")
    normalized["creator_id"] = _identifier(normalized["creator_id"], "creator_id")
    normalized["streamer_name"] = _text(normalized["streamer_name"], "streamer_name")
    normalized["streamer_hashtag"] = _text(normalized["streamer_hashtag"], "streamer_hashtag")
    normalized["instagram_posts_per_day"] = _integer(
        normalized["instagram_posts_per_day"], "instagram_posts_per_day", 0, 100,
    )
    normalized["youtube_posts_per_day"] = _number(
        normalized["youtube_posts_per_day"], "youtube_posts_per_day", 0, 100,
    )
    normalized["source_hashtags"] = _array(normalized["source_hashtags"], "source_hashtags")
    if not normalized["source_hashtags"]:
        raise ValueError("source_hashtags cannot be empty.")
    normalized["keyword_filter"] = _text(normalized["keyword_filter"], "keyword_filter", True)
    normalized["lookback_hours"] = _integer(normalized["lookback_hours"], "lookback_hours", 1, 8760)
    normalized["minimum_view_count"] = _integer(
        normalized["minimum_view_count"], "minimum_view_count", 0, 2**31 - 1,
    )
    normalized["download_video_files"] = _boolean(
        normalized["download_video_files"], "download_video_files",
    )
    normalized["authorized_download_profiles"] = _array(
        normalized.get("authorized_download_profiles") or [], "authorized_download_profiles",
    )
    normalized["require_source_kick_branding"] = _boolean(
        normalized["require_source_kick_branding"], "require_source_kick_branding",
    )
    normalized["kick_branding_path"] = _text(normalized["kick_branding_path"], "kick_branding_path", True)
    return normalized


def _audit(cursor: Any, username: str, action: str, before: Any, after: dict[str, Any]) -> None:
    dumps = lambda value: json.dumps(value, default=lambda item: item.isoformat())
    cursor.execute(
        "INSERT INTO clipper.admin_audit "
        "(admin_name, action, account_id, creator_id, platform, before_value, after_value) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s)",
        (
            username, action, after.get("account_id"), after.get("creator_id"), after.get("platform"),
            Json(before, dumps=dumps) if before is not None else None, Json(after, dumps=dumps),
        ),
    )


def config(cursor: Any) -> dict[str, Any]:
    accounts = data.rows(
        cursor, f"SELECT {', '.join(ACCOUNT_FIELDS)} FROM clipper.account ORDER BY account_id",
    )
    creators = data.rows(
        cursor, f"SELECT {', '.join(CREATOR_FIELDS)} FROM clipper.account_creator ORDER BY account_id, creator_id",
    )
    flows = data.rows(
        cursor, "SELECT account_id, creator_id, platform, enabled, start_date, updated_at "
        "FROM clipper.account_creator_flow ORDER BY account_id, creator_id, platform",
    )
    return {"accounts": accounts, "creators": creators, "flows": flows, "schema": SCHEMA}


def save_account(cursor: Any, username: str, payload: Any) -> dict[str, Any]:
    item = account_payload(payload)
    cursor.execute("SELECT row_to_json(a) FROM clipper.account a WHERE account_id = %s", (item["account_id"],))
    before_row = cursor.fetchone()
    before = before_row[0] if before_row else None
    columns = ", ".join(ACCOUNT_FIELDS)
    placeholders = ", ".join(["%s"] * len(ACCOUNT_FIELDS))
    assignments = ", ".join(f"{field} = EXCLUDED.{field}" for field in ACCOUNT_FIELDS if field != "account_id")
    cursor.execute(
        f"INSERT INTO clipper.account ({columns}) VALUES ({placeholders}) "
        f"ON CONFLICT (account_id) DO UPDATE SET {assignments}",
        tuple(item[field] for field in ACCOUNT_FIELDS),
    )
    cursor.execute(
        f"SELECT {', '.join(ACCOUNT_FIELDS)} FROM clipper.account WHERE account_id = %s",
        (item["account_id"],),
    )
    row = cursor.fetchone()
    after = dict(zip(ACCOUNT_FIELDS, row))
    _audit(cursor, username, "save_account", before, after)
    return after


def save_creator(cursor: Any, username: str, payload: Any) -> dict[str, Any]:
    item = creator_payload(payload)
    cursor.execute(
        "SELECT row_to_json(c) FROM clipper.account_creator c "
        "WHERE account_id = %s AND creator_id = %s",
        (item["account_id"], item["creator_id"]),
    )
    before_row = cursor.fetchone()
    before = before_row[0] if before_row else None
    columns = ", ".join(CREATOR_FIELDS)
    placeholders = ", ".join(["%s"] * len(CREATOR_FIELDS))
    assignments = ", ".join(
        f"{field} = EXCLUDED.{field}" for field in CREATOR_FIELDS if field not in ("account_id", "creator_id")
    )
    cursor.execute(
        f"INSERT INTO clipper.account_creator ({columns}) VALUES ({placeholders}) "
        f"ON CONFLICT (account_id, creator_id) DO UPDATE SET {assignments}",
        tuple(item[field] for field in CREATOR_FIELDS),
    )
    if before is None:
        for platform, enabled in (
            ("instagram", item["instagram_posts_per_day"] > 0),
            ("youtube", item["youtube_posts_per_day"] > 0),
        ):
            cursor.execute(
                "INSERT INTO clipper.account_creator_flow "
                "(account_id, creator_id, platform, enabled) VALUES (%s, %s, %s, %s) "
                "ON CONFLICT (account_id, creator_id, platform) DO NOTHING",
                (item["account_id"], item["creator_id"], platform, enabled),
            )
    cursor.execute(
        f"SELECT {', '.join(CREATOR_FIELDS)} FROM clipper.account_creator "
        "WHERE account_id = %s AND creator_id = %s",
        (item["account_id"], item["creator_id"]),
    )
    after = dict(zip(CREATOR_FIELDS, cursor.fetchone()))
    _audit(cursor, username, "save_creator", before, after)
    return after


def save_flow(cursor: Any, username: str, payload: Any) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise ValueError("flow must be an object.")
    unknown = set(payload) - {"account_id", "creator_id", "platform", "enabled", "start_date"}
    if unknown:
        raise ValueError(f"Unsupported flow fields: {', '.join(sorted(unknown))}.")
    account = _identifier(payload.get("account_id"), "account_id")
    creator = _identifier(payload.get("creator_id"), "creator_id")
    platform = _text(payload.get("platform"), "platform")
    if platform not in ("instagram", "youtube"):
        raise ValueError("platform must be instagram or youtube.")
    enabled = _boolean(payload.get("enabled"), "enabled")
    start = payload.get("start_date")
    if start in (None, ""):
        start = None
    elif isinstance(start, str):
        try:
            start = date.fromisoformat(start)
        except ValueError as error:
            raise ValueError("start_date must be YYYY-MM-DD.") from error
    elif not isinstance(start, date):
        raise ValueError("start_date must be YYYY-MM-DD.")
    cursor.execute(
        "SELECT row_to_json(f) FROM clipper.account_creator_flow f "
        "WHERE account_id = %s AND creator_id = %s AND platform = %s",
        (account, creator, platform),
    )
    before_row = cursor.fetchone()
    before = before_row[0] if before_row else None
    if not enabled:
        cursor.execute(
            "SELECT run_id FROM clipper.run WHERE account_id = %s AND creator_id = %s AND platform = %s "
            "AND stage IN ('source', 'ai', 'editor', 'publisher', 'publishing') LIMIT 1",
            (account, creator, platform),
        )
        active = cursor.fetchone()
        if active:
            raise ValueError(f"Cannot disable the flow while {active[0]} is active.")
    cursor.execute(
        "INSERT INTO clipper.account_creator_flow "
        "(account_id, creator_id, platform, enabled, start_date, updated_at) "
        "VALUES (%s, %s, %s, %s, %s, now()) "
        "ON CONFLICT (account_id, creator_id, platform) DO UPDATE "
        "SET enabled = EXCLUDED.enabled, start_date = EXCLUDED.start_date, updated_at = now()",
        (account, creator, platform, enabled, start),
    )
    if not enabled:
        cursor.execute(
            "UPDATE clipper.clip SET stage = 'skipped', error = %s, updated_at = now() "
            "WHERE account_id = %s AND creator_id = %s AND platform = %s "
            "AND stage IN ('pending', 'queued') AND execution_owner IS NULL",
            ("Flow disabled in the Clipper admin UI.", account, creator, platform),
        )
    cursor.execute(
        "SELECT account_id, creator_id, platform, enabled, start_date, updated_at "
        "FROM clipper.account_creator_flow "
        "WHERE account_id = %s AND creator_id = %s AND platform = %s",
        (account, creator, platform),
    )
    after = dict(zip(("account_id", "creator_id", "platform", "enabled", "start_date", "updated_at"),
                     cursor.fetchone()))
    _audit(cursor, username, "save_flow", before, after)
    return after
