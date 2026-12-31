from __future__ import annotations

from contextlib import contextmanager
import re
from typing import Iterator

from common import db


_ACCOUNT_ID = re.compile(r"[a-z0-9][a-z0-9_-]{0,47}\Z")
_OWNER = re.compile(r"[a-f0-9]{64}\Z")
_LOCK_ID = 1129072976


def _validate(account: str, clip_id: str | None = None) -> None:
    if not isinstance(account, str) or not _ACCOUNT_ID.fullmatch(account):
        raise ValueError("A valid explicit account identifier is required.")
    if clip_id is not None and (not isinstance(clip_id, str) or not clip_id):
        raise ValueError("A nonempty clip identifier is required.")


@contextmanager
def _connection() -> Iterator:
    connection = db.connect()
    try:
        with connection:
            yield connection
    finally:
        connection.close()


def load_seen_ids(account: str) -> set[str]:
    _validate(account)
    with _connection() as connection, connection.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_xact_lock(%s)", (_LOCK_ID,))
        cursor.execute(
            "SELECT run_id FROM clipper.clip_runs WHERE account_id = %s "
            "AND kind = 'clip' AND status = 'publish_uncertain' LIMIT 1",
            (account,),
        )
        if cursor.fetchone() is not None:
            raise RuntimeError(f"Account {account} has an uncertain publish; reconcile it before sourcing.")
        cursor.execute("SELECT clip_id FROM clipper.seen_history WHERE account_id = %s", (account,))
        return {row[0] for row in cursor.fetchall()}


def begin_publish(account: str, run_id: str, owner: str, clip_id: str, queue_run_dir: str) -> None:
    _validate(account, clip_id)
    if not isinstance(owner, str) or not _OWNER.fullmatch(owner) or not run_id or not queue_run_dir:
        raise ValueError("A run, execution owner, and queue directory are required.")
    with _connection() as connection, connection.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_xact_lock(%s)", (_LOCK_ID,))
        cursor.execute(
            "SELECT run_id FROM clipper.clip_runs WHERE account_id = %s "
            "AND kind = 'clip' AND status = 'publish_uncertain' LIMIT 1",
            (account,),
        )
        if cursor.fetchone() is not None:
            raise RuntimeError(f"Account {account} has an uncertain publish; reconcile it before publishing.")
        cursor.execute(
            "SELECT 1 FROM clipper.seen_history WHERE account_id = %s AND clip_id = %s",
            (account, clip_id),
        )
        if cursor.fetchone() is not None:
            raise RuntimeError("The clip has already been published for this account.")
        cursor.execute(
            "UPDATE clipper.clip_runs SET status = 'publishing', stage = 'publisher', "
            "queue_run_dir = %s, updated_at = now() "
            "WHERE run_id = %s AND account_id = %s AND execution_owner = %s "
            "AND status = 'running' AND stage = 'publisher' AND kind = 'clip'",
            (queue_run_dir, run_id, account, owner),
        )
        if cursor.rowcount != 1:
            raise RuntimeError("Run is not owned and ready to publish.")
        cursor.execute(
            "INSERT INTO clipper.publish_intents (run_id, account_id, clip_id) VALUES (%s, %s, %s)",
            (run_id, account, clip_id),
        )


def confirm_publish(account: str, run_id: str, owner: str, clip_id: str) -> None:
    _validate(account, clip_id)
    if not isinstance(owner, str) or not _OWNER.fullmatch(owner) or not run_id:
        raise ValueError("A run and execution owner are required.")
    with _connection() as connection, connection.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_xact_lock(%s)", (_LOCK_ID,))
        cursor.execute(
            "UPDATE clipper.publish_intents SET confirmed_at = now() "
            "WHERE run_id = %s AND account_id = %s AND clip_id = %s AND confirmed_at IS NULL",
            (run_id, account, clip_id),
        )
        if cursor.rowcount != 1:
            raise RuntimeError("The publish intent does not match the confirmed clip.")
        cursor.execute(
            "INSERT INTO clipper.seen_history (account_id, clip_id) VALUES (%s, %s) ON CONFLICT DO NOTHING",
            (account, clip_id),
        )
        cursor.execute(
            "UPDATE clipper.clip_runs SET stage = 'publisher_confirmed', updated_at = now() "
            "WHERE run_id = %s AND account_id = %s AND execution_owner = %s "
            "AND status = 'publishing' AND stage = 'publisher' AND kind = 'clip'",
            (run_id, account, owner),
        )
        if cursor.rowcount != 1:
            raise RuntimeError("Run is not owned and awaiting publish confirmation.")
