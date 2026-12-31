from __future__ import annotations

import json
import time
from pathlib import Path

from clippublisher.config import AppConfig
from clippublisher.models import QueueItem
from common import run_store


def _read_manifest(manifest_path: Path) -> dict:
    if not manifest_path.exists():
        return {}
    try:
        data = json.loads(manifest_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return {}
    return data if isinstance(data, dict) else {}


def _read_text(path: Path) -> str:
    return path.read_text(encoding="utf-8").strip() if path.exists() else ""


def _ready_video_path(run_dir: Path) -> Path | None:
    editor_dir = run_dir / "editor"
    if editor_dir.exists():
        candidates = sorted(editor_dir.glob("*.mp4"), key=lambda path: path.name)
        if candidates:
            return candidates[0]
    candidates = sorted(run_dir.glob("*.mp4"), key=lambda path: path.name)
    return candidates[0] if candidates else None


def _ready_manifest_path(run_dir: Path) -> Path | None:
    source_dir = run_dir / "source"
    if source_dir.exists():
        candidates = sorted(source_dir.glob("*.json"), key=lambda path: path.name)
        if candidates:
            return candidates[0]
    candidates = sorted(run_dir.glob("*.json"), key=lambda path: path.name)
    return candidates[0] if candidates else None


def build_queue_item(run_dir: Path, *, use_ai_summary: bool = False) -> QueueItem | None:
    """Build a QueueItem (manifest, video and publish metadata) for a run directory, whatever its phase."""
    manifest_path = _ready_manifest_path(run_dir)
    video_path = _ready_video_path(run_dir)
    if manifest_path is None or video_path is None:
        return None

    data = _read_manifest(manifest_path)
    clip_id = str(data.get("clip_id") or run_dir.name)
    author_handle = str(data.get("author_handle") or "unknown")
    text = str(data.get("text") or "")
    caption = text.strip() or f"{author_handle} clip"
    caption_file = run_dir / "editor" / "caption.txt"
    if caption_file.exists():
        caption = caption_file.read_text(encoding="utf-8").strip() or caption
    description = ""
    description_file = run_dir / "editor" / "description.txt"
    if description_file.exists():
        description = description_file.read_text(encoding="utf-8").strip()
    if use_ai_summary and not description:
        description = _read_text(run_dir / "ai" / "summary.txt")
    youtube_title = _read_text(run_dir / "editor" / "youtube_title.txt")
    youtube_description = _read_text(run_dir / "editor" / "youtube_description.txt")
    transcript = _read_text(run_dir / "ai" / "transcript.txt")
    return QueueItem(
        run_dir=run_dir,
        manifest_path=manifest_path,
        video_path=video_path,
        clip_id=clip_id,
        caption=caption,
        author_handle=author_handle,
        description=description,
        youtube_title=youtube_title,
        youtube_description=youtube_description,
        transcript=transcript,
    )


def discover_queue_items(config: AppConfig) -> list[QueueItem]:
    config.queue_dir.mkdir(parents=True, exist_ok=True)

    runs = run_store.folder_runs()
    items: list[QueueItem] = []
    for child in sorted(config.queue_dir.iterdir(), key=lambda path: (path.stat().st_mtime, path.name), reverse=True):
        if not child.is_dir():
            continue
        if child.name in {"processing", "Archive", "Test", "source"}:
            continue

        if runs.get(child.name, {}).get("stage") != "publisher" or not (child / "editor").exists():
            continue

        item = build_queue_item(child)
        if item is not None:
            items.append(item)
    return items


def is_item_ready(path: Path, required_stability_seconds: int, *, now: float | None = None) -> bool:
    if not path.exists():
        return False

    manifest_path = _ready_manifest_path(path)
    video_path = _ready_video_path(path)
    if manifest_path is None or video_path is None:
        return False

    stable_since = min(manifest_path.stat().st_mtime, video_path.stat().st_mtime)
    for candidate in (manifest_path, video_path):
        if not candidate.exists():
            return False

    return stable_since + required_stability_seconds <= (time.time() if now is None else now)
