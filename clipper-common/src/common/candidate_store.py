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


def load_candidate_cache(account: str, creator: str) -> dict[str, Any] | None:
    _validate(account, creator)
    with _connection() as connection, connection.cursor() as cursor:
        cursor.execute(
            "SELECT candidate_cache FROM clipper.account_creator_flow "
            "WHERE account_id = %s AND creator_id = %s",
            (account, creator),
        )
        row = cursor.fetchone()
        if row is None or row[0] is None:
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
            "UPDATE clipper.account_creator_flow SET candidate_cache = %s, "
            "candidate_cache_updated_at = now(), updated_at = now() "
            "WHERE account_id = %s AND creator_id = %s",
            (Json(payload), account, creator),
        )
        if cursor.rowcount != 1:
            raise ValueError(f"Creator flow {account}/{creator} does not exist.")
