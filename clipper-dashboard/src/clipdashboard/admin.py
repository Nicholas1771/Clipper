from __future__ import annotations

import base64
import binascii
import json
import math
import os
from pathlib import Path
import re
from typing import Any

from psycopg2.extras import Json

from clipdashboard import data

IDENTIFIER = re.compile(r"[a-z0-9][a-z0-9_-]{0,47}\Z")
EMAIL = re.compile(r"[^@\s]+@[^@\s]+\.[^@\s]+\Z")
ASSET_ROOT = Path(os.environ.get(
    "CLIPPER_DASHBOARD_ASSET_ROOT", "/var/lib/clipper-dashboard/assets",
))
MAX_ASSET_BYTES = 8 * 1024 * 1024
MAX_CAPTION_LENGTH = 2200

ACCOUNT_FIELDS = (
    "account_id", "owner_name", "enabled", "instagram_enabled", "youtube_enabled",
    "instagram_account_name", "youtube_account_name",
    "instagram_user_id", "instagram_page_id", "facebook_app_id", "youtube_client_id",
    "alert_email_to",
)
CREATOR_FIELDS = (
    "creator_id", "streamer_name", "streamer_hashtag", "source_hashtags",
    "keyword_filter", "require_source_kick_branding", "kick_branding_path",
)
FLOW_FIELDS = (
    "account_id", "flow_name", "creator_id", "enabled", "caption_prefix", "generate_caption_ai",
    "instagram_enabled", "instagram_posts_per_day", "instagram_min_posts_per_day",
    "instagram_start_hour", "instagram_end_hour",
    "youtube_enabled", "youtube_posts_per_day", "youtube_min_posts_per_day",
    "youtube_start_hour", "youtube_end_hour", "min_gap_minutes",
    "lookback_hours", "minimum_view_count", "youtube_source_mode",
    "youtube_source_days", "youtube_category_id",
    "instagram_caption_file", "instagram_cover_image", "alert_cc_emails",
)
APP_SETTINGS_FIELDS = (
    "source_attempts_per_slot", "allow_download_bypass",
    "gemini_model", "watermark_model", "kick_placement_model", "context_model",
    "gemini_timeout_seconds", "title_prefix", "source_contrast", "source_sharpness",
    "watermark_top_y", "watermark_bottom_y", "watermark_opacity", "watermark_size",
    "watermark_font_file", "watermark_font_name", "kick_overlay_top_y", "kick_overlay_bottom_y",
    "trim_start_seconds", "trim_end_seconds", "audio_pitch_scale", "ready_stability_seconds",
    "instagram_insights_api_version",
    "post_view_threshold",
    "s3_bucket_name", "s3_region", "s3_public_base_url",
    "alert_email_enabled", "alert_email_smtp_host", "alert_email_smtp_port",
    "alert_email_use_tls", "alert_email_from", "alert_email_to", "alert_email_timeout_seconds",
)

CATEGORY_CHOICES = [
    {"value": "1", "label": "Film & Animation - 1"},
    {"value": "2", "label": "Autos & Vehicles - 2"},
    {"value": "10", "label": "Music - 10"},
    {"value": "15", "label": "Pets & Animals - 15"},
    {"value": "17", "label": "Sports - 17"},
    {"value": "20", "label": "Gaming - 20"},
    {"value": "22", "label": "People & Blogs - 22"},
    {"value": "23", "label": "Comedy - 23"},
    {"value": "24", "label": "Entertainment - 24"},
    {"value": "25", "label": "News & Politics - 25"},
    {"value": "26", "label": "Howto & Style - 26"},
    {"value": "27", "label": "Education - 27"},
    {"value": "28", "label": "Science & Technology - 28"},
    {"value": "29", "label": "Nonprofits & Activism - 29"},
]


def field(
    kind: str, *, label: str, group: str, required: bool = False, help_text: str = "",
    choices: list[Any] | None = None,
) -> dict[str, Any]:
    value: dict[str, Any] = {
        "type": kind, "label": label, "group": group, "required": required,
    }
    if help_text:
        value["help"] = help_text
    if choices is not None:
        value["choices"] = choices
    return value


