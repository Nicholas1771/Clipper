from __future__ import annotations

from contextvars import ContextVar
from dataclasses import dataclass, fields, replace
from pathlib import Path
from typing import Any

from common.job import current_account

active_creator_name: ContextVar[str] = ContextVar("active_creator_name", default="")
_REPO_ROOT = Path(__file__).resolve().parents[3]


@dataclass(frozen=True)
class Creator:
    name: str
    instagram_posts_per_day: int
    youtube_posts_per_day: float
    settings: dict[str, str]

    @property
    def display_name(self) -> str:
        return self.settings["STREAMER_NAME"]


def creators_from_config(items: list[dict[str, Any]]) -> tuple[Creator, ...]:
    return tuple(
        Creator(item["id"], item["instagram_posts_per_day"], float(item["youtube_posts_per_day"]), item["settings"])
        for item in items
    )


def parse_bool(value: str) -> bool:
    normalized = value.strip().lower()
    if normalized not in {"true", "false"}:
        raise ValueError(f"Invalid boolean value: {value}")
    return normalized == "true"


def parse_csv(value: str) -> list[str]:
    return [item.strip() for item in value.split(",") if item.strip()]


def creator_payload(creator: Creator) -> dict[str, Any]:
    return {"name": creator.name, "display_name": creator.display_name, "settings": creator.settings}


def read_creator(run_dir: Path) -> dict[str, Any]:
    from common.run_state_store import load_queue_state

    payload = load_queue_state(current_account(), run_dir.name).get("creator_snapshot")
    if not isinstance(payload, dict) or not isinstance(payload.get("settings"), dict):
        raise RuntimeError(f"PostgreSQL creator metadata is missing or invalid for run {run_dir.name}.")
    return payload


def config_for_creator(config: Any, payload: dict[str, Any]) -> Any:
    """Apply the queued creator snapshot, without changing shared process configuration."""
    settings = payload.get("settings", {})
    active_creator_name.set(str(payload.get("display_name") or ""))
    if not settings:
        return config
    names = {field.name for field in fields(config)}
    updates: dict[str, Any] = {}
    for key, value in settings.items():
        field = key.lower()
        if field in names:
            current = getattr(config, field)
            if isinstance(current, bool):
                updates[field] = parse_bool(value)
            elif isinstance(current, int):
                updates[field] = int(value)
            elif isinstance(current, list):
                updates[field] = parse_csv(value)
            elif isinstance(current, str):
                updates[field] = value.lstrip("#") if field in {"source_hashtag", "streamer_hashtag"} else value
    overlay = settings.get("OVERLAY_IMAGE_PATH")
    path = (_REPO_ROOT / overlay) if overlay else None
    for field in ("overlay_image_path", "overlay_reference_image_path"):
        # A creator without branding must not inherit an overlay from the process configuration.
        if field in names:
            updates[field] = path
    return replace(config, **updates)


def config_for_run(config: Any, run_dir: Path) -> Any:
    return config_for_creator(config, read_creator(run_dir))
