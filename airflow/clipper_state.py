from __future__ import annotations

import math
import hashlib
from pathlib import Path
import re
import subprocess
from typing import Any
from datetime import date, datetime, timedelta, timezone
import uuid

# Late starts are allowed because one worker processes every account's runs in turn.
SLOT_GRACE = timedelta(minutes=45)

ACCOUNT_ID_PATTERN = re.compile(r"[a-z0-9][a-z0-9_-]{0,47}\Z")
CREATOR_ID_PATTERN = re.compile(r"[a-z0-9][a-z0-9_-]{0,47}\Z")
ACCOUNT_NAME_PATTERN = re.compile(r"[A-Za-z0-9_.][A-Za-z0-9 _.-]{0,79}\Z")
OPTIONAL_TEXT_COLUMNS = ("instagram_user_id", "alert_email_to")
REQUIRED_CONFIG_KEYS = (
    "account_id",
    "instagram_account_name",
    "youtube_account_name",
    "creators",
)
# The configurable columns of clipper.account; status and timestamps are managed separately.
ACCOUNT_COLUMNS = (
    "account_id",
    "instagram_account_name",
    "youtube_account_name",
    *OPTIONAL_TEXT_COLUMNS,
    "owner_name",
    "enabled",
    "instagram_enabled",
    "youtube_enabled",
    "facebook_app_id",
    "youtube_client_id",
)
REQUIRED_CREATOR_KEYS = (
    "creator_id",
    "streamer_name",
    "streamer_hashtag",
    "source_hashtags",
    "require_source_kick_branding",
)
CREATOR_COLUMNS = (
    "creator_id",
    "streamer_name",
    "streamer_hashtag",
    "source_hashtags",
    "require_source_kick_branding",
    "keyword_filter",
    "kick_branding_path",
)
FLOW_COLUMNS = (
    "flow_name",
    "instagram_posts_per_day",
    "instagram_min_posts_per_day",
    "youtube_posts_per_day",
    "youtube_min_posts_per_day",
    "instagram_enabled",
    "youtube_enabled",
    "instagram_start_hour",
    "instagram_end_hour",
    "youtube_start_hour",
    "youtube_end_hour",
    "min_gap_minutes",
    "lookback_hours",
    "minimum_view_count",
    "youtube_source_mode",
    "youtube_source_days",
    "youtube_category_id",
    "instagram_caption_file",
    "instagram_cover_image",
    "alert_cc_emails",
    "caption_prefix",
    "generate_caption_ai",
    "enabled",
)
ACCOUNT_SELECT = (
    f"SELECT {', '.join('a.' + column for column in ACCOUNT_COLUMNS)}, "
    "(SELECT json_agg(row_to_json(c) ORDER BY c.flow_name) FROM (SELECT "
    f"{', '.join('cr.' + column for column in CREATOR_COLUMNS)}, "
    f"{', '.join('f.' + column for column in FLOW_COLUMNS)}, "
    "json_build_object("
    "'instagram', f.enabled AND f.instagram_enabled, "
    "'youtube', f.enabled AND f.youtube_enabled"
    ") AS flows "
    "FROM clipper.creator cr JOIN clipper.account_creator_flow f USING (creator_id) "
    "WHERE f.account_id = a.account_id) AS c) AS creators, a.status "
    "FROM clipper.account AS a"
)
# Provisioned accounts: they have DAGs and can be stopped and started.
PROVISIONED_STATUSES = ("active", "paused")


def is_platform_run(slot_key: str) -> bool:
    return slot_key.startswith(("instagram-", "youtube-", "platform-adhoc-"))


def _platform_worker_units_inactive(account_id: str, run_id: str) -> bool:
    digest = hashlib.sha256(run_id.encode()).hexdigest()[:16]
    for stage in ("source", "ai", "editor", "publisher"):
        unit = f"clipper-airflow-stage-{account_id}-{digest}-{stage}.service"
        result = subprocess.run(
            ["/usr/bin/systemctl", "show", unit, "--property=LoadState", "--property=ActiveState", "--no-pager"],
            capture_output=True, text=True, timeout=5, check=False,
        )
        values = dict(line.split("=", 1) for line in result.stdout.splitlines() if "=" in line)
        if result.returncode != 0 and values.get("LoadState") != "not-found":
            raise RuntimeError(f"Could not inspect worker unit {unit}.")
        if values.get("LoadState") not in {"loaded", "not-found"} or values.get("ActiveState") not in {"inactive", "failed"}:
            return False
    return True


def source_retry_is_safe(run_id: str, account_id: str, platform: str) -> bool:
    if not isinstance(run_id, str) or not re.fullmatch(r"[a-z0-9_-]{1,250}", run_id):
        raise ValueError("Invalid clip run identifier.")
    if not isinstance(account_id, str) or not ACCOUNT_ID_PATTERN.fullmatch(account_id):
        raise ValueError("Invalid account identifier.")
    if platform not in {"instagram", "youtube"}:
        raise ValueError("Invalid platform.")
    connection = connect_state_db()
    try:
        with connection:
            with connection.cursor() as cursor:
                lock_account_controls(cursor)
                cursor.execute(
                    "SELECT account_id, platform, slot_key, stage, execution_owner "
                    "FROM clipper.clip WHERE run_id=%s AND stage <> 'rejected' FOR UPDATE",
                    (run_id,),
                )
                row = cursor.fetchone()
                if row is None:
                    return False
                account, run_platform, slot_key, stage, owner = row
                if (
                    account != account_id
                    or run_platform != platform
                    or not is_platform_run(slot_key)
                    or stage != "queued"
                    or owner is not None
                ):
                    return False
                return _platform_worker_units_inactive(account_id, run_id)
    finally:
        connection.close()