SCHEMA = {
    "account": {
        "account_id": field("identifier", label="Account ID (Internal)", group="Identity", required=True),
        "owner_name": field("text", label="Owner Name", group="Identity", required=True),
        "enabled": field("boolean", label="Account Enabled", group="Identity", required=True),
        "alert_email_to": field("email?", label="Alert Email To", group="Identity"),
        "instagram_enabled": field("boolean", label="Instagram Platform Enabled", group="Instagram", required=True),
        "instagram_account_name": field("text?", label="Instagram Account Name", group="Instagram"),
        "instagram_user_id": field("text?", label="Instagram User ID", group="Instagram"),
        "instagram_page_id": field("text?", label="Instagram Page ID", group="Instagram"),
        "facebook_app_id": field("text?", label="Facebook App ID", group="Instagram"),
        "facebook_app_secret": field(
            "secret", label="Facebook App Secret", group="Instagram",
            help_text="Stored encrypted in account-specific AWS SSM; blank keeps the current value.",
        ),
        "instagram_access_token": field(
            "secret", label="Instagram Access Token", group="Instagram",
            help_text="Leave blank while editing to keep the encrypted token already stored.",
        ),
        "youtube_enabled": field("boolean", label="YouTube Platform Enabled", group="YouTube", required=True),
        "youtube_account_name": field("text?", label="YouTube Account Name", group="YouTube"),
        "youtube_client_id": field("text?", label="YouTube Client ID", group="YouTube"),
        "youtube_client_secret": field(
            "secret", label="YouTube Client Secret", group="YouTube",
            help_text="Stored encrypted in account-specific AWS SSM; blank keeps the current value.",
        ),
        "youtube_refresh_token": field(
            "secret", label="YouTube Refresh Token", group="YouTube",
            help_text="Leave blank while editing to keep the encrypted refresh token already stored.",
        ),
    },
    "creator": {
        "creator_id": field("identifier", label="Creator ID (Internal)", group="Identity", required=True),
        "streamer_name": field("text", label="Streamer Name", group="Identity", required=True),
        "streamer_hashtag": field(
            "text", label="Post Hashtag (branding)", group="Publishing Identity", required=True,
            help_text="Hashtag added to published captions/titles; this is not the TikTok search term.",
        ),
        "source_hashtags": field(
            "text[]", label="TikTok Search Hashtags", group="Source Discovery", required=True,
            help_text="Hashtags queried from the TikTok source provider.",
        ),
        "keyword_filter": field(
            "text?", label="Required Caption Keyword", group="Source Discovery",
            help_text="Optional keyword that a source clip must contain.",
        ),
        "require_source_kick_branding": field(
            "boolean", label="Only source clips that already have Kick branding", group="Branding",
            required=True,
        ),
        "kick_branding_upload": field(
            "file", label="Kick Branding Image", group="Branding",
            help_text="PNG or JPEG. The stored filename is generated from the streamer name.",
        ),
    },
    "flow": {
        "flow_name": field("identifier", label="Flow Name (Internal)", group="Flow", required=True),
        "account_id": field("account", label="Account", group="Flow", required=True),
        "creator_id": field("creator", label="Creator", group="Flow", required=True),
        "enabled": field("boolean", label="Flow Enabled", group="Flow", required=True),
        "alert_cc_emails": field("email[]", label="Alert CC Emails", group="Flow"),
        "caption_prefix": field("text?", label="Caption Prefix", group="Flow"),
        "instagram_enabled": field("boolean", label="Instagram Enabled", group="Instagram", required=True),
        "instagram_min_posts_per_day": field(
            "integer", label="Instagram Minimum Posts Per Day", group="Instagram", required=True,
            help_text="Guaranteed while the current time is inside the Instagram window.",
        ),
        "instagram_posts_per_day": field(
            "integer", label="Instagram Target Posts Per Day", group="Instagram", required=True,
        ),
        "instagram_start_hour": field("integer", label="Instagram Start Hour", group="Instagram Window", required=True),
        "instagram_end_hour": field("integer", label="Instagram End Hour", group="Instagram Window", required=True),
        "youtube_enabled": field("boolean", label="YouTube Enabled", group="YouTube", required=True),
        "youtube_min_posts_per_day": field(
            "number", label="YouTube Minimum Posts Per Day", group="YouTube", required=True,
            help_text="Guaranteed while the current time is inside the YouTube window.",
        ),
        "youtube_posts_per_day": field(
            "number", label="YouTube Target Posts Per Day", group="YouTube", required=True,
        ),
        "youtube_start_hour": field("integer", label="YouTube Start Hour", group="YouTube Window", required=True),
        "youtube_end_hour": field("integer", label="YouTube End Hour", group="YouTube Window", required=True),
        "min_gap_minutes": field("integer", label="Minimum Gap (Minutes)", group="Schedule", required=True),
        "lookback_hours": field("integer", label="Lookback Hours", group="Source", required=True),
        "minimum_view_count": field("integer", label="Minimum View Count", group="Source", required=True),
        "youtube_source_mode": field(
            "choice", label="Source YouTube From", group="YouTube Source", required=True,
            choices=[
                {"value": "shared", "label": "New clips from the normal source"},
                {"value": "instagram_top", "label": "Top Instagram clip from the last X days"},
            ],
        ),
        "youtube_source_days": field(
            "integer", label="Last X Days", group="YouTube Source", required=True,
            help_text="Used only for Top Instagram Clip sourcing.",
        ),
        "youtube_category_id": field(
            "choice", label="YouTube Category", group="YouTube Publishing", required=True, choices=CATEGORY_CHOICES,
        ),
        "generate_caption_ai": field(
            "boolean", label="Generate Caption with AI", group="Instagram Custom Caption", required=True,
            help_text="When enabled, the custom caption is disabled and the AI-generated caption is used.",
        ),
        "instagram_caption_text": field(
            "textarea", label="Custom Instagram Caption", group="Instagram Custom Caption",
            help_text="Optional override, saved as a flow-specific UTF-8 caption file. Maximum 2,200 characters.",
        ),
        "instagram_cover_upload": field(
            "file", label="Instagram Cover Image", group="Instagram Output",
            help_text="JPEG cover image, up to 8 MiB.",
        ),
    },
    "settings": {
        "source_attempts_per_slot": field(
            "integer", label="Source Attempts Per Slot", group="Sourcing", required=True,
            help_text="Maximum complete sourcing cycles for one scheduled slot. Each cycle may use the cache or make a fresh provider request; it is not a page count.",
        ),
        "allow_download_bypass": field("boolean", label="Allow Download Bypass", group="Sourcing", required=True),
        "gemini_model": field("text", label="Default Gemini Model", group="AI Models", required=True),
        "watermark_model": field("text", label="Watermark Model", group="AI Models", required=True),
        "kick_placement_model": field("text", label="Kick Placement Model", group="AI Models", required=True),
        "context_model": field("text", label="Context Model", group="AI Models", required=True),
        "gemini_timeout_seconds": field("integer", label="Gemini Timeout (Seconds)", group="AI Models", required=True),
        "title_prefix": field("text", label="Title Prefix", group="Editing", required=True),
        "source_contrast": field("number", label="Source Contrast", group="Image Adjustments", required=True),
        "source_sharpness": field("number", label="Source Sharpness", group="Image Adjustments", required=True),
        "watermark_top_y": field("number", label="Watermark Top Y", group="Watermark", required=True),
        "watermark_bottom_y": field("number", label="Watermark Bottom Y", group="Watermark", required=True),
        "watermark_opacity": field("number", label="Watermark Opacity", group="Watermark", required=True),
        "watermark_size": field("number", label="Watermark Size", group="Watermark", required=True),
        "watermark_font_file": field("text?", label="Watermark Font File", group="Watermark"),
        "watermark_font_name": field("text?", label="Watermark Font Name", group="Watermark"),
        "kick_overlay_top_y": field("number", label="Kick Overlay Top Y", group="Kick Overlay", required=True),
        "kick_overlay_bottom_y": field("number", label="Kick Overlay Bottom Y", group="Kick Overlay", required=True),
        "trim_start_seconds": field("number", label="Trim Start (Seconds)", group="Editing", required=True),
        "trim_end_seconds": field("number", label="Trim End (Seconds)", group="Editing", required=True),
        "audio_pitch_scale": field("number", label="Audio Pitch Scale", group="Editing", required=True),
        "ready_stability_seconds": field("integer", label="Ready Stability (Seconds)", group="Editing", required=True),
        "instagram_insights_api_version": field(
            "text", label="Instagram Insights API Version", group="Platform Services", required=True,
        ),
        "post_view_threshold": field("integer", label="Post View Threshold", group="Reporting", required=True),
        "s3_bucket_name": field("text?", label="S3 Bucket", group="Amazon S3"),
        "s3_region": field("text?", label="S3 Region", group="Amazon S3"),
        "s3_public_base_url": field("text?", label="S3 Public Base URL", group="Amazon S3"),
        "alert_email_enabled": field("boolean", label="Alerts Enabled", group="Alert Delivery", required=True),
        "alert_email_smtp_host": field("text?", label="SMTP Host", group="Alert Delivery"),
        "alert_email_smtp_port": field("integer", label="SMTP Port", group="Alert Delivery", required=True),
        "alert_email_use_tls": field("boolean", label="Use TLS", group="Alert Delivery", required=True),
        "alert_email_from": field("email?", label="From Address", group="Alert Delivery"),
        "alert_email_to": field("email?", label="Default To Address", group="Alert Delivery"),
        "alert_email_timeout_seconds": field(
            "integer", label="Email Timeout (Seconds)", group="Alert Delivery", required=True,
        ),
    },
}


