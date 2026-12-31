"""Run operations use clipper.clip rows whose stage is not `rejected`."""
from __future__ import annotations

from contextlib import contextmanager
from datetime import date, datetime
import logging
from pathlib import Path
import re
from typing import Any, Iterator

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

# What a source clip looked like when it was picked.
SOURCE_COLUMNS = (
    "source_clip_id", "source_url", "source_account_name", "source_clip_view_count", "source_likes",
    "source_shares", "source_comments", "source_saves", "source_clip_age_hours", "viral_score",
)
COLUMNS = (
    "run_id", "account_id", "local_date", "slot_key", "slot_at", "kind", "stage", "platform",
    "creator_id", "creator_name", "queue_run_dir", *SOURCE_COLUMNS, "post_id", "post_url", "published_at", "error",
)
UPDATABLE = frozenset({
    "stage", "queue_run_dir", "source_clip_id", "post_id", "post_url", "published_at", "error",
    "creator_id", "creator_name",
})
_SELECT = "SELECT " + ", ".join(
    "local_date::text" if column == "local_date" else column for column in COLUMNS
) + " FROM clipper.clip"
_SOURCE_LIST = ", ".join(SOURCE_COLUMNS)
_RUN_LIST = "run_id, account_id, local_date, slot_key, slot_at, kind, platform, creator_id, creator_name"
_ACCOUNT_ID = re.compile(r"[a-z0-9][a-z0-9_-]{0,47}\Z")
_OWNER = re.compile(r"[a-f0-9]{64}\Z")
_LOCK_ID = 1129072976


@contextmanager
def _transaction() -> Iterator:
    connection = db.connect()
    try:
        with connection, connection.cursor() as cursor:
            yield cursor
    finally:
        connection.close()


@contextmanager
def _locked() -> Iterator:
    """A transaction that no other clip claim or publish can interleave with."""
    with _transaction() as cursor:
        cursor.execute("SELECT pg_advisory_xact_lock(%s)", (_LOCK_ID,))
        yield cursor


def _validate(account: str, source_clip_id: str | None = None) -> None:
    if not isinstance(account, str) or not _ACCOUNT_ID.fullmatch(account):
        raise ValueError("A valid explicit account identifier is required.")
    if source_clip_id is not None and (not isinstance(source_clip_id, str) or not source_clip_id):
        raise ValueError("A nonempty source clip identifier is required.")


def _query(where: str, params: tuple) -> list[dict[str, Any]]:
    with _transaction() as cursor:
        cursor.execute(f"{_SELECT} WHERE stage <> 'rejected' AND {where}", params)
        return [dict(zip(COLUMNS, row)) for row in cursor.fetchall()]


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


# ----- source clips ---------------------------------------------------------

def _require_no_uncertain_publish(cursor: Any, account: str, action: str) -> None:
    cursor.execute(
        "SELECT run_id FROM clipper.clip WHERE account_id = %s AND kind = 'clip' "
        "AND stage = 'publish_uncertain' LIMIT 1",
        (account,),
    )
    if cursor.fetchone() is not None:
        raise RuntimeError(f"Account {account} has an uncertain publish; reconcile it before {action}.")


def used_clip_ids(account: str) -> set[str]:
    """Every source clip the account has put on a run or turned down."""
    _validate(account)
    with _locked() as cursor:
        _require_no_uncertain_publish(cursor, account, "sourcing")
        cursor.execute(
            "SELECT source_clip_id FROM clipper.clip WHERE account_id = %s AND source_clip_id IS NOT NULL",
            (account,),
        )
        return {row[0] for row in cursor.fetchall()}


def _lock_run(cursor: Any, run_id: str) -> tuple[str, str | None]:
    cursor.execute(
        "SELECT account_id, source_clip_id FROM clipper.clip "
        "WHERE run_id = %s AND stage <> 'rejected' FOR UPDATE", (run_id,),
    )
    row = cursor.fetchone()
    if row is None:
        raise ValueError("Clip run does not exist.")
    return row[0], row[1]