def finalize_failed_platform_run(run_id: str, owner: str, *, dag_run_id: str | None = None) -> bool:
    if not isinstance(run_id, str) or not re.fullmatch(r"[a-z0-9_-]{1,250}", run_id):
        raise ValueError("Invalid clip run identifier.")
    if not isinstance(owner, str) or not re.fullmatch(r"[a-f0-9]{64}", owner):
        raise ValueError("Invalid pipeline execution owner.")
    from common.run_store import WORKING_STAGES

    connection = connect_state_db()
    try:
        with connection:
            with connection.cursor() as cursor:
                lock_account_controls(cursor)
                cursor.execute(
                    "SELECT account_id, slot_key, stage, execution_owner FROM clipper.clip "
                    "WHERE run_id=%s AND stage <> 'rejected' FOR UPDATE",
                    (run_id,),
                )
                row = cursor.fetchone()
                if row is None:
                    raise ValueError("Clip run does not exist.")
                account, slot_key, stage, existing_owner = row
                if not isinstance(account, str) or not ACCOUNT_ID_PATTERN.fullmatch(account):
                    raise RuntimeError("The pipeline run has an invalid account identifier.")
                if is_platform_run(slot_key) and stage == "queued" and existing_owner is None:
                    # Never claimed, so nothing ran. Release it or it blocks every later slot for the account.
                    if dag_run_id != run_id and not slot_key.startswith("platform-adhoc-"):
                        return False
                    cursor.execute(
                        "UPDATE clipper.clip SET stage='failed', error=%s, updated_at=now() "
                        "WHERE run_id=%s AND stage='queued' AND execution_owner IS NULL",
                        ("Airflow execution failed before the run was claimed.", run_id),
                    )
                    return cursor.rowcount == 1
                if not is_platform_run(slot_key) or existing_owner != owner or stage not in WORKING_STAGES:
                    return False
                if not _platform_worker_units_inactive(account, run_id):
                    raise RuntimeError("The pipeline worker is still active; its run was not changed.")
                cursor.execute(
                    "UPDATE clipper.clip SET stage=%s, error=%s, updated_at=now() "
                    "WHERE run_id=%s AND stage=%s AND execution_owner=%s",
                    ("publish_uncertain" if stage == "publishing" else "failed",
                     "Airflow execution failed after its worker stopped; inspect logs before recovery.",
                     run_id, stage, owner),
                )
                if cursor.rowcount != 1:
                    raise RuntimeError("The pipeline run changed while finalizing its failed execution.")
                return True
    finally:
        connection.close()