def _required(payload: Any, fields: tuple[str, ...] | set[str], label: str) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise ValueError(f"{label} must be an object.")
    unknown = set(payload) - set(fields)
    if unknown:
        raise ValueError(f"Unsupported {label} fields: {', '.join(sorted(unknown))}.")
    return payload


def _identifier(value: Any, field_name: str) -> str:
    if not isinstance(value, str) or not IDENTIFIER.fullmatch(value):
        raise ValueError(f"{field_name} must use lowercase letters, digits, underscores, or hyphens.")
    return value


def _integer(value: Any, field_name: str, low: int, high: int) -> int:
    if isinstance(value, bool):
        raise ValueError(f"{field_name} must be an integer.")
    try:
        result = int(value)
    except (TypeError, ValueError) as error:
        raise ValueError(f"{field_name} must be an integer.") from error
    if result != value and str(result) != str(value):
        raise ValueError(f"{field_name} must be an integer.")
    if not low <= result <= high:
        raise ValueError(f"{field_name} must be from {low} to {high}.")
    return result


def _number(value: Any, field_name: str, low: float, high: float) -> float:
    if isinstance(value, bool):
        raise ValueError(f"{field_name} must be a number.")
    try:
        result = float(value)
    except (TypeError, ValueError) as error:
        raise ValueError(f"{field_name} must be a number.") from error
    if not math.isfinite(result) or result < low or result > high:
        raise ValueError(f"{field_name} must be a finite number from {low} to {high}.")
    return result


def _boolean(value: Any, field_name: str) -> bool:
    if not isinstance(value, bool):
        raise ValueError(f"{field_name} must be true or false.")
    return value


def _text(value: Any, field_name: str, nullable: bool = False) -> str | None:
    if nullable and value in (None, ""):
        return None
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field_name} must be nonempty text.")
    return value.strip()


def _emails(value: Any, field_name: str, nullable: bool = False) -> list[str] | str | None:
    if isinstance(value, str):
        values = [item.strip() for item in value.split(",") if item.strip()]
        if not nullable:
            return [str(_email(item, field_name)) for item in values]
        return str(_email(values[0], field_name)) if values else None
    if not isinstance(value, list):
        raise ValueError(f"{field_name} must be a comma-separated list or string.")
    return [str(_email(item, field_name)) for item in value]


def _email(value: Any, field_name: str) -> str | None:
    value = _text(value, field_name, True)
    if value is not None and not EMAIL.fullmatch(value):
        raise ValueError(f"{field_name} must be a valid email address.")
    return value


def _array(value: Any, field_name: str) -> list[str]:
    if not isinstance(value, list) or any(not isinstance(item, str) or not item.strip() for item in value):
        raise ValueError(f"{field_name} must be a list of nonempty strings.")
    return [item.strip() for item in value]


