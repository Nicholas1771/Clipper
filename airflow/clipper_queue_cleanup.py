"""Remove expired queue media for the clipper_cleanup DAG. Runs as the queue owner."""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
import logging
from pathlib import Path
import re
import shutil
import sys
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "clipper-common" / "src"))

from clipper_state import active_accounts, connect_state_db, load_retention_days
from common.run_state_store import load_stage_state
from common.runtime import load_runtime

logger = logging.getLogger(__name__)

RUN_NAME = re.compile(r"(\d{8}_\d{6})_")
IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png"}


class NoReplayBoundary(RuntimeError):
    """The account has no successful YouTube replay yet, so all of its videos are retained."""


def _read_replay_state(account: str) -> tuple[object, object]:
    connection = connect_state_db()
    try:
        with connection, connection.cursor() as cursor:
            cursor.execute(
                "SELECT plan_payload, history_payload FROM clipper.youtube_replay_state WHERE account_id = %s",
                (account,),
            )
            row = cursor.fetchone()
        if row is None:
            raise NoReplayBoundary(f"No PostgreSQL replay state exists for {account}.")
        return row[0], row[1]
    finally:
        connection.close()


def _replay_boundary(queue: Path, account: str) -> tuple[set[Path], date]:
    plan, history = _read_replay_state(account)
    protected: set[Path] = set()
    if plan is not None:
        if not isinstance(plan, dict):
            raise RuntimeError("The PostgreSQL replay plan is invalid.")
        entries = plan.get("entries")
        if not isinstance(entries, list):
            raise RuntimeError("The PostgreSQL replay plan has invalid entries.")
        for entry in entries:
            if not isinstance(entry, dict) or not isinstance(entry.get("run_dir"), str):
                raise RuntimeError("The PostgreSQL replay plan has an invalid run reference.")
            run = Path(entry["run_dir"])
            if run.is_absolute() or len(run.parts) != 2 or run.parts[0] not in {"Archive", "processing"} or ".." in run.parts:
                raise RuntimeError("The PostgreSQL replay plan has an unsafe run reference.")
            protected.add(queue / run)
    if not isinstance(history, dict):
        raise RuntimeError("The PostgreSQL replay history is invalid.")
    entries = history.get("entries")
    if not isinstance(entries, list):
        raise RuntimeError("The PostgreSQL replay history has invalid entries.")
    dates = []
    for entry in entries:
        if not isinstance(entry, dict):
            raise RuntimeError("The PostgreSQL replay history has an invalid entry.")
        if entry.get("status") == "published":
            dates.append(date.fromisoformat(entry["date"]))
    if not dates:
        raise NoReplayBoundary("There is no successful YouTube replay; retaining all videos.")
    return protected, max(dates)


def _unresolved_runs(account: str) -> set[str]:
    """Run folders that a pipeline is still using, or whose publish outcome is unknown."""
    connection = connect_state_db()
    try:
        with connection, connection.cursor() as cursor:
            cursor.execute(
                "SELECT queue_run_dir FROM clipper.clip_runs WHERE account_id = %s AND queue_run_dir IS NOT NULL "
                "AND status IN ('pending', 'queued', 'running', 'publishing', 'publish_uncertain')",
                (account,),
            )
            return {Path(row[0]).name for row in cursor.fetchall()}
    finally:
        connection.close()


def _check_queue(queue: Path, now: datetime) -> Path:
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("Retention time must have a timezone.")
    if queue.is_symlink() or not queue.is_dir():
        raise ValueError(f"Queue is not a real directory: {queue}")
    archive = queue / "Archive"
    if archive.is_symlink() or not archive.is_dir():
        raise ValueError(f"Archive is not a real directory: {archive}")
    return archive


def _subdirectories(folder: Path) -> list[Path]:
    return sorted(path for path in folder.iterdir() if path.is_dir() and not path.is_symlink())


def _published_at(account: str, run: Path) -> datetime | None:
    state = load_stage_state(account, run.name, "publisher")
    if state.get("phase") != "published" or state.get("status") != "success":
        return None
    published = state.get("published_at")
    timestamp = datetime.fromisoformat(
        (published.get("instagram") if isinstance(published, dict) else None) or state["updated_at"]
    )
    if timestamp.tzinfo is None or timestamp.utcoffset() is None:
        raise ValueError(f"Publish timestamp is not timezone-aware: {run}")
    return timestamp