def _require_int(value: Any, name: str, minimum: int, maximum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not minimum <= value <= maximum:
        raise ValueError(f"{name} must be an integer from {minimum} to {maximum}.")
    return value


def _require_number(value: Any, name: str, minimum: float, maximum: float) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be a number from {minimum} to {maximum}.")
    result = float(value)
    if not math.isfinite(result) or not minimum <= result <= maximum:
        raise ValueError(f"{name} must be a finite number from {minimum} to {maximum}.")
    return result


def _require_text(value: Any, name: str) -> str:
    if not isinstance(value, str) or not value.strip() or any(char in value for char in "\r\n\0"):
        raise ValueError(f"{name} must be a non-empty, single-line string.")
    return value.strip()


def _require_identifier(value: Any, name: str) -> str:
    result = _require_text(value, name).lower()
    if not ACCOUNT_ID_PATTERN.fullmatch(result):
        raise ValueError(f"{name} must use lowercase letters, digits, underscores, or hyphens.")
    return result


def overlay_asset_path(repo_root: Path, relative: Path) -> Path:
    return (repo_root / relative).resolve()


def _optional_text(value: Any, name: str) -> str | None:
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    return _require_text(value, name)


def _require_bool(value: Any, name: str) -> bool:
    if not isinstance(value, bool):
        raise ValueError(f"{name} must be a boolean.")
    return value


def _require_list(value: Any, name: str) -> list[str]:
    if not isinstance(value, list):
        raise ValueError(f"{name} must be a list.")
    items = [_require_text(item, name) for item in value]
    if any("," in item for item in items):
        raise ValueError(f"{name} entries must not contain commas.")
    return items


def _require_branding_asset(value: str, name: str, repo_root: Path | None, require_assets: bool) -> None:
    overlay = Path(value)
    try:
        dashboard_asset = overlay.is_absolute() and Path("/var/lib/clipper-dashboard/assets") in (
            overlay.resolve().parents
        )
    except OSError:
        dashboard_asset = False
    if (not dashboard_asset and (overlay.is_absolute() or ".." in overlay.parts
                                 or overlay.parts[:3] != ("clipper-editor", "overlays", "kick"))):
        raise ValueError(f"{name} must be a repository-relative overlay path.")
    if require_assets and repo_root is not None:
        resolved_root = repo_root.resolve()
        overlay_path = overlay_asset_path(resolved_root, overlay)
        if not overlay_path.is_file() or (not dashboard_asset and resolved_root not in overlay_path.parents):
            raise ValueError(f"Overlay asset does not exist in an allowed asset directory: {overlay}.")


def youtube_selection_mode(config: dict[str, Any]) -> str:
    """instagram_top replays ranked Instagram clips; shared sources new ones, like Instagram."""
    ranked = (
        config["instagram_account_name"]
        and config["youtube_account_name"]
        and any(
            creator.get(
                "youtube_source_mode",
                "instagram_top" if config.get("source_youtube_from_instagram_ranked") else "shared",
            ) == "instagram_top"
            for creator in config["creators"]
        )
    )
    return "instagram_top" if ranked else "shared"


def effective_creators(config: dict[str, Any]) -> list[dict[str, Any]]:
    """Creators as they run: no quota for a platform without an account."""
    mode = youtube_selection_mode(config)
    result = []
    for creator in config["creators"]:
        flow_name = creator.get("flow_name") or f"{config['account_id']}-{creator['creator_id']}"
        source_mode = creator.get(
            "youtube_source_mode",
            "instagram_top" if config.get("source_youtube_from_instagram_ranked") else "shared",
        )
        flows = creator.get("flows") or {}
        instagram = (
            creator["instagram_posts_per_day"]
            if creator.get("enabled", True) and config.get("instagram_enabled", True)
            and config["instagram_account_name"] and flows.get("instagram", True) else 0
        )
        youtube = (
            creator["youtube_posts_per_day"]
            if creator.get("enabled", True) and config.get("youtube_enabled", True)
            and config["youtube_account_name"] and flows.get("youtube", True) else 0.0
        )
        if source_mode == "shared":
            # Fractions remain only when ranked sourcing fell back because there is no Instagram account.
            youtube = float(math.ceil(youtube))
        settings = {
            "STREAMER_NAME": creator["streamer_name"],
            "STREAMER_HASHTAG": creator["streamer_hashtag"],
            "SOURCE_HASHTAG": ",".join(creator["source_hashtags"]),
            "KEYWORD_FILTER": creator["keyword_filter"] or "",
            "LOOKBACK_HOURS": str(creator["lookback_hours"]),
            "MINIMUM_VIEW_COUNT": str(creator["minimum_view_count"]),
            "DOWNLOAD_VIDEO_FILES": "false",
            "AUTHORIZED_DOWNLOAD_PROFILES": "",
            "REQUIRE_SOURCE_KICK_BRANDING": "true" if creator["require_source_kick_branding"] else "false",
            "INSTAGRAM_START_HOUR": str(creator.get("instagram_start_hour", config.get("instagram_start_hour", 10))),
            "INSTAGRAM_END_HOUR": str(creator.get("instagram_end_hour", config.get("instagram_end_hour", 22))),
            "YOUTUBE_START_HOUR": str(creator.get("youtube_start_hour", config.get("youtube_start_hour", 8))),
            "YOUTUBE_END_HOUR": str(creator.get("youtube_end_hour", config.get("youtube_end_hour", 20))),
            "MIN_GAP_MINUTES": str(creator.get("min_gap_minutes", config.get("min_gap_minutes", 60))),
            "YOUTUBE_SOURCE_MODE": source_mode,
            "YOUTUBE_SOURCE_DAYS": str(creator.get("youtube_source_days", 7)),
            "YOUTUBE_CATEGORY_ID": creator.get("youtube_category_id", "24"),
            "INSTAGRAM_CAPTION_FILE": (
                "" if creator.get("generate_caption_ai", True)
                else creator.get("instagram_caption_file") or ""
            ),
            "INSTAGRAM_COVER_IMAGE": creator.get("instagram_cover_image") or "",
            "S3_KEY_PREFIX": f"{config['account_id']}/{flow_name}",
            "QUEUE_DIR": f"data/queue/{config['account_id']}/{flow_name}",
            "CAPTION_PREFIX": creator.get("caption_prefix") or "",
            "GENERATE_CAPTION_AI": "true" if creator.get("generate_caption_ai", True) else "false",
        }
        if creator["kick_branding_path"]:
            settings["OVERLAY_IMAGE_PATH"] = creator["kick_branding_path"]
        result.append({
            "id": creator["creator_id"],
            "flow_name": flow_name,
            "instagram_posts_per_day": instagram,
            "youtube_posts_per_day": youtube,
            "instagram_min_posts_per_day": creator.get("instagram_min_posts_per_day", 0),
            "youtube_min_posts_per_day": creator.get("youtube_min_posts_per_day", 0),
            "instagram_start_hour": creator.get("instagram_start_hour", config.get("instagram_start_hour", 10)),
            "instagram_end_hour": creator.get("instagram_end_hour", config.get("instagram_end_hour", 22)),
            "youtube_start_hour": creator.get("youtube_start_hour", config.get("youtube_start_hour", 8)),
            "youtube_end_hour": creator.get("youtube_end_hour", config.get("youtube_end_hour", 20)),
            "min_gap_minutes": creator.get("min_gap_minutes", config.get("min_gap_minutes", 60)),
            "youtube_source_mode": source_mode,
            "youtube_source_days": creator.get("youtube_source_days", 7),
            "settings": settings,
        })
    return result


def _validate_creator(
    item: Any, label: str, *, fractions_allowed: bool, repo_root: Path | None, require_assets: bool,
) -> dict[str, Any]:
    if not isinstance(item, dict):
        raise ValueError(f"{label} must be an object.")
    legacy = {"download_video_files", "authorized_download_profiles"}
    unknown = set(item) - {*CREATOR_COLUMNS, *FLOW_COLUMNS, "flows", *legacy}
    missing = {*REQUIRED_CREATOR_KEYS, *{
        "flow_name",
        "instagram_posts_per_day", "youtube_posts_per_day",
        "instagram_min_posts_per_day", "youtube_min_posts_per_day",
        "instagram_start_hour", "instagram_end_hour", "youtube_start_hour", "youtube_end_hour",
        "min_gap_minutes", "lookback_hours", "minimum_view_count",
    }} - set(item)
    if unknown:
        raise ValueError(f"Unsupported {label} keys: {', '.join(sorted(unknown))}.")
    if missing:
        raise ValueError(f"Missing {label} keys: {', '.join(sorted(missing))}.")
    creator_id = _require_text(item["creator_id"], f"{label}.creator_id").lower()
    if not CREATOR_ID_PATTERN.fullmatch(creator_id):
        raise ValueError(f"{label}.creator_id must use lowercase letters, digits, underscores, or hyphens.")
    youtube = item["youtube_posts_per_day"]
    if isinstance(youtube, bool) or not isinstance(youtube, (int, float)):
        raise ValueError(f"{label}.youtube_posts_per_day must be a non-negative number.")
    youtube = float(youtube)
    if not math.isfinite(youtube) or not 0 <= youtube <= 100:
        raise ValueError(f"{label}.youtube_posts_per_day must be a finite number from 0 to 100.")
    source_mode = item.get("youtube_source_mode", "instagram_top" if fractions_allowed else "shared")
    if source_mode not in {"shared", "instagram_top"}:
        raise ValueError(f"{label}.youtube_source_mode must be shared or instagram_top.")
    if source_mode == "shared" and not youtube.is_integer():
        raise ValueError("Fractional YouTube quotas require source_youtube_from_instagram_ranked.")
    hashtags = _require_list(item["source_hashtags"], f"{label}.source_hashtags")
    if not hashtags:
        raise ValueError(f"{label}.source_hashtags must not be empty.")
    branding = _optional_text(item.get("kick_branding_path"), f"{label}.kick_branding_path")
    if branding:
        _require_branding_asset(branding, f"{label}.kick_branding_path", repo_root, require_assets)
    flows = item.get("flows") or {}
    if not isinstance(flows, dict) or set(flows) - {"instagram", "youtube"}:
        raise ValueError(f"{label}.flows must contain only instagram and youtube booleans.")
    if any(not isinstance(value, bool) for value in flows.values()):
        raise ValueError(f"{label}.flows must contain only instagram and youtube booleans.")
    instagram_target = _require_int(
        item["instagram_posts_per_day"], f"{label}.instagram_posts_per_day", 0, 100,
    )
    instagram_minimum = _require_int(
        item["instagram_min_posts_per_day"], f"{label}.instagram_min_posts_per_day", 0, 100,
    )
    youtube_minimum = _require_number(
        item["youtube_min_posts_per_day"], f"{label}.youtube_min_posts_per_day", 0, 100,
    )
    if instagram_minimum > instagram_target:
        raise ValueError(f"{label}.instagram_min_posts_per_day cannot exceed its target.")
    if youtube_minimum > youtube:
        raise ValueError(f"{label}.youtube_min_posts_per_day cannot exceed its target.")
    instagram_start = _require_int(item["instagram_start_hour"], f"{label}.instagram_start_hour", 0, 23)
    instagram_end = _require_int(item["instagram_end_hour"], f"{label}.instagram_end_hour", 1, 24)
    youtube_start = _require_int(item["youtube_start_hour"], f"{label}.youtube_start_hour", 0, 23)
    youtube_end = _require_int(item["youtube_end_hour"], f"{label}.youtube_end_hour", 1, 24)
    if instagram_start >= instagram_end:
        raise ValueError(f"{label}.instagram_end_hour must be later than its start.")
    if youtube_start >= youtube_end:
        raise ValueError(f"{label}.youtube_end_hour must be later than its start.")
    return {
        "creator_id": creator_id,
        "flow_name": _require_identifier(
            item["flow_name"], f"{label}.flow_name",
        ),
        "streamer_name": _require_text(item["streamer_name"], f"{label}.streamer_name"),
        "streamer_hashtag": _require_text(item["streamer_hashtag"], f"{label}.streamer_hashtag"),
        "instagram_posts_per_day": instagram_target,
        "instagram_min_posts_per_day": instagram_minimum,
        "youtube_posts_per_day": youtube,
        "youtube_min_posts_per_day": youtube_minimum,
        "source_hashtags": hashtags,
        "lookback_hours": _require_int(item["lookback_hours"], f"{label}.lookback_hours", 1, 24 * 365),
        "minimum_view_count": _require_int(
            item["minimum_view_count"], f"{label}.minimum_view_count", 0, 2**31 - 1,
        ),
        "require_source_kick_branding": _require_bool(
            item["require_source_kick_branding"], f"{label}.require_source_kick_branding",
        ),
        "keyword_filter": _optional_text(item.get("keyword_filter"), f"{label}.keyword_filter"),
        "kick_branding_path": branding,
        "instagram_start_hour": instagram_start,
        "instagram_end_hour": instagram_end,
        "youtube_start_hour": youtube_start,
        "youtube_end_hour": youtube_end,
        "min_gap_minutes": _require_int(item["min_gap_minutes"], f"{label}.min_gap_minutes", 1, 1440),
        "youtube_source_mode": source_mode,
        "youtube_source_days": _require_int(item.get("youtube_source_days", 7), f"{label}.youtube_source_days", 1, 3650),
        "youtube_category_id": _optional_text(item.get("youtube_category_id"), f"{label}.youtube_category_id") or "24",
        "instagram_caption_file": _optional_text(
            item.get("instagram_caption_file"), f"{label}.instagram_caption_file",
        ),
        "instagram_cover_image": _optional_text(
            item.get("instagram_cover_image"), f"{label}.instagram_cover_image",
        ),
        "alert_cc_emails": _require_list(item.get("alert_cc_emails", []), f"{label}.alert_cc_emails"),
        "caption_prefix": _optional_text(item.get("caption_prefix"), f"{label}.caption_prefix"),
        "generate_caption_ai": _require_bool(
            item.get("generate_caption_ai", True), f"{label}.generate_caption_ai",
        ),
        "enabled": _require_bool(item.get("enabled", True), f"{label}.enabled"),
        "flows": {"instagram": flows.get("instagram", True), "youtube": flows.get("youtube", True)},
    }


def validate_account_config(
    payload: Any,
    *,
    repo_root: Path | None = None,
    require_assets: bool = False,
) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise ValueError("Account configuration must be a JSON object.")
    legacy_account_keys = {
        "timezone", "source_youtube_from_instagram_ranked", "instagram_start_hour",
        "instagram_end_hour", "youtube_start_hour", "youtube_end_hour", "min_gap_minutes",
        "instagram_caption_file", "instagram_cover_image", "youtube_privacy_status",
        "youtube_category_id", "queue_dir", "s3_key_prefix", "platform_start_date",
        "caption_prefix",
    }
    unknown = set(payload) - {*ACCOUNT_COLUMNS, "creators", *legacy_account_keys}
    missing = set(REQUIRED_CONFIG_KEYS) - set(payload)
    if unknown:
        raise ValueError(f"Unsupported account configuration keys: {', '.join(sorted(unknown))}.")
    if missing:
        raise ValueError(f"Missing account configuration keys: {', '.join(sorted(missing))}.")

    account_id = _require_text(payload["account_id"], "account_id").lower()
    if not ACCOUNT_ID_PATTERN.fullmatch(account_id):
        raise ValueError("account_id must use lowercase letters, digits, underscores, or hyphens.")
    names = {}
    for key in ("instagram_account_name", "youtube_account_name"):
        names[key] = _optional_text(payload[key], key)
        if names[key] is not None and not ACCOUNT_NAME_PATTERN.fullmatch(names[key]):
            raise ValueError(f"{key} must be 1-80 letters, digits, spaces, periods, underscores, or hyphens.")
    ranked = _require_bool(
        payload.get("source_youtube_from_instagram_ranked", False), "source_youtube_from_instagram_ranked",
    )
    legacy_schedule = {
        "instagram_start_hour": payload.get("instagram_start_hour", 10),
        "instagram_end_hour": payload.get("instagram_end_hour", 22),
        "youtube_start_hour": payload.get("youtube_start_hour", 8),
        "youtube_end_hour": payload.get("youtube_end_hour", 20),
        "min_gap_minutes": payload.get("min_gap_minutes", 60),
    }

    optional = {}
    for key in OPTIONAL_TEXT_COLUMNS:
        value = payload.get(key)
        if isinstance(value, int) and not isinstance(value, bool):
            value = str(value)
        optional[key] = _optional_text(value, key)
    if names["instagram_account_name"] and not optional["instagram_user_id"]:
        raise ValueError("instagram_user_id is required when instagram_account_name is set.")

    creators_payload = payload["creators"]
    if not isinstance(creators_payload, list) or not creators_payload:
        raise ValueError("At least one creator must be configured.")
    creators_with_defaults = []
    for item in creators_payload:
        if not isinstance(item, dict):
            creators_with_defaults.append(item)
            continue
        normalized = dict(item)
        normalized.setdefault("instagram_min_posts_per_day", 0)
        normalized.setdefault("youtube_min_posts_per_day", 0)
        for key, value in legacy_schedule.items():
            normalized.setdefault(key, value)
        normalized.setdefault(
            "youtube_source_mode",
            "instagram_top" if payload.get("source_youtube_from_instagram_ranked") else "shared",
        )
        normalized.setdefault("youtube_source_days", 7)
        normalized.setdefault("youtube_category_id", payload.get("youtube_category_id", "24"))
        normalized.setdefault("instagram_caption_file", payload.get("instagram_caption_file"))
        normalized.setdefault("instagram_cover_image", payload.get("instagram_cover_image"))
        normalized.setdefault("alert_cc_emails", [])
        generated = f"{account_id}-{normalized['creator_id']}"
        if len(generated) > 48:
            import hashlib

            generated = (
                f"{account_id[:20]}-{normalized['creator_id'][:18]}-"
                f"{hashlib.md5(f'{account_id}:{normalized['creator_id']}'.encode(), usedforsecurity=False).hexdigest()[:8]}"
            )
        normalized.setdefault("flow_name", generated)
        normalized.setdefault("caption_prefix", payload.get("caption_prefix"))
        normalized.setdefault("generate_caption_ai", True)
        normalized.setdefault("enabled", True)
        creators_with_defaults.append(normalized)
    creators = sorted(
        (
            _validate_creator(
                item, f"creators[{index}]",
                fractions_allowed=ranked or not names["youtube_account_name"],
                repo_root=repo_root, require_assets=require_assets,
            )
            for index, item in enumerate(creators_with_defaults)
        ),
        key=lambda creator: creator["creator_id"],
    )
    if not names["instagram_account_name"]:
        creators = [
            {**creator, "youtube_source_mode": "shared"}
            for creator in creators
        ]
    identities = {(creator["creator_id"], creator["flow_name"]) for creator in creators}
    flow_names = {creator["flow_name"] for creator in creators}
    if len(identities) != len(creators) or len(flow_names) != len(creators):
        raise ValueError("Each flow_name must be unique within an account.")

    config = {
        "account_id": account_id,
        **names,
        "owner_name": _optional_text(payload.get("owner_name"), "owner_name") or account_id,
        "timezone": "America/New_York",
        **optional,
        "enabled": _require_bool(payload.get("enabled", True), "enabled"),
        "instagram_enabled": _require_bool(
            payload.get("instagram_enabled", bool(names["instagram_account_name"])),
            "instagram_enabled",
        ),
        "youtube_enabled": _require_bool(
            payload.get("youtube_enabled", bool(names["youtube_account_name"])),
            "youtube_enabled",
        ),
        "facebook_app_id": _optional_text(payload.get("facebook_app_id"), "facebook_app_id") or "",
        "youtube_client_id": _optional_text(payload.get("youtube_client_id"), "youtube_client_id") or "",
        "creators": creators,
    }
    running = effective_creators(config)
    youtube_quota = sum(creator["youtube_posts_per_day"] for creator in running)
    configured_instagram = (
        sum(creator["instagram_posts_per_day"] for creator in creators)
        if names["instagram_account_name"] else 0
    )
    configured_youtube = (
        sum(creator["youtube_posts_per_day"] for creator in creators)
        if names["youtube_account_name"] else 0.0
    )
    if not (configured_instagram or configured_youtube):
        raise ValueError("An account needs a positive quota on a platform that has an account name.")
    if any(
        creator["youtube_source_mode"] == "instagram_top"
        and creator["youtube_posts_per_day"]
        and not configured_instagram
        for creator in creators
    ):
        raise ValueError("Ranked YouTube sourcing requires a positive Instagram quota.")
    return config


def connect_state_db():
    from common import db

    return db.connect()


def lock_account_controls(cursor: Any) -> None:
    cursor.execute("SELECT pg_advisory_xact_lock(%s)", (1129072976,))


def account_is_paused(cursor: Any, account_id: str) -> bool:
    cursor.execute("SELECT status FROM clipper.account WHERE account_id = %s", (account_id,))
    row = cursor.fetchone()
    return bool(row and row[0] == "paused")


def platform_is_stopped(cursor: Any, account_id: str, platform: str) -> bool:
    """True when the account is paused or has no account name to publish to on this platform."""
    if platform not in {"instagram", "youtube"}:
        raise ValueError("Invalid platform.")
    cursor.execute(
        f"SELECT NOT enabled OR NOT {platform}_enabled OR status = 'paused' "
        f"OR {platform}_account_name IS NULL FROM clipper.account WHERE account_id = %s",
        (account_id,),
    )
    row = cursor.fetchone()
    return bool(row and row[0])


def platform_workflows_active(account_id: str, local_date: date) -> bool:
    if not ACCOUNT_ID_PATTERN.fullmatch(account_id):
        raise ValueError("Invalid account identifier.")
    if not isinstance(local_date, date) or isinstance(local_date, datetime):
        raise ValueError("A local calendar date is required.")
    connection = connect_state_db()
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT to_regclass('clipper.account')")
            if cursor.fetchone()[0] is None:
                raise RuntimeError("PostgreSQL account schema is missing; apply the current Airflow migrations.")
            cursor.execute(
                "SELECT enabled AND status = 'active' FROM clipper.account WHERE account_id = %s",
                (account_id,),
            )
            row = cursor.fetchone()
            return bool(row and row[0])
    finally:
        connection.close()


def set_accounts_paused(account_ids: list[str], paused: bool, *, require_unpaused: bool = False) -> list[str]:
    if not account_ids or len(set(account_ids)) != len(account_ids):
        raise ValueError("A nonempty list of unique account IDs is required.")
    if any(not ACCOUNT_ID_PATTERN.fullmatch(account_id) for account_id in account_ids):
        raise ValueError("Invalid account identifier.")
    connection = connect_state_db()
    try:
        with connection:
            with connection.cursor() as cursor:
                lock_account_controls(cursor)
                cursor.execute(
                    "SELECT account_id FROM clipper.account WHERE account_id = ANY(%s) AND status = 'paused'",
                    (account_ids,),
                )
                already_paused = {row[0] for row in cursor.fetchall()}
                if require_unpaused and already_paused:
                    raise RuntimeError("Cannot restart an already stopped account; start it explicitly.")
                if paused:
                    from common.run_store import ACTIVE_STAGES

                    cursor.execute(
                        "SELECT account_id, stage FROM clipper.clip "
                        "WHERE account_id = ANY(%s) AND stage = ANY(%s) LIMIT 1",
                        (account_ids, list(ACTIVE_STAGES)),
                    )
                    active = cursor.fetchone()
                    if active:
                        raise RuntimeError(f"Account {active[0]} has {active[1]} work; try again later.")
                changed = [
                    account_id for account_id in account_ids
                    if (account_id in already_paused) != paused
                ]
                previous, status = ("active", "paused") if paused else ("paused", "active")
                for account_id in changed:
                    cursor.execute(
                        "UPDATE clipper.account SET status = %s WHERE account_id = %s AND status = %s",
                        (status, account_id, previous),
                    )
                    if cursor.rowcount != 1:
                        raise RuntimeError(f"Account {account_id} is not {previous}.")
                return changed
    finally:
        connection.close()


def create_ad_hoc_clip_run(
    *,
    account_id: str,
    local_date: date,
    slot_at: datetime,
    creator_id: str,
    creator_name: str,
    flow_name: str = "",
    platform: str,
) -> str:
    if not ACCOUNT_ID_PATTERN.fullmatch(account_id):
        raise ValueError("Invalid account identifier.")
    if not CREATOR_ID_PATTERN.fullmatch(creator_id):
        raise ValueError("Invalid creator identifier.")
    flow_name = flow_name or f"{account_id}-{creator_id}"
    if not ACCOUNT_ID_PATTERN.fullmatch(flow_name):
        raise ValueError("Invalid flow name.")
    if not isinstance(local_date, date) or isinstance(local_date, datetime):
        raise ValueError("A local calendar date is required.")
    if slot_at.tzinfo is None or slot_at.utcoffset() is None:
        raise ValueError("A timezone-aware clip start time is required.")
    if not isinstance(creator_name, str) or not creator_name.strip():
        raise ValueError("A creator display name is required.")
    if platform not in {"instagram", "youtube"}:
        raise ValueError("An ad-hoc platform run requires exactly one supported platform.")

    run_suffix = uuid.uuid4().hex
    kind = "platform-adhoc"
    run_id = f"{account_id}-{local_date:%Y%m%d}-{kind}-{run_suffix}"
    slot_key = f"{kind}-{run_suffix}"

    connection = connect_state_db()
    try:
        with connection:
            with connection.cursor() as cursor:
                lock_account_controls(cursor)
                if account_is_paused(cursor, account_id):
                    raise RuntimeError(f"Account {account_id} is stopped; start it before requesting a clip.")
                cursor.execute(
                    "INSERT INTO clipper.clip "
                    "(run_id, account_id, local_date, slot_key, slot_at, kind, stage, "
                    "platform, creator_id, creator_name, flow_name) "
                    "VALUES (%s, %s, %s, %s, %s, 'clip', 'queued', %s, %s, %s, %s)",
                    (
                        run_id,
                        account_id,
                        local_date,
                        slot_key,
                        slot_at.astimezone(timezone.utc),
                        platform,
                        creator_id,
                        creator_name.strip(),
                        flow_name,
                    ),
                )
    finally:
        connection.close()
    return run_id


def reset_queued_clip_run(run_id: str) -> bool:
    if not isinstance(run_id, str) or not re.fullmatch(r"[a-z0-9_-]{1,250}", run_id):
        raise ValueError("Invalid clip run identifier.")
    connection = connect_state_db()
    try:
        with connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    "UPDATE clipper.clip SET stage = 'pending', error = NULL, updated_at = now() "
                    "WHERE run_id = %s AND stage = 'queued'",
                    (run_id,),
                )
                return cursor.rowcount == 1
    finally:
        connection.close()