def account_payload(payload: Any) -> dict[str, Any]:
    legacy = {
        "status", "source_youtube_from_instagram_ranked", "instagram_caption_file",
        "instagram_cover_image", "youtube_privacy_status", "youtube_category_id",
        "timezone", "instagram_start_hour", "instagram_end_hour", "youtube_start_hour",
        "youtube_end_hour", "min_gap_minutes", "queue_dir", "s3_key_prefix",
        "platform_start_date", "caption_prefix",
    }
    fields = set(ACCOUNT_FIELDS) | {
        "instagram_access_token", "youtube_refresh_token",
        "facebook_app_secret", "youtube_client_secret",
    }
    source = _required(payload, fields | legacy, "account")
    payload = {name: source.get(name) for name in fields}
    for name in ("enabled", "instagram_enabled", "youtube_enabled"):
        payload[name] = bool(source.get(name, False))
    payload["owner_name"] = payload.get("owner_name") or source.get("account_id") or ""
    required = {"account_id"}
    missing = required - set(payload)
    if missing:
        raise ValueError(f"Missing account fields: {', '.join(sorted(missing))}.")
    if source.get("timezone") not in (None, "", "America/New_York"):
        raise ValueError("timezone is fixed to America/New_York.")
    normalized = {field_name: payload.get(field_name) for field_name in fields}
    normalized["account_id"] = _identifier(normalized["account_id"], "account_id")
    normalized["owner_name"] = _text(normalized["owner_name"], "owner_name")
    for name in (
        "instagram_account_name", "youtube_account_name", "instagram_user_id",
        "instagram_page_id", "facebook_app_id", "youtube_client_id",
    ):
        normalized[name] = _text(normalized[name], name, True)
    for name in ("enabled", "instagram_enabled", "youtube_enabled"):
        normalized[name] = _boolean(normalized[name], name)
    if normalized["enabled"] is False:
        normalized["instagram_enabled"] = False
        normalized["youtube_enabled"] = False
    if normalized["instagram_account_name"] and not normalized["instagram_user_id"]:
        raise ValueError("instagram_user_id is required for an Instagram account.")
    normalized["alert_email_to"] = str(_email(normalized["alert_email_to"], "alert_email_to") or "")
    for name in (
        "instagram_access_token", "youtube_refresh_token",
        "facebook_app_secret", "youtube_client_secret",
    ):
        normalized[name] = _text(normalized[name], name, True)
    if "status" in source:
        normalized["status"] = source["status"]
    return normalized


def creator_payload(payload: Any) -> dict[str, Any]:
    legacy = {"lookback_hours", "minimum_view_count", "download_video_files", "authorized_download_profiles"}
    fields = set(CREATOR_FIELDS) | {"kick_branding_upload"}
    payload = _required(payload, fields | legacy, "creator")
    missing = {
        "creator_id", "streamer_name", "streamer_hashtag", "source_hashtags",
        "require_source_kick_branding",
    } - set(payload)
    if missing:
        raise ValueError(f"Missing creator fields: {', '.join(sorted(missing))}.")
    normalized = {name: payload.get(name) for name in fields}
    normalized["creator_id"] = _identifier(normalized["creator_id"], "creator_id")
    for name in ("streamer_name", "streamer_hashtag"):
        normalized[name] = _text(normalized[name], name)
    normalized["source_hashtags"] = _array(normalized["source_hashtags"], "source_hashtags")
    if not normalized["source_hashtags"]:
        raise ValueError("source_hashtags cannot be empty.")
    normalized["keyword_filter"] = _text(normalized["keyword_filter"], "keyword_filter", True)
    normalized["require_source_kick_branding"] = _boolean(
        normalized["require_source_kick_branding"], "require_source_kick_branding",
    )
    normalized["kick_branding_path"] = _text(
        normalized["kick_branding_path"], "kick_branding_path", True,
    )
    if "authorized_download_profiles" in payload:
        normalized["authorized_download_profiles"] = list(
            _array(payload["authorized_download_profiles"], "authorized_download_profiles"),
        )
    return normalized