def _remove_file(path: Path) -> int:
    if path.is_symlink() or not path.is_file() or path.stat().st_nlink != 1:
        return 0
    length = path.stat().st_size
    path.unlink()
    logger.info("Removed %s (%d bytes)", path, length)
    return length


def remove_published_videos(
    queue: Path, account: str, tz: ZoneInfo, *, now: datetime, keep_days: int,
) -> tuple[int, int]:
    archive = _check_queue(queue, now)
    protected, latest = _replay_boundary(queue, account)
    cutoff = now - timedelta(days=keep_days)
    files = size = 0
    for run in _subdirectories(archive):
        if run in protected:
            continue
        timestamp = _published_at(account, run)
        if timestamp is None or timestamp > cutoff or timestamp.astimezone(tz).date() > latest:
            continue
        for folder in ("source", "editor"):
            directory = run / folder
            if directory.is_symlink() or not directory.is_dir():
                continue
            for media in sorted(directory.glob("*.mp4")):
                # The replay plan can change while this runs.
                protected, latest = _replay_boundary(queue, account)
                if run in protected or timestamp.astimezone(tz).date() > latest:
                    break
                removed = _remove_file(media)
                files += bool(removed)
                size += removed
    return files, size


def remove_frame_images(queue: Path, account: str, *, now: datetime, keep_days: int) -> tuple[int, int]:
    archive = _check_queue(queue, now)
    cutoff = now - timedelta(days=keep_days)
    files = size = 0
    for run in _subdirectories(archive):
        timestamp = _published_at(account, run)
        if timestamp is None or timestamp > cutoff:
            continue
        for image in sorted(run.rglob("*")):
            if image.suffix.lower() in IMAGE_SUFFIXES:
                removed = _remove_file(image)
                files += bool(removed)
                size += removed
    return files, size


def remove_unfinished_runs(
    queue: Path, account: str, tz: ZoneInfo, *, now: datetime, keep_days: int,
) -> tuple[int, int]:
    _check_queue(queue, now)
    cutoff = now - timedelta(days=keep_days)
    unresolved = _unresolved_runs(account)
    candidates = _subdirectories(queue)
    if (queue / "processing").is_dir():
        candidates += _subdirectories(queue / "processing")
    folders = size = 0
    for run in candidates:
        match = RUN_NAME.match(run.name)
        if not match or run.name in unresolved:
            continue
        if datetime.strptime(match[1], "%Y%m%d_%H%M%S").replace(tzinfo=tz) > cutoff:
            continue
        if load_stage_state(account, run.name, "publisher").get("phase") == "published":
            continue
        length = sum(path.stat().st_size for path in run.rglob("*") if path.is_file() and not path.is_symlink())
        shutil.rmtree(run)
        logger.info("Removed unfinished run %s (%d bytes)", run, length)
        folders += 1
        size += length
    return folders, size


def clean_account(queue: Path, account: str, tz: ZoneInfo, *, now: datetime, keep: dict[str, int]) -> None:
    try:
        files, size = remove_published_videos(queue, account, tz, now=now, keep_days=keep["published_video"])
        logger.info("%s: removed %d videos (%d bytes)", account, files, size)
    except NoReplayBoundary as reason:
        logger.info("%s: %s", account, reason)
    files, size = remove_frame_images(queue, account, now=now, keep_days=keep["frame_image"])
    logger.info("%s: removed %d images (%d bytes)", account, files, size)
    folders, size = remove_unfinished_runs(queue, account, tz, now=now, keep_days=keep["unfinished_run"])
    logger.info("%s: removed %d unfinished runs (%d bytes)", account, folders, size)


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    keep = load_retention_days()
    failed = []
    for account in active_accounts():
        try:
            runtime = load_runtime(account)
            clean_account(
                runtime.queue_dir, account, ZoneInfo(runtime.account["timezone"]),
                now=datetime.now(timezone.utc), keep=keep,
            )
        except Exception:
            logger.exception("Queue cleanup failed for %s.", account)
            failed.append(account)
    if failed:
        raise SystemExit(f"Queue cleanup failed for: {', '.join(failed)}")


if __name__ == "__main__":
    main()
