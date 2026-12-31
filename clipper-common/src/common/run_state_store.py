from __future__ import annotations

import re
from typing import Any

from psycopg2.extras import Json

from common import db

ACCOUNT_ID = re.compile(r"[a-z0-9][a-z0-9_-]{0,47}\Z")
RUN_DIR = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,249}\Z")


def _connection():
    return db.connect()


def _validate(account_id: str, run_dir: str) -> None:
    if not isinstance(account_id, str) or not ACCOUNT_ID.fullmatch(account_id):
        raise RuntimeError("A valid explicit account identifier is required.")
    if not isinstance(run_dir, str) or not RUN_DIR.fullmatch(run_dir):
        raise RuntimeError("A valid run directory identifier is required.")


def load_queue_state(account_id: str, run_dir: str) -> dict[str, Any]:
    _validate(account_id, run_dir)
    connection = _connection()
    try:
        with connection, connection.cursor() as cursor:
            cursor.execute(
                "SELECT phase, payload FROM clipper.run_queue_state "
                "WHERE account_id = %s AND run_dir = %s",
                (account_id, run_dir),
            )
            row = cursor.fetchone()
            if row is None:
                return {}
            return {"phase": row[0], **row[1]} if isinstance(row[1], dict) else {"phase": row[0]}
    finally:
        connection.close()


def save_queue_state(account_id: str, run_dir: str, phase: str, payload: dict[str, Any]) -> None:
    _validate(account_id, run_dir)
    if not isinstance(phase, str) or not phase:
        raise RuntimeError("A run phase is required.")
    if not isinstance(payload, dict):
        raise RuntimeError("Queue state payload must be a JSON object.")
    connection = _connection()
    try:
        with connection, connection.cursor() as cursor:
            cursor.execute(
                "INSERT INTO clipper.run_queue_state "
                "(account_id, run_dir, phase, payload) VALUES (%s, %s, %s, %s) "
                "ON CONFLICT (account_id, run_dir) DO UPDATE "
                "SET phase = EXCLUDED.phase, payload = EXCLUDED.payload, updated_at = now()",
                (account_id, run_dir, phase, Json(payload)),
            )
    finally:
        connection.close()


def load_stage_state(account_id: str, run_id: str, stage: str) -> dict[str, Any]:
    _validate(account_id, run_id)
    if not isinstance(stage, str) or not stage:
        raise RuntimeError("A stage name is required.")
    connection = _connection()
    try:
        with connection, connection.cursor() as cursor:
            cursor.execute(
                "SELECT status, payload FROM clipper.run_stage_state "
                "WHERE account_id = %s AND run_id = %s AND stage = %s",
                (account_id, run_id, stage),
            )
            row = cursor.fetchone()
            if row is None:
                return {}
            return {"status": row[0], **row[1]} if isinstance(row[1], dict) else {"status": row[0]}
    finally:
        connection.close()


def save_stage_state(account_id: str, run_id: str, stage: str, status: str, payload: dict[str, Any]) -> None:
    _validate(account_id, run_id)
    if not isinstance(stage, str) or not stage or not isinstance(status, str) or not status:
        raise RuntimeError("Stage and status are required.")
    if not isinstance(payload, dict):
        raise RuntimeError("Stage state payload must be a JSON object.")
    connection = _connection()
    try:
        with connection, connection.cursor() as cursor:
            cursor.execute(
                "INSERT INTO clipper.run_stage_state "
                "(account_id, run_id, stage, status, payload) VALUES (%s, %s, %s, %s, %s) "
                "ON CONFLICT (account_id, run_id, stage) DO UPDATE "
                "SET status = EXCLUDED.status, payload = EXCLUDED.payload, updated_at = now()",
                (account_id, run_id, stage, status, Json(payload)),
            )
    finally:
        connection.close()