def flow_payload(payload: Any) -> dict[str, Any]:
    legacy = {"instagram_start_date", "youtube_start_date"}
    input_fields = set(FLOW_FIELDS) | {"instagram_caption_text", "instagram_cover_upload"}
    source = _required(payload, input_fields | legacy, "flow")
    payload = dict(source)
    payload.setdefault("flow_name", f"{payload.get('account_id', '')}-{payload.get('creator_id', '')}".strip("-"))
    for name, default in {
        "flow_name": "",
        "enabled": False,
        "caption_prefix": None,
        "generate_caption_ai": True,
        "instagram_min_posts_per_day": 0, "youtube_min_posts_per_day": 0,
        "instagram_start_hour": 10, "instagram_end_hour": 22,
        "youtube_start_hour": 8, "youtube_end_hour": 20, "min_gap_minutes": 60,
        "lookback_hours": 48, "minimum_view_count": 1000,
        "youtube_source_mode": "shared", "youtube_source_days": 7,
        "youtube_category_id": "24", "instagram_caption_text": "",
        "alert_cc_emails": [],
    }.items():
        payload.setdefault(name, default)
    required = {
        "flow_name", "account_id", "creator_id", "enabled",
        "instagram_enabled", "instagram_posts_per_day",
        "instagram_min_posts_per_day", "instagram_start_hour", "instagram_end_hour",
        "youtube_enabled", "youtube_posts_per_day", "youtube_min_posts_per_day",
        "youtube_start_hour", "youtube_end_hour", "min_gap_minutes",
        "lookback_hours", "minimum_view_count", "youtube_source_mode",
        "youtube_source_days", "youtube_category_id",
    }
    missing = required - set(payload)
    if missing:
        raise ValueError(f"Missing flow fields: {', '.join(sorted(missing))}.")
    normalized = {name: payload.get(name) for name in input_fields}
    normalized["account_id"] = _identifier(normalized["account_id"], "account_id")
    normalized["creator_id"] = _identifier(normalized["creator_id"], "creator_id")
    normalized["flow_name"] = _identifier(normalized["flow_name"], "flow_name")
    normalized["caption_prefix"] = _text(normalized["caption_prefix"], "caption_prefix", True)
    for name in ("enabled", "instagram_enabled", "youtube_enabled", "generate_caption_ai"):
        normalized[name] = _boolean(normalized[name], name)
    if not normalized["enabled"]:
        normalized["instagram_enabled"] = False
        normalized["youtube_enabled"] = False
    normalized["instagram_posts_per_day"] = _integer(
        normalized["instagram_posts_per_day"], "instagram_posts_per_day", 0, 100,
    )
    normalized["instagram_min_posts_per_day"] = _integer(
        normalized["instagram_min_posts_per_day"], "instagram_min_posts_per_day", 0, 100,
    )
    normalized["youtube_posts_per_day"] = _number(
        normalized["youtube_posts_per_day"], "youtube_posts_per_day", 0, 100,
    )
    normalized["youtube_min_posts_per_day"] = _number(
        normalized["youtube_min_posts_per_day"], "youtube_min_posts_per_day", 0, 100,
    )
    for name in ("instagram_start_hour", "youtube_start_hour"):
        normalized[name] = _integer(normalized[name], name, 0, 23)
    for name in ("instagram_end_hour", "youtube_end_hour"):
        normalized[name] = _integer(normalized[name], name, 1, 24)
    if normalized["instagram_start_hour"] >= normalized["instagram_end_hour"]:
        raise ValueError("Instagram end hour must be later than its start hour.")
    if normalized["youtube_start_hour"] >= normalized["youtube_end_hour"]:
        raise ValueError("YouTube end hour must be later than its start hour.")
    if normalized["instagram_min_posts_per_day"] > normalized["instagram_posts_per_day"]:
        raise ValueError("Instagram minimum posts cannot exceed the target.")
    if normalized["youtube_min_posts_per_day"] > normalized["youtube_posts_per_day"]:
        raise ValueError("YouTube minimum posts cannot exceed the target.")
    normalized["min_gap_minutes"] = _integer(normalized["min_gap_minutes"], "min_gap_minutes", 1, 1440)
    normalized["lookback_hours"] = _integer(normalized["lookback_hours"], "lookback_hours", 1, 8760)
    normalized["minimum_view_count"] = _integer(
        normalized["minimum_view_count"], "minimum_view_count", 0, 2**31 - 1,
    )
    normalized["youtube_source_mode"] = _text(
        normalized["youtube_source_mode"], "youtube_source_mode",
    )
    if normalized["youtube_source_mode"] not in {"shared", "instagram_top"}:
        raise ValueError("youtube_source_mode is invalid.")
    normalized["youtube_source_days"] = _integer(
        normalized["youtube_source_days"], "youtube_source_days", 1, 3650,
    )
    normalized["youtube_category_id"] = str(_text(
        normalized["youtube_category_id"], "youtube_category_id",
    ))
    if not any(item["value"] == normalized["youtube_category_id"] for item in CATEGORY_CHOICES):
        raise ValueError("youtube_category_id is invalid.")
    normalized["alert_cc_emails"] = list(_emails(
        normalized.get("alert_cc_emails") or [], "alert_cc_emails",
    ) or [])
    caption = normalized.get("instagram_caption_text") or ""
    if not isinstance(caption, str) or len(caption) > MAX_CAPTION_LENGTH:
        raise ValueError(f"instagram_caption_text must be at most {MAX_CAPTION_LENGTH} characters.")
    normalized["instagram_caption_text"] = caption
    return normalized


def settings_payload(payload: Any) -> dict[str, Any]:
    removed = {
        "environment", "facebook_app_id", "youtube_client_id", "media_base_url",
        "r2_account_id", "r2_bucket_name", "r2_public_base_url", "r2_key_prefix",
        "s3_key_prefix",
    }
    payload = _required(payload, (*APP_SETTINGS_FIELDS, *removed), "settings")
    missing = set(APP_SETTINGS_FIELDS) - set(payload)
    if missing:
        raise ValueError(f"Missing settings fields: {', '.join(sorted(missing))}.")
    item = {name: payload[name] for name in APP_SETTINGS_FIELDS}
    for name in ("allow_download_bypass", "alert_email_enabled", "alert_email_use_tls"):
        item[name] = _boolean(item[name], name)
    integer_ranges = {
        "source_attempts_per_slot": (1, 1000),
        "gemini_timeout_seconds": (1, 86400),
        "ready_stability_seconds": (0, 3600),
        "post_view_threshold": (0, 2**31 - 1),
        "alert_email_smtp_port": (1, 65535),
        "alert_email_timeout_seconds": (1, 3600),
    }
    for name, (low, high) in integer_ranges.items():
        item[name] = _integer(item[name], name, low, high)
    for name, (low, high) in {
        "source_contrast": (0, 3), "source_sharpness": (0, 5),
        "watermark_top_y": (0, 1), "watermark_bottom_y": (0, 1),
        "watermark_opacity": (0, 1), "watermark_size": (0, 1),
        "kick_overlay_top_y": (0, 1), "kick_overlay_bottom_y": (0, 1),
        "trim_start_seconds": (0, 3600), "trim_end_seconds": (0, 3600),
        "audio_pitch_scale": (0.5, 2),
    }.items():
        item[name] = _number(item[name], name, low, high)
    nullable = {
        "s3_bucket_name", "s3_region",
        "s3_public_base_url", "alert_email_smtp_host", "alert_email_from",
        "watermark_font_file", "watermark_font_name",
    }
    item["alert_email_to"] = _email(item["alert_email_to"], "alert_email_to") or ""
    for name in APP_SETTINGS_FIELDS:
        if name in integer_ranges or name in nullable or name in {
            "allow_download_bypass", "alert_email_enabled", "alert_email_use_tls",
            "source_contrast", "source_sharpness", "watermark_top_y", "watermark_bottom_y",
            "watermark_opacity", "watermark_size", "kick_overlay_top_y", "kick_overlay_bottom_y",
            "trim_start_seconds", "trim_end_seconds", "audio_pitch_scale", "alert_email_to",
        }:
            continue
        if not isinstance(item[name], str):
            raise ValueError(f"{name} must be text.")
    for name in nullable:
        if name in {"watermark_font_file", "watermark_font_name"}:
            item[name] = item[name].strip() if isinstance(item[name], str) else item[name]
        else:
            item[name] = item[name].strip() if isinstance(item[name], str) else ""
    return item