def fail_unprepared_youtube_slots(account_id: str, error: str) -> int:
    """Close due YouTube slots whose preparation failed, so the scheduler stops starting new attempts."""
    if not ACCOUNT_ID_PATTERN.fullmatch(account_id):
        raise ValueError("Invalid account identifier.")
    connection = connect_state_db()
    try:
        with connection:
            with connection.cursor() as cursor:
                lock_account_controls(cursor)
                cursor.execute(
                    "UPDATE clipper.clip SET stage = 'failed', error = %s, "
                    "updated_at = now() WHERE account_id = %s AND slot_key LIKE 'youtube-%%' "
                    "AND stage IN ('pending', 'queued') AND execution_owner IS NULL AND slot_at <= now()",
                    (error[:2000], account_id),
                )
                return cursor.rowcount
    finally:
        connection.close()


def load_retention_days() -> dict[str, int]:
    connection = connect_state_db()
    try:
        with connection, connection.cursor() as cursor:
            cursor.execute("SELECT item, keep_days FROM clipper.retention_policies")
            return dict(cursor.fetchall())
    finally:
        connection.close()


def get_clip_run(run_id: str) -> dict[str, Any] | None:
    if not isinstance(run_id, str) or not re.fullmatch(r"[a-z0-9_-]{1,250}", run_id):
        raise ValueError("Invalid clip run identifier.")
    from common.run_store import get_run

    return get_run(run_id)


