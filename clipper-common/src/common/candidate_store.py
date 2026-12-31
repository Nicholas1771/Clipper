from __future__ import annotations

from contextlib import contextmanager
import re
from typing import Any, Iterator

from psycopg2.extras import Json

from common import db

_IDENTIFIER = re.compile(r"[a-z0-9][a-z0-9_-]{0,47}\Z")
_LOCK_ID = 1129072976


def _validate(account: str, creator: str) -> None:
    if not isinstance(account, str) or not _IDENTIFIER.fullmatch(account):
        raise ValueError("A valid explicit account identifier is required.")
    if not isinstance(creator, str) or not _IDENTIFIER.fullmatch(creator):
        raise ValueError("A valid explicit creator identifier is required.")


@contextmanager
def _connection() -> Iterator:
    connection = db.connect()
    try:
        with connection:
            yield connection
    finally:
        connection.close()


def load_attempted_ids(account: str, creator: str) -> set[str]:
    _validate(account, creator)
    with _connection() as connection, connection.cursor() as cursor:
        cursor.execute(
            "SELECT clip_id FROM clipper.attempted_candidates WHERE account_id = %s AND creator_id = %s",
            (account, creator),
        )
        return {row[0] for row in cursor.fetchall()}


def reserve_candidate(account: str, creator: str, clip_id: str) -> bool:
    _validate(account, creator)
    if not isinstance(clip_id, str) or not clip_id:
        raise ValueError("A nonempty candidate identifier is required.")
    with _connection() as connection, connection.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_xact_lock(%s)", (_LOCK_ID,))
        cursor.execute(
            "INSERT INTO clipper.attempted_candidates (account_id, creator_id, clip_id) "
            "VALUES (%s, %s, %s) ON CONFLICT DO NOTHING RETURNING clip_id",
            (account, creator, clip_id),
        )
        return cursor.fetchone() is not None


def load_candidate_cache(account: str, creator: str) -> dict[str, Any] | None:
    _validate(account, creator)
    with _connection() as connection, connection.cursor() as cursor:
        cursor.execute(
            "SELECT payload FROM clipper.candidate_caches WHERE account_id = %s AND creator_id = %s",
            (account, creator),
        )
        row = cursor.fetchone()
        if row is None:
            return None
        if (
            not isinstance(row[0], dict) or not isinstance(row[0].get("scope"), str)
            or not isinstance(row[0].get("items"), list)
            or any(not isinstance(item, dict) for item in row[0]["items"])
        ):
            raise RuntimeError(f"Invalid candidate cache in PostgreSQL for {account}/{creator}.")
        return row[0]


def save_candidate_cache(account: str, creator: str, payload: dict[str, Any]) -> None:
    _validate(account, creator)
    if (
        not isinstance(payload, dict) or not isinstance(payload.get("scope"), str)
        or not isinstance(payload.get("items"), list)
        or any(not isinstance(item, dict) for item in payload["items"])
    ):
        raise ValueError("Invalid candidate cache payload.")
    with _connection() as connection, connection.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_xact_lock(%s)", (_LOCK_ID,))
        cursor.execute(
            "INSERT INTO clipper.candidate_caches (account_id, creator_id, payload) VALUES (%s, %s, %s) "
            "ON CONFLICT (account_id, creator_id) DO UPDATE SET payload = EXCLUDED.payload, updated_at = now()",
            (account, creator, Json(payload)),
        )