def _is_used(cursor: Any, account: str, source_clip_id: str) -> bool:
    cursor.execute(
        "SELECT 1 FROM clipper.clip WHERE account_id = %s AND source_clip_id = %s LIMIT 1", (account, source_clip_id),
    )
    return cursor.fetchone() is not None


def _set_source(cursor: Any, run_id: str, source: dict[str, Any]) -> None:
    assignments = ", ".join(f"{column} = %s" for column in SOURCE_COLUMNS)
    cursor.execute(
        f"UPDATE clipper.clip SET {assignments}, updated_at = now() "
        "WHERE run_id = %s AND stage <> 'rejected'",
        (*(source.get(column) for column in SOURCE_COLUMNS), run_id),
    )


def claim_clip(run_id: str, source: dict[str, Any]) -> bool:
    """Put a source clip on a run. False if the account has already used it."""
    with _locked() as cursor:
        account, current = _lock_run(cursor, run_id)
        _validate(account, source.get("source_clip_id"))
        if _is_used(cursor, account, source["source_clip_id"]):
            return False
        if current:
            cursor.execute(
                f"INSERT INTO clipper.clip ({_RUN_LIST}, {_SOURCE_LIST}, stage, rejection_reason) "
                f"SELECT {_RUN_LIST}, {_SOURCE_LIST}, 'rejected', "
                "'Sourcing was interrupted before this clip was saved.' FROM clipper.clip "
                "WHERE run_id = %s AND stage <> 'rejected'",
                (run_id,),
            )
        _set_source(cursor, run_id, source)
    return True


def reject_clip(run_id: str, source: dict[str, Any], reason: str) -> None:
    """Record that a run turned a source clip down, and take it off the run."""
    with _locked() as cursor:
        account, current = _lock_run(cursor, run_id)
        _validate(account, source.get("source_clip_id"))
        if current == source["source_clip_id"]:
            _set_source(cursor, run_id, {})
        if not _is_used(cursor, account, source["source_clip_id"]):
            cursor.execute(
                f"INSERT INTO clipper.clip ({_RUN_LIST}, stage, rejection_reason, {_SOURCE_LIST}) "
                f"SELECT {_RUN_LIST}, 'rejected', %s, {', '.join(['%s'] * len(SOURCE_COLUMNS))} "
                "FROM clipper.clip WHERE run_id = %s AND stage <> 'rejected'",
                (reason[:1000], *(source.get(column) for column in SOURCE_COLUMNS), run_id),
            )


def begin_publish(account: str, run_id: str, owner: str, source_clip_id: str, queue_run_dir: str) -> None:
    _validate(account, source_clip_id)
    if not isinstance(owner, str) or not _OWNER.fullmatch(owner) or not run_id or not queue_run_dir:
        raise ValueError("A run, execution owner, and queue directory are required.")
    with _locked() as cursor:
        _require_no_uncertain_publish(cursor, account, "publishing")
        cursor.execute(
            "SELECT 1 FROM clipper.clip WHERE account_id = %s AND source_clip_id = %s "
            "AND stage = 'published' AND run_id <> %s LIMIT 1",
            (account, source_clip_id, run_id),
        )
        if cursor.fetchone() is not None:
            raise RuntimeError("The clip has already been published for this account.")
        cursor.execute(
            "UPDATE clipper.clip SET stage = 'publishing', source_clip_id = %s, "
            "queue_run_dir = %s, updated_at = now() "
            "WHERE run_id = %s AND account_id = %s AND execution_owner = %s "
            "AND stage = 'publisher' AND kind = 'clip'",
            (source_clip_id, queue_run_dir, run_id, account, owner),
        )
        if cursor.rowcount != 1:
            raise RuntimeError("Run is not owned and ready to publish.")


def confirm_publish(account: str, run_id: str, owner: str, source_clip_id: str) -> None:
    _validate(account, source_clip_id)
    if not isinstance(owner, str) or not _OWNER.fullmatch(owner) or not run_id:
        raise ValueError("A run and execution owner are required.")
    with _locked() as cursor:
        cursor.execute(
            "UPDATE clipper.clip SET stage = 'published', published_at = now(), updated_at = now() "
            "WHERE run_id = %s AND account_id = %s AND execution_owner = %s "
            "AND source_clip_id = %s AND stage = 'publishing' AND kind = 'clip'",
            (run_id, account, owner, source_clip_id),
        )
        if cursor.rowcount != 1:
            raise RuntimeError("Run is not owned and awaiting publish confirmation.")


