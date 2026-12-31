from __future__ import annotations

import re
from typing import Any

from psycopg2.extras import Json

from common import db
from common.job import current_account

ACCOUNT_ID = re.compile(r"[a-z0-9][a-z0-9_-]{0,47}\Z")


def _account(account: str | None = None) -> str:
    account = account or current_account()
    if not ACCOUNT_ID.fullmatch(account):
        raise RuntimeError("A valid account is required for PostgreSQL replay state.")
    return account


def _connection():
    return db.connect()


def load_plan(account: str | None = None) -> dict[str, Any] | None:
    account = _account(account)
    connection = _connection()
    try:
        with connection, connection.cursor() as cursor:
            cursor.execute(
                "SELECT plan_payload, plan_payload IS NULL FROM clipper.youtube_replay_state WHERE account_id = %s",
                (account,),
            )
            row = cursor.fetchone()
            if row is None or row[1]:
                return None
            if not isinstance(row[0], dict):
                raise RuntimeError(f"YouTube replay plan in PostgreSQL is invalid for {account}.")
            return row[0]
    finally:
        connection.close()


def save_plan(payload: dict[str, Any]) -> None:
    account = _account()
    connection = _connection()
    try:
        with connection, connection.cursor() as cursor:
            cursor.execute(
                "INSERT INTO clipper.youtube_replay_state (account_id, plan_payload) VALUES (%s, %s) "
                "ON CONFLICT (account_id) DO UPDATE "
                "SET plan_payload = EXCLUDED.plan_payload, updated_at = now()",
                (account, Json(payload)),
            )
    finally:
        connection.close()


def load_history() -> dict[str, Any]:
    account = _account()
    connection = _connection()
    try:
        with connection, connection.cursor() as cursor:
            cursor.execute("SELECT history_payload FROM clipper.youtube_replay_state WHERE account_id = %s", (account,))
            row = cursor.fetchone()
            if row is None:
                return {"version": 1, "entries": []}
            if not isinstance(row[0], dict):
                raise RuntimeError(f"YouTube replay history in PostgreSQL is invalid for {account}.")
            return row[0]
    finally:
        connection.close()


def save_history(payload: dict[str, Any]) -> None:
    account = _account()
    connection = _connection()
    try:
        with connection, connection.cursor() as cursor:
            cursor.execute(
                "INSERT INTO clipper.youtube_replay_state (account_id, history_payload) VALUES (%s, %s) "
                "ON CONFLICT (account_id) DO UPDATE "
                "SET history_payload = EXCLUDED.history_payload, updated_at = now()",
                (account, Json(payload)),
            )
    finally:
        connection.close()
