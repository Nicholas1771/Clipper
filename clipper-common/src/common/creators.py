from __future__ import annotations

from contextvars import ContextVar
from dataclasses import dataclass, fields, replace
from pathlib import Path
from typing import Any

active_creator_name: ContextVar[str] = ContextVar("active_creator_name", default="")
_REPO_ROOT = Path(__file__).resolve().parents[3]


@dataclass(frozen=True)
class Creator:
    name: str
    instagram_posts_per_day: int
    youtube_posts_per_day: float
    settings: dict[str, str]
    flow_name: str = ""
    instagram_min_posts_per_day: int = 0
    youtube_min_posts_per_day: float = 0
    instagram_start_hour: int = 10
    instagram_end_hour: int = 22
    youtube_start_hour: int = 8
    youtube_end_hour: int = 20
    min_gap_minutes: int = 60
    youtube_source_mode: str = "shared"
    youtube_source_days: int = 7

    @property
    def display_name(self) -> str:
        return self.settings["STREAMER_NAME"]


def creators_from_config(items: list[dict[str, Any]]) -> tuple[Creator, ...]:
    return tuple(
        Creator(
            item["id"],
            item["instagram_posts_per_day"],
            float(item["youtube_posts_per_day"]),
            item["settings"],
            item.get("flow_name", item["id"]),
            item.get("instagram_min_posts_per_day", 0),
            float(item.get("youtube_min_posts_per_day", 0)),
            item.get("instagram_start_hour", 10),
            item.get("instagram_end_hour", 22),
            item.get("youtube_start_hour", 8),
            item.get("youtube_end_hour", 20),
            item.get("min_gap_minutes", 60),
            item.get("youtube_source_mode", "shared"),
            item.get("youtube_source_days", 7),
        )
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
    return {
        "name": creator.name, "flow_name": creator.flow_name or creator.name,
        "display_name": creator.display_name, "settings": creator.settings,
    }


def creator_for_run(creators: tuple[Creator, ...], run: dict[str, Any] | None) -> Creator:
    creator_id = run["creator_id"] if run else ""
    flow_name = run.get("flow_name") if run else ""
    creator = next((
        creator for creator in creators
        if creator.name == creator_id and (not flow_name or creator.flow_name == flow_name)
    ), None)
    if creator is None and run and not creator_id and len(creators) == 1:
        creator = creators[0]
    if creator is None:
        raise RuntimeError(f"Run {run['run_id'] if run else '<unknown>'} has no configured creator.")
    return creator


def read_creator(creators: tuple[Creator, ...], run_dir: Path) -> dict[str, Any]:
    """The configured creator of the run that owns a queue folder."""
    from common.run_store import run_for_folder

    return creator_payload(creator_for_run(creators, run_for_folder(run_dir)))


def config_for_creator(config: Any, payload: dict[str, Any]) -> Any:
    """Apply a creator's settings, without changing shared process configuration."""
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
            elif isinstance(current, Path) and value:
                updates[field] = Path(value)
    overlay = settings.get("OVERLAY_IMAGE_PATH")
    path = (_REPO_ROOT / overlay) if overlay else None
    for field in ("overlay_image_path", "overlay_reference_image_path"):
        # A creator without branding must not inherit an overlay from the process configuration.
        if field in names:
            updates[field] = path
    for key in ("instagram_caption_file", "instagram_cover_image"):
        if key in names:
            raw = settings.get(key.upper(), "")
            updates[key] = Path(raw) if raw else None
    queue_dir = settings.get("QUEUE_DIR")
    if queue_dir:
        path = _REPO_ROOT / queue_dir
        for field in ("queue_dir", "output_dir"):
            if field in names:
                updates[field] = path
    return replace(config, **updates)


def config_for_run(config: Any, run_dir: Path) -> Any:
    return config_for_creator(config, read_creator(config.creators, run_dir))
