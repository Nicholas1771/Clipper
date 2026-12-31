"""Each run is one row of clipper.clip_runs; `stage` says where it is."""
from __future__ import annotations

from datetime import date, datetime
import logging
from pathlib import Path
from typing import Any

from common import db
from common.job import current_account, current_job

logger = logging.getLogger(__name__)

# pending -> queued -> source -> ai -> editor -> publisher -> publishing -> published
STAGES = (
    "pending", "queued", "source", "ai", "editor", "publisher", "publishing",
    "published", "skipped", "failed", "publish_uncertain",
)
# Claimed by a pipeline execution and not finished.
WORKING_STAGES = ("source", "ai", "editor", "publisher", "publishing")
ACTIVE_STAGES = ("queued", *WORKING_STAGES)
# A YouTube run that got this far has used its clip: it is never posted to YouTube again.
USED_STAGES = ("publishing", "published", "failed", "publish_uncertain")

COLUMNS = (
    "run_id", "account_id", "local_date", "slot_key", "slot_at", "kind", "stage", "platforms",
    "creator_id", "creator_name", "queue_run_dir", "clip_id", "media_id", "post_url", "published_at", "error",
)
UPDATABLE = frozenset({
    "stage", "queue_run_dir", "clip_id", "media_id", "post_url", "published_at", "error",
    "creator_id", "creator_name",
})
_SELECT = "SELECT " + ", ".join(
    "local_date::text" if column == "local_date" else column for column in COLUMNS
) + " FROM clipper.clip_runs"


def _query(where: str, params: tuple) -> list[dict[str, Any]]:
    connection = db.connect()
    try:
        with connection, connection.cursor() as cursor:
            cursor.execute(f"{_SELECT} WHERE {where}", params)
            return [dict(zip(COLUMNS, row)) for row in cursor.fetchall()]
    finally:
        connection.close()


def get_run(run_id: str) -> dict[str, Any] | None:
    rows = _query("run_id = %s", (run_id,))
    return rows[0] if rows else None


def current_run() -> dict[str, Any]:
    """The run this process was started for."""
    run_id = current_job().run_id
    if not run_id:
        raise RuntimeError("No pipeline run is selected for this process.")
    run = get_run(run_id)
    if run is None or run["account_id"] != current_account():
        raise RuntimeError(f"Run {run_id} does not belong to the selected account.")
    return run


def folder_runs(account: str | None = None) -> dict[str, dict[str, Any]]:
    """Runs that made a queue folder, by folder name, which stays the same when the folder is archived."""
    rows = _query(
        "account_id = %s AND kind = 'clip' AND queue_run_dir IS NOT NULL ORDER BY created_at, run_id",
        (account or current_account(),),
    )
    return {Path(row["queue_run_dir"]).name: row for row in rows}


def run_for_folder(run_dir: Path) -> dict[str, Any] | None:
    return folder_runs().get(run_dir.name)


def used_youtube_runs(account: str) -> list[dict[str, Any]]:
    """Every run whose clip went to YouTube, or was tried."""
    return _query(
        "account_id = %s AND platforms ? 'youtube' AND clip_id IS NOT NULL AND stage = ANY(%s) ORDER BY slot_at",
        (account, list(USED_STAGES)),
    )


def replay_runs(account: str, day: date) -> list[dict[str, Any]]:
    """One day's YouTube replay slots. The clip to repost is in clip_id and queue_run_dir."""
    return _query(
        "account_id = %s AND local_date = %s AND kind = 'youtube_replay' ORDER BY slot_at, run_id", (account, day),
    )


def assign_replay_clips(picks: dict[str, dict[str, str] | None]) -> None:
    """Give each open replay slot its clip, or skip it when there is none, in one transaction."""
    connection = db.connect()
    try:
        with connection, connection.cursor() as cursor:
            for run_id, pick in picks.items():
                if pick is None:
                    cursor.execute(
                        "UPDATE clipper.clip_runs SET stage = 'skipped', updated_at = now(), "
                        "error = 'No eligible clip was assigned to this YouTube replay slot.' "
                        "WHERE run_id = %s AND stage IN ('pending', 'queued') AND clip_id IS NULL",
                        (run_id,),
                    )
                else:
                    cursor.execute(
                        "UPDATE clipper.clip_runs SET clip_id = %s, queue_run_dir = %s, creator_id = %s, "
                        "creator_name = %s, updated_at = now() "
                        "WHERE run_id = %s AND stage IN ('pending', 'queued') AND clip_id IS NULL",
                        (pick["clip_id"], pick["queue_run_dir"], pick["creator_id"], pick["creator_name"], run_id),
                    )
    finally:
        connection.close()


def release_clip(run_id: str) -> None:
    """Take an unposted clip off a run so that it stays eligible."""
    connection = db.connect()
    try:
        with connection, connection.cursor() as cursor:
            cursor.execute(
                "UPDATE clipper.clip_runs SET clip_id = NULL, queue_run_dir = NULL, updated_at = now() "
                "WHERE run_id = %s",
                (run_id,),
            )
    finally:
        connection.close()


def update_run(run_id: str, **changes: Any) -> None:
    unknown = set(changes) - UPDATABLE
    if unknown:
        raise ValueError(f"Unsupported run columns: {', '.join(sorted(unknown))}.")
    if changes.get("stage") is not None and changes["stage"] not in STAGES:
        raise ValueError("Invalid run stage.")
    changes = {column: value for column, value in changes.items() if value is not None}
    if "error" in changes:
        changes["error"] = changes["error"][:1000]
    assignments = ", ".join(["updated_at = now()", *(f"{column} = %s" for column in changes)])
    connection = db.connect()
    try:
        with connection, connection.cursor() as cursor:
            cursor.execute(
                f"UPDATE clipper.clip_runs SET {assignments} WHERE run_id = %s", (*changes.values(), run_id),
            )
            if cursor.rowcount != 1:
                raise ValueError("Clip run does not exist.")
    finally:
        connection.close()


def save_post(run_id: str, media_id: str, post_url: str, published_at: datetime, **creator: str | None) -> None:
    """Record where an upload ended up. Never raises: accounting must not turn a successful post into a failure."""
    try:
        update_run(run_id, media_id=media_id or None, post_url=post_url or None, published_at=published_at, **creator)
    except Exception:
        logger.exception("Could not record the published post of run %s.", run_id)
