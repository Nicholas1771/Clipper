from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
import re

from clipsourcer.models import ClipCandidate
from common.job import current_account
from common.seen_store import load_seen_ids as load_account_seen_ids


def load_seen_ids() -> set[str]:
    return load_account_seen_ids(current_account())


def slugify(value: str) -> str:
    collapsed = re.sub(r"[^a-zA-Z0-9_-]+", "-", value).strip("-")
    return collapsed or "clip"


def run_timestamp() -> str:
    return datetime.now().strftime("%Y%m%d_%H%M%S")


def unique_run_dir(output_dir: Path, name: str) -> Path:
    output_dir.mkdir(parents=True, exist_ok=True)
    candidate = output_dir / name
    suffix = 1
    while candidate.exists():
        candidate = output_dir / f"{name}_{suffix}"
        suffix += 1
    return candidate


def build_clip_base_path(output_dir: Path, candidate: ClipCandidate, *, source_name: str = "source") -> Path:
    del source_name
    output_dir.mkdir(parents=True, exist_ok=True)
    author_slug = slugify(candidate.author_handle)
    clip_marker = f"_{candidate.clip_id}"

    for child in output_dir.iterdir():
        if not child.is_dir():
            continue
        if author_slug in child.name and clip_marker in child.name:
            return child / f"{author_slug}_{candidate.clip_id}"

    run_dir = unique_run_dir(output_dir, f"{run_timestamp()}_{author_slug}_{candidate.clip_id}")
    run_dir.mkdir(parents=True, exist_ok=True)
    return run_dir / f"{author_slug}_{candidate.clip_id}"


def write_manifest(output_dir: Path, candidate: ClipCandidate, score: float, downloaded_video_path: Path | None = None) -> Path:
    if downloaded_video_path is not None:
        manifest_dir = downloaded_video_path.parent
        manifest_path = manifest_dir / f"{downloaded_video_path.stem}.json"
    else:
        manifest_path = build_clip_base_path(output_dir, candidate).with_suffix(".json")
    payload = {
        "clip_id": candidate.clip_id,
        "url": candidate.url,
        "text": candidate.text,
        "author_handle": candidate.author_handle,
        "hashtags": candidate.hashtags,
        "created_at": candidate.created_at.isoformat(),
        "engagement": {
            "plays": candidate.plays,
            "likes": candidate.likes,
            "shares": candidate.shares,
            "comments": candidate.comments,
            "saves": candidate.saves,
        },
        "viral_score": score,
        "provider": "tiktok-litescrape",
        "downloaded_video_path": str(downloaded_video_path) if downloaded_video_path is not None else None,
        "raw_payload": candidate.raw_payload,
    }
    manifest_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return manifest_path


def read_queue_state(run_dir: Path) -> dict:
    from common.run_state_store import load_queue_state

    return load_queue_state(current_account(), run_dir.name)


def write_queue_state(run_dir: Path, *, phase: str, **extra: object) -> None:
    payload = {
        "phase": phase,
        "updated_at": datetime.now(timezone.utc).isoformat(),
        **extra,
    }
    from common.run_state_store import save_queue_state

    save_queue_state(current_account(), run_dir.name, phase, payload)