def _audit(cursor: Any, username: str, action: str, before: Any, after: dict[str, Any]) -> None:
    dumps = lambda value: json.dumps(value, default=lambda item: item.isoformat())
    cursor.execute(
        "INSERT INTO clipper.admin_audit "
        "(admin_name, action, account_id, creator_id, platform, before_value, after_value) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s)",
        (
            username, action, after.get("account_id"), after.get("creator_id"),
            after.get("platform"), Json(before, dumps=dumps) if before is not None else None,
            Json(after, dumps=dumps),
        ),
    )


def _active_account_work(cursor: Any, account_id: str) -> str | None:
    cursor.execute(
        "SELECT run_id FROM clipper.clip WHERE account_id=%s "
        "AND stage IN ('source','ai','editor','publisher','publishing') LIMIT 1",
        (account_id,),
    )
    row = cursor.fetchone()
    return str(row[0]) if row else None


def _active_creator_work(cursor: Any, creator_id: str) -> str | None:
    cursor.execute(
        "SELECT run_id FROM clipper.clip WHERE creator_id=%s "
        "AND stage IN ('source','ai','editor','publisher','publishing') LIMIT 1",
        (creator_id,),
    )
    row = cursor.fetchone()
    return str(row[0]) if row else None


def _safe_asset_slug(value: str) -> str:
    slug = re.sub(r"[^a-z0-9_-]+", "-", value.strip().lower()).strip("-")
    if not slug:
        raise ValueError("The asset name is empty after sanitization.")
    return slug


def _decode_upload(value: Any, field_name: str, *, jpeg_only: bool = False) -> tuple[bytes, str]:
    if value in (None, ""):
        return b"", ""
    if not isinstance(value, dict) or not isinstance(value.get("content"), str):
        raise ValueError(f"{field_name} must be an uploaded file.")
    try:
        content = base64.b64decode(value["content"], validate=True)
    except (ValueError, binascii.Error) as error:
        raise ValueError(f"{field_name} must contain valid base64 data.") from error
    if not 0 < len(content) <= MAX_ASSET_BYTES:
        raise ValueError(f"{field_name} must be no larger than 8 MiB.")
    if content.startswith(b"\xff\xd8\xff"):
        extension = ".jpg"
    elif content.startswith(b"\x89PNG\r\n\x1a\n"):
        extension = ".png"
    else:
        raise ValueError(f"{field_name} must be a PNG or JPEG image.")
    if jpeg_only and extension != ".jpg":
        raise ValueError(f"{field_name} must be a JPEG image.")
    return content, extension


def _write_asset(relative: Path, content: bytes) -> str:
    target = (ASSET_ROOT / relative).resolve()
    root = ASSET_ROOT.resolve()
    if root not in target.parents:
        raise ValueError("Asset path escaped the configured asset directory.")
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_suffix(target.suffix + ".tmp")
    temporary.write_bytes(content)
    temporary.replace(target)
    target.chmod(0o644)
    return str(target)


def _caption_text(path: Any) -> str:
    if not path:
        return ""
    try:
        return Path(path).read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        return ""


def config(cursor: Any) -> dict[str, Any]:
    accounts = data.rows(
        cursor,
        "SELECT account_id, owner_name, enabled, instagram_enabled, youtube_enabled, "
        "instagram_account_name, youtube_account_name, instagram_user_id, instagram_page_id, "
        "facebook_app_id, youtube_client_id, alert_email_to, "
        "instagram_access_token IS NOT NULL AS instagram_access_token_set, "
        "youtube_refresh_token IS NOT NULL AS youtube_refresh_token_set "
        "FROM clipper.account ORDER BY account_id",
    )
    creators = data.rows(
        cursor,
        f"SELECT {', '.join(CREATOR_FIELDS)} FROM clipper.creator ORDER BY creator_id",
    )
    flows = data.rows(
        cursor,
        f"SELECT {', '.join(FLOW_FIELDS)} FROM clipper.account_creator_flow "
        "ORDER BY account_id, flow_name",
    )
    for row in flows:
        row["instagram_caption_text"] = _caption_text(row.get("instagram_caption_file"))
        row["instagram_cover_set"] = bool(row.get("instagram_cover_image"))
    settings = data.rows(
        cursor, f"SELECT {', '.join(APP_SETTINGS_FIELDS)} FROM clipper.app_settings WHERE id",
    )
    if len(settings) != 1:
        raise RuntimeError("clipper.app_settings must contain exactly one row.")
    return {
        "accounts": accounts,
        "creators": creators,
        "flows": flows,
        "settings": settings[0],
        "schema": SCHEMA,
    }