# ----- YouTube replay ---------------------------------------------------------

def used_youtube_runs(account: str) -> list[dict[str, Any]]:
    """Every run whose clip went to YouTube, or was tried."""
    return _query(
        "account_id = %s AND platform = 'youtube' AND source_clip_id IS NOT NULL AND stage = ANY(%s) "
        "ORDER BY slot_at",
        (account, list(USED_STAGES)),
    )


def replay_runs(account: str, day: date) -> list[dict[str, Any]]:
    """One day's YouTube replay slots, with the clip to repost."""
    return _query(
        "account_id = %s AND local_date = %s AND kind = 'youtube_replay' ORDER BY slot_at, run_id", (account, day),
    )


def _set_replay_clip(cursor: Any, run_id: str, pick: dict[str, str], condition: str = "") -> None:
    cursor.execute(
        "UPDATE clipper.clip SET source_clip_id = %s, queue_run_dir = %s, creator_id = %s, "
        f"creator_name = %s, updated_at = now() WHERE run_id = %s{condition}",
        (pick["clip_id"], pick["queue_run_dir"], pick["creator_id"], pick["creator_name"], run_id),
    )
    if cursor.rowcount:
        # Carry over how the clip looked when it was sourced for Instagram.
        columns = ", ".join(SOURCE_COLUMNS[1:])
        cursor.execute(
            f"UPDATE clipper.clip AS r SET ({columns}) = (SELECT {columns} FROM clipper.clip AS s "
            "WHERE s.account_id = r.account_id AND s.source_clip_id = r.source_clip_id "
            "AND s.kind = 'clip' AND s.stage <> 'rejected') "
            "WHERE r.run_id = %s AND r.stage <> 'rejected'",
            (run_id,),
        )


def set_replay_clip(run_id: str, pick: dict[str, str]) -> None:
    with _transaction() as cursor:
        _set_replay_clip(cursor, run_id, pick)


def assign_replay_clips(picks: dict[str, dict[str, str] | None]) -> None:
    """Give each open replay slot its clip, or skip it when there is none, in one transaction."""
    open_slot = " AND stage IN ('pending', 'queued') AND source_clip_id IS NULL"
    with _transaction() as cursor:
        for run_id, pick in picks.items():
            if pick is None:
                cursor.execute(
                    "UPDATE clipper.clip SET stage = 'skipped', updated_at = now(), "
                    "error = 'No eligible clip was assigned to this YouTube replay slot.' "
                    f"WHERE run_id = %s{open_slot}",
                    (run_id,),
                )
            else:
                _set_replay_clip(cursor, run_id, pick, open_slot)


def release_clip(run_id: str) -> None:
    """Take an unposted clip off a replay slot so that it stays eligible."""
    with _transaction() as cursor:
        _set_source(cursor, run_id, {})
        cursor.execute(
            "UPDATE clipper.clip SET queue_run_dir = NULL "
            "WHERE run_id = %s AND stage <> 'rejected'", (run_id,),
        )


# ----- updates ----------------------------------------------------------------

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
    with _transaction() as cursor:
        cursor.execute(
            f"UPDATE clipper.clip SET {assignments} WHERE run_id = %s AND stage <> 'rejected'",
            (*changes.values(), run_id),
        )
        if cursor.rowcount != 1:
            raise ValueError("Clip run does not exist.")


def save_post(run_id: str, post_id: str, post_url: str, published_at: datetime, **creator: str | None) -> None:
    """Record where an upload ended up. Never raises: accounting must not turn a successful post into a failure."""
    try:
        update_run(run_id, post_id=post_id or None, post_url=post_url or None, published_at=published_at, **creator)
    except Exception:
        logger.exception("Could not record the published post of run %s.", run_id)
