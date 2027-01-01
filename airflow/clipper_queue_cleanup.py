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
from common.run_store import ACTIVE_STAGES, folder_runs
from common.runtime import load_runtime

logger = logging.getLogger(__name__)

RUN_NAME = re.compile(r"(\d{8}_\d{6})_")
IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png"}


class NoReplayBoundary(RuntimeError):
    """The account has no successful YouTube replay yet, so all of its videos are retained."""


def _replay_rows(account: str) -> list[tuple[date, str | None, str]]:
    connection = connect_state_db()
    try:
        with connection, connection.cursor() as cursor:
            cursor.execute(
                "SELECT local_date, queue_run_dir, stage FROM clipper.clip "
                "WHERE account_id = %s AND kind = 'youtube_replay'",
                (account,),
            )
            return cursor.fetchall()
    finally:
        connection.close()


def _replay_boundary(account: str) -> tuple[set[str], date]:
    """Folders the latest replay day uses, and the day of the last successful replay."""
    rows = _replay_rows(account)
    published = [day for day, _, stage in rows if stage == "published"]
    if not published:
        raise NoReplayBoundary("There is no successful YouTube replay; retaining all videos.")
    assigned = [(day, folder) for day, folder, _ in rows if folder]
    latest_assigned = max((day for day, _ in assigned), default=None)
    return {Path(folder).name for day, folder in assigned if day == latest_assigned}, max(published)


def _unresolved_runs(account: str) -> set[str]:
    """Run folders that a pipeline is still using, or whose publish outcome is unknown."""
    connection = connect_state_db()
    try:
        with connection, connection.cursor() as cursor:
            cursor.execute(
                "SELECT queue_run_dir FROM clipper.clip WHERE account_id = %s AND queue_run_dir IS NOT NULL "
                "AND stage = ANY(%s)",
                (account, ["pending", *ACTIVE_STAGES, "publish_uncertain"]),
            )
            return {Path(row[0]).name for row in cursor.fetchall()}
    finally:
        connection.close()


def _check_queue(queue: Path, now: datetime) -> Path:
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("Retention time must have a timezone.")
    if queue.is_symlink() or not queue.is_dir():
        raise ValueError(f"Queue is not a real directory: {queue}")
    archives = [queue / "Archive", *queue.glob("*/Archive")]
    if not any(path.is_dir() and not path.is_symlink() for path in archives):
        raise ValueError(f"Archive is not a real directory below: {queue}")
    return queue


def _subdirectories(folder: Path) -> list[Path]:
    return sorted(path for path in folder.iterdir() if path.is_dir() and not path.is_symlink())


def _run_directories(queue: Path, folder_name: str) -> list[Path]:
    directories = [queue / folder_name, *queue.glob(f"*/{folder_name}")]
    return sorted(
        run
        for folder in directories if folder.is_dir() and not folder.is_symlink()
        for run in _subdirectories(folder)
    )


def _published_at(account: str) -> dict[str, datetime]:
    """When each published run's queue folder was posted."""
    return {
        name: run["published_at"] for name, run in folder_runs(account).items()
        if run["stage"] == "published" and run["published_at"] is not None
    }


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
    _check_queue(queue, now)
    protected, latest = _replay_boundary(account)
    cutoff = now - timedelta(days=keep_days)
    published = _published_at(account)
    files = size = 0
    for run in _run_directories(queue, "Archive"):
        if run.name in protected:
            continue
        timestamp = published.get(run.name)
        if timestamp is None or timestamp > cutoff or timestamp.astimezone(tz).date() > latest:
            continue
        for folder in ("source", "editor"):
            directory = run / folder
            if directory.is_symlink() or not directory.is_dir():
                continue
            for media in sorted(directory.glob("*.mp4")):
                # Replay clips can be assigned while this runs.
                protected, latest = _replay_boundary(account)
                if run.name in protected or timestamp.astimezone(tz).date() > latest:
                    break
                removed = _remove_file(media)
                files += bool(removed)
                size += removed
    return files, size


def remove_frame_images(queue: Path, account: str, *, now: datetime, keep_days: int) -> tuple[int, int]:
    _check_queue(queue, now)
    cutoff = now - timedelta(days=keep_days)
    published = _published_at(account)
    files = size = 0
    for run in _run_directories(queue, "Archive"):
        timestamp = published.get(run.name)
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
    published = {name for name, run in folder_runs(account).items() if run["stage"] == "published"}
    candidates = _subdirectories(queue) + _run_directories(queue, "processing")
    for creator in _subdirectories(queue):
        candidates += _subdirectories(creator)
    candidates = list(dict.fromkeys(candidates))
    folders = size = 0
    for run in candidates:
        match = RUN_NAME.match(run.name)
        if not match or run.name in unresolved:
            continue
        if datetime.strptime(match[1], "%Y%m%d_%H%M%S").replace(tzinfo=tz) > cutoff:
            continue
        if run.name in published:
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