def get_next_scheduled_slot(account_id: str, now: datetime, *, platform: str) -> datetime | None:
    if not ACCOUNT_ID_PATTERN.fullmatch(account_id):
        raise ValueError("Invalid account identifier.")
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("A timezone-aware current time is required.")
    if platform not in {"instagram", "youtube"}:
        raise ValueError("Invalid platform.")
    connection = connect_state_db()
    try:
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT min(slot_at) FROM clipper.clip "
                "WHERE account_id = %s AND local_date = %s AND slot_at > %s "
                "AND slot_key LIKE %s "
                "AND stage IN ('pending', 'queued') "
                "AND platform = %s",
                (account_id, now.date(), now, platform + "-%", platform),
            )
            row = cursor.fetchone()
            return row[0] if row else None
    finally:
        connection.close()


def update_clip_run(
    run_id: str,
    *,
    stage: str | None = None,
    queue_run_dir: str | None = None,
    error: str | None = None,
    source_clip_id: str | None = None,
) -> None:
    from common.run_store import update_run

    update_run(run_id, stage=stage, queue_run_dir=queue_run_dir, error=error, source_clip_id=source_clip_id)


def _account_config(row: Any) -> dict[str, Any]:
    config = dict(zip((*ACCOUNT_COLUMNS, "creators"), row))
    config["creators"] = config["creators"] or []
    config["timezone"] = "America/New_York"
    return config


