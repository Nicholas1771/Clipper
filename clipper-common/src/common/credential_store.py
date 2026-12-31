"""Platform tokens in clipper.credential_state, which the public dashboard cannot read."""
from __future__ import annotations

from datetime import datetime
from typing import Any

from common import db
from common.job import current_account

# Token field used by the publisher -> column.
INSTAGRAM_COLUMNS = {
    "access_token": "instagram_access_token",
    "token_type": "instagram_token_type",
    "page_id": "instagram_page_id",
    "expires_at": "instagram_token_expires_at",
    "source": "instagram_token_source",
    "updated_at": "instagram_updated_at",
}
YOUTUBE_COLUMNS = {
    "refresh_token": "youtube_refresh_token",
    "updated_at": "youtube_updated_at",
}


def _load(columns: dict[str, str]) -> dict[str, Any]:
    account = current_account()
    connection = db.connect()
    try:
        with connection, connection.cursor() as cursor:
            cursor.execute(
                f"SELECT {', '.join(columns.values())} FROM clipper.credential_state WHERE account_id = %s",
                (account,),
            )
            row = cursor.fetchone()
    finally:
        connection.close()
    if row is None:
        return {}
    return {
        key: value.isoformat() if isinstance(value, datetime) else value
        for key, value in zip(columns, row) if value is not None
    }


def _save(columns: dict[str, str], payload: dict[str, Any]) -> None:
    account = current_account()
    unknown = set(payload) - set(columns)
    if unknown:
        raise ValueError(f"Unsupported credential fields: {', '.join(sorted(unknown))}.")
    names = list(columns.values())
    values = [payload.get(key) for key in columns]
    assignments = ", ".join(f"{name} = EXCLUDED.{name}" for name in names)
    connection = db.connect()
    try:
        with connection, connection.cursor() as cursor:
            cursor.execute(
                f"INSERT INTO clipper.credential_state (account_id, {', '.join(names)}) "
                f"VALUES ({', '.join(['%s'] * (len(names) + 1))}) "
                f"ON CONFLICT (account_id) DO UPDATE SET {assignments}",
                (account, *values),
            )
    finally:
        connection.close()


def load_instagram_state() -> dict[str, Any]:
    return _load(INSTAGRAM_COLUMNS)


def save_instagram_state(payload: dict[str, Any]) -> None:
    _save(INSTAGRAM_COLUMNS, payload)


def load_youtube_state() -> dict[str, Any]:
    return _load(YOUTUBE_COLUMNS)


def save_youtube_state(payload: dict[str, Any]) -> None:
    _save(YOUTUBE_COLUMNS, payload)
