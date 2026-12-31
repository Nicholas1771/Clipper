from __future__ import annotations

import json
import time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from clippublisher.config import AppConfig
from clippublisher.models import QueueItem
from common.job import current_account
from common.run_state_store import load_queue_state, save_queue_state, save_stage_state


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


def _read_queue_state(run_dir: Path) -> dict:
    return load_queue_state(current_account(), run_dir.name)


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

    items: list[QueueItem] = []
    for child in sorted(config.queue_dir.iterdir(), key=lambda path: (path.stat().st_mtime, path.name), reverse=True):
        if not child.is_dir():
            continue
        if child.name in {"processing", "Archive", "Test", "source"}:
            continue

        state = _read_queue_state(child)
        if not state:
            continue
        if state.get("phase") != "edited":
            continue

        if state.get("phase") == "edited" and not (child / "editor").exists():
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


def claim_item(config: AppConfig, item: QueueItem) -> QueueItem:
    # Claimed in place: flipping the phase hides the item from discovery, so it is never picked twice.
    updated_run_dir = item.run_dir
    new_manifest = item.manifest_path
    new_video = item.video_path
    account_id = current_account()
    payload = load_queue_state(account_id, updated_run_dir.name)
    payload["phase"] = "published"
    payload["updated_at"] = time.time()
    save_queue_state(account_id, updated_run_dir.name, "published", payload)

    save_stage_state(
        account_id,
        updated_run_dir.name,
        "publisher",
        "claimed",
        {
            "phase": "publishing",
            "updated_at": datetime.now(ZoneInfo(config.timezone_name)).isoformat(),
            "run_dir": updated_run_dir.name,
            "clip_id": item.clip_id,
        },
    )

    update_scheduler_publish_state(config, "publishing")
    return QueueItem(
        run_dir=updated_run_dir,
        manifest_path=new_manifest,
        video_path=new_video,
        clip_id=item.clip_id,
        caption=item.caption,
        author_handle=item.author_handle,
        description=item.description,
        youtube_title=item.youtube_title,
        youtube_description=item.youtube_description,
        transcript=item.transcript,
    )


def update_scheduler_publish_state(config: AppConfig, phase: str) -> None:
    account_id = current_account()
    now = datetime.now(ZoneInfo(config.timezone_name))
    save_stage_state(
        account_id,
        "scheduler",
        "scheduler",
        phase,
        {
            "date": now.date().isoformat(),
            "phase": phase,
            "next_stage": "publish" if phase == "publishing" else "schedule_next",
            "updated_at": now.isoformat(),
        },
    )