def register_new_account(config: dict[str, Any]) -> None:
    normalized = validate_account_config(config)
    account_id = normalized["account_id"]
    connection = connect_state_db()
    try:
        with connection:
            with connection.cursor() as cursor:
                cursor.execute(f"{ACCOUNT_SELECT} WHERE account_id = %s FOR UPDATE", (account_id,))
                existing = cursor.fetchone()
                if existing:
                    if validate_account_config(_account_config(existing[:-1])) != normalized:
                        raise ValueError(f"Account {account_id} is already registered; use the account update workflow.")
                    if existing[-1] == "failed":
                        cursor.execute(
                            "UPDATE clipper.account SET status = 'pending' WHERE account_id = %s",
                            (account_id,),
                        )
                    return
                cursor.execute(
                    f"INSERT INTO clipper.account ({', '.join(ACCOUNT_COLUMNS)}, status) "
                    f"VALUES ({', '.join(['%s'] * len(ACCOUNT_COLUMNS))}, 'pending')",
                    [normalized[column] for column in ACCOUNT_COLUMNS],
                )
                for creator in normalized["creators"]:
                    creator_values = [creator[column] for column in CREATOR_COLUMNS]
                    cursor.execute(
                        f"INSERT INTO clipper.creator ({', '.join(CREATOR_COLUMNS)}) "
                        f"VALUES ({', '.join(['%s'] * len(CREATOR_COLUMNS))}) "
                        "ON CONFLICT (creator_id) DO NOTHING",
                        creator_values,
                    )
                    cursor.execute(
                        f"SELECT {', '.join(CREATOR_COLUMNS)} FROM clipper.creator "
                        "WHERE creator_id = %s FOR UPDATE",
                        (creator["creator_id"],),
                    )
                    if cursor.fetchone() != tuple(creator_values):
                        raise ValueError(
                            f"Creator {creator['creator_id']} already exists with different configuration."
                        )
                    cursor.execute(
                        "INSERT INTO clipper.account_creator_flow "
                        f"(account_id, creator_id, {', '.join(FLOW_COLUMNS)}) "
                        f"VALUES (%s, %s, {', '.join(['%s'] * len(FLOW_COLUMNS))})",
                        (
                            account_id, creator["creator_id"],
                            *(
                                creator["flows"][column.removesuffix("_enabled")]
                                if column in {"instagram_enabled", "youtube_enabled"}
                                else creator[column]
                                for column in FLOW_COLUMNS
                            ),
                        ),
                    )
    finally:
        connection.close()


def get_account(account_id: str) -> dict[str, Any] | None:
    if not ACCOUNT_ID_PATTERN.fullmatch(account_id):
        raise ValueError("Invalid account identifier.")
    connection = connect_state_db()
    try:
        with connection.cursor() as cursor:
            cursor.execute(f"{ACCOUNT_SELECT} WHERE account_id = %s", (account_id,))
            row = cursor.fetchone()
    finally:
        connection.close()
    if row is None:
        return None
    return {"account_id": account_id, "status": row[-1], "config": _account_config(row[:-1])}


def active_accounts() -> list[str]:
    """Provisioned accounts, including stopped ones."""
    connection = connect_state_db()
    try:
        with connection.cursor() as cursor:
            cursor.execute(
                f"{ACCOUNT_SELECT} WHERE status = ANY(%s) AND enabled ORDER BY account_id",
                (list(PROVISIONED_STATUSES),),
            )
            rows = cursor.fetchall()
    finally:
        connection.close()
    accounts = []
    for row in rows:
        config = _account_config(row[:-1])
        try:
            validate_account_config(config)
        except ValueError as error:
            raise RuntimeError(f"Account {config['account_id']} is invalid: {error}") from error
        accounts.append(config["account_id"])
    return accounts