def save_account(cursor: Any, username: str, payload: Any) -> dict[str, Any]:
    item = account_payload(payload)
    cursor.execute(
        "SELECT row_to_json(a) FROM (SELECT account_id, owner_name, enabled, "
        "instagram_enabled, youtube_enabled, instagram_account_name, youtube_account_name, "
        "instagram_user_id, instagram_page_id, facebook_app_id, youtube_client_id, alert_email_to "
        "FROM clipper.account WHERE account_id=%s) a",
        (item["account_id"],),
    )
    row = cursor.fetchone()
    before = row[0] if row else None
    if before is not None and (active := _active_account_work(cursor, item["account_id"])):
        raise ValueError(f"Cannot edit the account while {active} is active.")

    stored = {name: item[name] for name in ACCOUNT_FIELDS}
    columns = ", ".join(ACCOUNT_FIELDS)
    placeholders = ", ".join(["%s"] * len(ACCOUNT_FIELDS))
    assignments = ", ".join(f"{name}=EXCLUDED.{name}" for name in ACCOUNT_FIELDS if name != "account_id")
    cursor.execute(
        f"INSERT INTO clipper.account ({columns}, status) VALUES ({placeholders}, 'pending') "
        f"ON CONFLICT (account_id) DO UPDATE SET {assignments}",
        tuple(stored[name] for name in ACCOUNT_FIELDS),
    )
    for column in ("instagram_access_token", "youtube_refresh_token"):
        token = item[column]
        if not token:
            continue
        from common.credential_crypto import encrypt_token

        assignments = [f"{column}=%s"]
        values: list[Any] = [encrypt_token(item["account_id"], column, token)]
        if column == "instagram_access_token":
            assignments.extend([
                "instagram_token_type='bearer'", "instagram_token_source='admin'",
                "instagram_updated_at=now()",
            ])
        else:
            assignments.append("youtube_updated_at=now()")
        cursor.execute(
            f"UPDATE clipper.account SET {', '.join(assignments)} WHERE account_id=%s",
            (*values, item["account_id"]),
        )
    for name, parameter in (
        ("facebook_app_secret", "facebook-app-secret"),
        ("youtube_client_secret", "youtube-client-secret"),
    ):
        value = item[name]
        if not value:
            continue
        import boto3

        boto3.client("ssm", region_name="us-east-2").put_parameter(
            Name=f"/clipper/prod/accounts/{item['account_id']}/{parameter}",
            Value=value, Type="SecureString", Overwrite=True,
        )
    after = dict(stored)
    after["instagram_access_token_set"] = bool(item["instagram_access_token"]) or bool(
        before and "instagram_access_token" in before
    )
    after["youtube_refresh_token_set"] = bool(item["youtube_refresh_token"]) or bool(
        before and "youtube_refresh_token" in before
    )
    after["facebook_app_secret_set"] = bool(item["facebook_app_secret"])
    after["youtube_client_secret_set"] = bool(item["youtube_client_secret"])
    _audit(cursor, username, "save_account", before, after)
    return after


def save_creator(cursor: Any, username: str, payload: Any) -> dict[str, Any]:
    item = creator_payload(payload)
    cursor.execute(
        f"SELECT {', '.join(CREATOR_FIELDS)} FROM clipper.creator WHERE creator_id=%s",
        (item["creator_id"],),
    )
    existing = cursor.fetchone()
    before = dict(zip(CREATOR_FIELDS, existing)) if existing else None
    if before is not None and (active := _active_creator_work(cursor, item["creator_id"])):
        raise ValueError(f"Cannot edit creator state while {active} is active.")
    content, extension = _decode_upload(item.get("kick_branding_upload"), "kick_branding_upload")
    if content:
        item["kick_branding_path"] = _write_asset(
            Path("creators") / f"{_safe_asset_slug(item['streamer_name'])}{extension}", content,
        )
    elif before:
        item["kick_branding_path"] = before["kick_branding_path"]
    columns = ", ".join(CREATOR_FIELDS)
    placeholders = ", ".join(["%s"] * len(CREATOR_FIELDS))
    assignments = ", ".join(f"{name}=EXCLUDED.{name}" for name in CREATOR_FIELDS if name != "creator_id")
    cursor.execute(
        f"INSERT INTO clipper.creator ({columns}) VALUES ({placeholders}) "
        f"ON CONFLICT (creator_id) DO UPDATE SET {assignments}",
        tuple(item[name] for name in CREATOR_FIELDS),
    )
    after = {name: item[name] for name in CREATOR_FIELDS}
    _audit(cursor, username, "save_creator", before, after)
    return after


def save_creators_bulk(cursor: Any, username: str, payload: Any) -> dict[str, Any]:
    if not isinstance(payload, dict) or not isinstance(payload.get("creators"), list):
        raise ValueError("Bulk creator input must contain a creators list.")
    result = [save_creator(cursor, username, item) for item in payload["creators"]]
    return {"created": result}


def save_flow(cursor: Any, username: str, payload: Any) -> dict[str, Any]:
    item = flow_payload(payload)
    account, creator, flow_name = item["account_id"], item["creator_id"], item["flow_name"]
    cursor.execute(
        f"SELECT {', '.join(FLOW_FIELDS)} FROM clipper.account_creator_flow "
        "WHERE account_id=%s AND flow_name=%s",
        (account, flow_name),
    )
    existing = cursor.fetchone()
    before = dict(zip(FLOW_FIELDS, existing)) if existing else None
    disabled = [
        platform for platform, enabled in (
            ("instagram", item["instagram_enabled"]), ("youtube", item["youtube_enabled"]),
        ) if not enabled
    ]
    if disabled:
        cursor.execute(
            "SELECT run_id FROM clipper.clip WHERE account_id=%s AND creator_id=%s "
            "AND flow_name=%s AND platform=ANY(%s) "
            "AND stage IN ('source','ai','editor','publisher','publishing') LIMIT 1",
            (account, creator, flow_name, disabled),
        )
        active = cursor.fetchone()
        if active:
            raise ValueError(f"Cannot disable the flow while {active[0]} is active.")

    flow_asset_dir = Path("flows") / account / flow_name
    caption = item["instagram_caption_text"]
    if item["generate_caption_ai"]:
        item["instagram_caption_file"] = None
        caption = ""
    elif caption:
        item["instagram_caption_file"] = _write_asset(flow_asset_dir / "instagram-caption.txt", caption.encode())
    else:
        item["instagram_caption_file"] = None
    cover, extension = _decode_upload(item.get("instagram_cover_upload"), "instagram_cover_upload", jpeg_only=True)
    if cover:
        item["instagram_cover_image"] = _write_asset(
            flow_asset_dir / f"instagram-cover{extension}", cover,
        )
    elif before:
        item["instagram_cover_image"] = before.get("instagram_cover_image")
    else:
        item["instagram_cover_image"] = None

    columns = ", ".join(FLOW_FIELDS)
    values = ", ".join(["%s"] * len(FLOW_FIELDS))
    assignments = ", ".join(
        f"{name}=EXCLUDED.{name}" for name in FLOW_FIELDS if name not in {"account_id", "flow_name"}
    ) + ", updated_at=now()"
    cursor.execute(
        f"INSERT INTO clipper.account_creator_flow ({columns}) VALUES ({values}) "
        f"ON CONFLICT (account_id, flow_name) DO UPDATE SET {assignments}",
        tuple(item[name] for name in FLOW_FIELDS),
    )
    for platform in disabled:
        cursor.execute(
            "UPDATE clipper.clip SET stage = 'skipped', error = %s, updated_at = now() "
            "WHERE account_id=%s AND creator_id=%s AND flow_name=%s AND platform=%s "
            "AND stage IN ('pending','queued') AND execution_owner IS NULL",
            ("Flow disabled in the Clipper admin UI.", account, creator, flow_name, platform),
        )
    after = {name: item[name] for name in FLOW_FIELDS}
    after["instagram_caption_text"] = caption
    after["instagram_cover_set"] = bool(after["instagram_cover_image"])
    _audit(cursor, username, "save_flow", before, after)
    return after


