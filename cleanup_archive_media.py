from __future__ import annotations

import argparse
import json
import logging
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

logger = logging.getLogger("archive_retention")


def load_object(path: Path) -> dict:
    with path.open(encoding="utf-8") as handle:
        value = json.load(handle)
    if not isinstance(value, dict):
        raise ValueError(f"{path} must contain a JSON object")
    return value


def protected_runs(queue: Path) -> set[Path]:
    path = queue / "youtube_plan.json"
    if not path.exists():
        return set()
    plan = load_object(path)
    entries = plan.get("entries")
    if not isinstance(entries, list):
        raise ValueError(f"{path} has invalid entries")
    protected = set()
    for entry in entries:
        if not isinstance(entry, dict) or not isinstance(entry.get("run_dir"), str):
            raise ValueError(f"{path} has an invalid run reference")
        run = Path(entry["run_dir"])
        if run.is_absolute() or ".." in run.parts:
            raise ValueError(f"{path} has an unsafe run reference")
        protected.add(queue / run)
    return protected


def latest_replay_date(queue: Path) -> date:
    path = queue / "youtube_history.json"
    history = load_object(path)
    entries = history.get("entries")
    if not isinstance(entries, list):
        raise ValueError(f"{path} has invalid entries")
    dates = []
    for entry in entries:
        if not isinstance(entry, dict):
            raise ValueError(f"{path} has an invalid entry")
        if entry.get("status") == "published":
            dates.append(date.fromisoformat(entry["date"]))
    if not dates:
        raise ValueError(f"{path} has no successful replay; retaining all media")
    return max(dates)


def cleanup(queue: Path, retention_days: int, tz: ZoneInfo, *, apply: bool, now: datetime) -> tuple[int, int]:
    if retention_days < 5:
        raise ValueError("retention_days must be at least 5")
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("now must be timezone-aware")
    if queue.is_symlink() or not queue.is_dir():
        raise ValueError(f"Queue is not a real directory: {queue}")
    archive = queue / "Archive"
    if archive.is_symlink() or not archive.is_dir():
        raise ValueError(f"Archive is not a real directory: {archive}")
    latest = latest_replay_date(queue)
    protected = protected_runs(queue)
    cutoff = now - timedelta(days=retention_days)
    files = 0
    size = 0
    for run in sorted(archive.iterdir()):
        if run.is_symlink() or not run.is_dir() or run in protected:
            continue
        state_path = run / "publisher" / "publish_state.json"
        if state_path.is_symlink() or state_path.parent.is_symlink() or not state_path.is_file():
            continue
        try:
            state = load_object(state_path)
            if state.get("phase") != "published" or state.get("status") != "success":
                continue
            published_at = state.get("published_at")
            raw = published_at.get("instagram") if isinstance(published_at, dict) else None
            timestamp = datetime.fromisoformat(raw or state["updated_at"])
            if timestamp.tzinfo is None or timestamp.utcoffset() is None:
                raise ValueError("publish timestamp is not timezone-aware")
        except (OSError, ValueError, KeyError, TypeError) as error:
            logger.warning("Retaining %s: invalid publish state: %s", run, error)
            continue
        if timestamp > cutoff or timestamp.astimezone(tz).date() > latest:
            continue
        for folder in ("source", "editor"):
            directory = run / folder
            if directory.is_symlink() or not directory.is_dir():
                continue
            for media in sorted(directory.glob("*.mp4")):
                if media.is_symlink() or not media.is_file() or media.stat().st_nlink != 1:
                    continue
                # Recheck plan and history immediately before each removal.
                if run in protected_runs(queue) or timestamp.astimezone(tz).date() > latest_replay_date(queue):
                    break
                length = media.stat().st_size
                if apply:
                    media.unlink()
                files += 1
                size += length
                logger.info("%s %s (%d bytes)", "Removed" if apply else "Would remove", media, length)
    return files, size


def main() -> int:
    parser = argparse.ArgumentParser(description="Retain replayable archive media and remove expired published videos.")
    parser.add_argument("--queue-dir", type=Path, action="append", required=True)
    parser.add_argument("--retention-days", type=int, default=5)
    parser.add_argument("--timezone", required=True)
    parser.add_argument("--apply", action="store_true", help="Remove eligible media; default is dry-run.")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    tz = ZoneInfo(args.timezone)
    result = 0
    for queue in args.queue_dir:
        try:
            files, size = cleanup(queue, args.retention_days, tz, apply=args.apply, now=datetime.now(timezone.utc))
            logger.info("%s: %d files, %d bytes %s", queue, files, size, "removed" if args.apply else "eligible")
        except (OSError, ValueError, KeyError, TypeError) as error:
            logger.error("Skipped %s: %s", queue, error)
            result = 1
    return result


if __name__ == "__main__":
    raise SystemExit(main())