def save_settings(cursor: Any, username: str, payload: Any) -> dict[str, Any]:
    item = settings_payload(payload)
    cursor.execute(f"SELECT row_to_json(s) FROM clipper.app_settings s WHERE id")
    row = cursor.fetchone()
    if row is None:
        raise RuntimeError("clipper.app_settings must contain exactly one row.")
    before = row[0]
    cursor.execute(
        "SELECT run_id FROM clipper.clip "
        "WHERE stage IN ('source','ai','editor','publisher','publishing') LIMIT 1",
    )
    active = cursor.fetchone()
    if active:
        raise ValueError(f"Cannot edit app settings while {active[0]} is active.")
    assignments = ", ".join(f"{name}=%s" for name in APP_SETTINGS_FIELDS)
    cursor.execute(
        f"UPDATE clipper.app_settings SET {assignments} WHERE id",
        tuple(item[name] for name in APP_SETTINGS_FIELDS),
    )
    if cursor.rowcount != 1:
        raise RuntimeError("The app settings row changed while it was being updated.")
    _audit(cursor, username, "save_settings", before, item)
    return item


def delete_account(cursor: Any, username: str, payload: Any) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise ValueError("Delete account payload must be an object.")
    account = _identifier(payload.get("account_id"), "account_id")
    cursor.execute(
        "SELECT (SELECT count(*) FROM clipper.account_creator_flow WHERE account_id=%s), "
        "(SELECT count(*) FROM clipper.clip WHERE account_id=%s)",
        (account, account),
    )
    flows, runs = cursor.fetchone()
    if flows or runs:
        raise ValueError(f"Cannot delete account {account}; it has {flows} flow(s) and {runs} run(s).")
    cursor.execute("SELECT row_to_json(a) FROM clipper.account a WHERE account_id=%s", (account,))
    row = cursor.fetchone()
    if row is None:
        raise ValueError("Account does not exist.")
    cursor.execute("DELETE FROM clipper.account WHERE account_id=%s", (account,))
    after = {"account_id": account, "deleted": True}
    _audit(cursor, username, "delete_account", row[0], after)
    return after


def delete_creator(cursor: Any, username: str, payload: Any) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise ValueError("Delete creator payload must be an object.")
    creator = _identifier(payload.get("creator_id"), "creator_id")
    cursor.execute(
        "SELECT (SELECT count(*) FROM clipper.account_creator_flow WHERE creator_id=%s), "
        "(SELECT count(*) FROM clipper.clip WHERE creator_id=%s)",
        (creator, creator),
    )
    flows, runs = cursor.fetchone()
    if flows or runs:
        raise ValueError(f"Cannot delete creator {creator}; it has {flows} flow(s) and {runs} run(s).")
    cursor.execute("SELECT row_to_json(c) FROM clipper.creator c WHERE creator_id=%s", (creator,))
    row = cursor.fetchone()
    if row is None:
        raise ValueError("Creator does not exist.")
    cursor.execute("DELETE FROM clipper.creator WHERE creator_id=%s", (creator,))
    after = {"creator_id": creator, "deleted": True}
    _audit(cursor, username, "delete_creator", row[0], after)
    return after


def delete_flow(cursor: Any, username: str, payload: Any) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise ValueError("Delete flow payload must be an object.")
    account = _identifier(payload.get("account_id"), "account_id")
    flow_name = _identifier(payload.get("flow_name"), "flow_name")
    creator = _identifier(payload.get("creator_id"), "creator_id")
    cursor.execute(
        "SELECT count(*) FROM clipper.clip WHERE account_id=%s AND flow_name=%s",
        (account, flow_name),
    )
    runs = cursor.fetchone()[0]
    if runs:
        raise ValueError(f"Cannot delete flow {account}/{flow_name}; it has {runs} run(s).")
    cursor.execute(
        "SELECT row_to_json(f) FROM clipper.account_creator_flow f "
        "WHERE account_id=%s AND flow_name=%s",
        (account, flow_name),
    )
    row = cursor.fetchone()
    if row is None:
        raise ValueError("Flow does not exist.")
    cursor.execute(
        "DELETE FROM clipper.account_creator_flow WHERE account_id=%s AND flow_name=%s",
        (account, flow_name),
    )
    after = {"account_id": account, "creator_id": creator, "flow_name": flow_name, "deleted": True}
    _audit(cursor, username, "delete_flow", row[0], after)
    return after
