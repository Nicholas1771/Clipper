from __future__ import annotations

from contextlib import contextmanager
from datetime import date, datetime, time, timedelta, timezone
import re
from typing import Iterator
from uuid import uuid4
from zoneinfo import ZoneInfo

from psycopg2.extras import RealDictCursor

from common import db


_ACCOUNT_ID = re.compile(r"[a-z0-9][a-z0-9_-]{0,47}\Z")


def _account_id(account: str) -> str:
    if not isinstance(account, str) or not _ACCOUNT_ID.fullmatch(account):
        raise ValueError("A valid explicit account identifier is required for reporting.")
    return account


def _utc(value: datetime) -> str:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("Reporting timestamps must include a timezone.")
    return value.astimezone(timezone.utc).isoformat()


@contextmanager
def _connection() -> Iterator:
    connection = db.connect()
    try:
        with connection:
            yield connection
    finally:
        connection.close()


def record_search(
    account: str, run_id: str, occurred_at: datetime, results: int | None,
    cad_per_1000: str, creator: str,
) -> None:
    account = _account_id(account)
    if results is not None and (type(results) is not int or results < 0):
        raise ValueError("Search requests must be a nonnegative integer or unknown.")
    with _connection() as connection, connection.cursor() as cursor:
        cursor.execute(
            "INSERT INTO clipper.reporting_apify "
            "(account_id, source_id, run_id, occurred_at, results, cad_per_1000, creator) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s)",
            (account, uuid4().hex, run_id, _utc(occurred_at), results, cad_per_1000, creator),
        )


def record_gemini_pending(account: str, attempt: dict) -> None:
    account = _account_id(account)
    fields = (
        "id", "run_id", "occurred_at", "stage", "requested_model", "actual_model",
        "unknown_reason", "pricing_date", "finish_reason", "fx_rate", "fx_date", "creator",
    )
    values = [attempt[field] for field in fields]
    values[2] = _utc(datetime.fromisoformat(values[2]))
    with _connection() as connection, connection.cursor() as cursor:
        cursor.execute(
            "INSERT INTO clipper.reporting_gemini "
            "(account_id, id, run_id, occurred_at, stage, requested_model, actual_model, "
            "unknown_reason, pricing_date, finish_reason, fx_rate, fx_date, creator) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
            (account, *values),
        )


def finish_gemini(
    account: str, attempt_id: str, actual_model: str, usage_json: str | None,
    cost_usd: str | None, unknown_reason: str, finish_reason: str,
) -> None:
    account = _account_id(account)
    with _connection() as connection, connection.cursor() as cursor:
        cursor.execute(
            "UPDATE clipper.reporting_gemini SET actual_model = %s, usage_json = %s, "
            "cost_usd = %s, unknown_reason = %s, finish_reason = %s "
            "WHERE account_id = %s AND id = %s",
            (actual_model, usage_json, cost_usd, unknown_reason, finish_reason, account, attempt_id),
        )
        if cursor.rowcount != 1:
            raise RuntimeError("The Gemini attempt was not found for this account.")


def record_post(
    account: str, scheduled_for: str, platforms: list[str], status: str,
    detail: str = "", *, creator: str = "",
) -> None:
    account = _account_id(account)
    if not scheduled_for or not platforms or any(p not in {"instagram", "youtube"} for p in platforms):
        raise ValueError("A scheduled time and valid platforms are required.")
    with _connection() as connection, connection.cursor() as cursor:
        for platform in platforms:
            args = (account, scheduled_for, platform, status, detail, creator)
            if status == "planned":
                cursor.execute(
                    "INSERT INTO clipper.reporting_posts "
                    "(account_id, scheduled_for, platform, status, detail, creator) "
                    "VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT DO NOTHING",
                    args,
                )
            else:
                condition = (
                    " WHERE current_post.status NOT IN ('published', 'failed', 'skipped')"
                    if status == "abandoned" else ""
                )
                cursor.execute(
                    "INSERT INTO clipper.reporting_posts AS current_post "
                    "(account_id, scheduled_for, platform, status, detail, creator) "
                    "VALUES (%s, %s, %s, %s, %s, %s) "
                    "ON CONFLICT (account_id, scheduled_for, platform) DO UPDATE "
                    "SET status = EXCLUDED.status, detail = EXCLUDED.detail, "
                    "creator = CASE WHEN EXCLUDED.creator <> '' THEN EXCLUDED.creator "
                    "ELSE current_post.creator END" + condition,
                    args,
                )


def usage_between(account: str, start: datetime, end: datetime) -> tuple[list[dict], list[dict]]:
    account = _account_id(account)
    start_text, end_text = _utc(start), _utc(end)
    if end < start:
        raise ValueError("The reporting window ends before it starts.")
    args = (account, start_text, end_text)
    with _connection() as connection, connection.cursor(cursor_factory=RealDictCursor) as cursor:
        cursor.execute(
            "SELECT * FROM clipper.reporting_apify WHERE account_id = %s "
            "AND occurred_at >= %s AND occurred_at <= %s ORDER BY occurred_at, source_id",
            args,
        )
        search = [dict(row) for row in cursor.fetchall()]
        cursor.execute(
            "SELECT * FROM clipper.reporting_gemini WHERE account_id = %s "
            "AND occurred_at >= %s AND occurred_at <= %s ORDER BY occurred_at, id",
            args,
        )
        gemini = [dict(row) for row in cursor.fetchall()]
    return search, gemini


def usage_for_run(account: str, run_id: str) -> tuple[list[dict], list[dict]]:
    account = _account_id(account)
    if not run_id:
        raise ValueError("A reporting run identifier is required.")
    with _connection() as connection, connection.cursor(cursor_factory=RealDictCursor) as cursor:
        cursor.execute(
            "SELECT * FROM clipper.reporting_apify WHERE account_id = %s AND run_id = %s "
            "ORDER BY occurred_at, source_id",
            (account, run_id),
        )
        search = [dict(row) for row in cursor.fetchall()]
        cursor.execute(
            "SELECT * FROM clipper.reporting_gemini WHERE account_id = %s AND run_id = %s "
            "ORDER BY occurred_at, id",
            (account, run_id),
        )
        gemini = [dict(row) for row in cursor.fetchall()]
    return search, gemini


def usage_for_day(account: str, day: date, tz_name: str) -> tuple[list[dict], list[dict]]:
    account = _account_id(account)
    tz = ZoneInfo(tz_name)
    start = _utc(datetime.combine(day, time.min, tz))
    end = _utc(datetime.combine(day + timedelta(days=1), time.min, tz))
    with _connection() as connection, connection.cursor(cursor_factory=RealDictCursor) as cursor:
        cursor.execute(
            "SELECT * FROM clipper.reporting_apify WHERE account_id = %s "
            "AND occurred_at >= %s AND occurred_at < %s ORDER BY occurred_at, source_id",
            (account, start, end),
        )
        search = [dict(row) for row in cursor.fetchall()]
        cursor.execute(
            "SELECT * FROM clipper.reporting_gemini WHERE account_id = %s "
            "AND occurred_at >= %s AND occurred_at < %s ORDER BY occurred_at, id",
            (account, start, end),
        )
        gemini = [dict(row) for row in cursor.fetchall()]
    return search, gemini


def posts_for_day(account: str, day: date, tz_name: str) -> list[dict]:
    account = _account_id(account)
    tz = ZoneInfo(tz_name)
    with _connection() as connection, connection.cursor(cursor_factory=RealDictCursor) as cursor:
        cursor.execute(
            "SELECT * FROM clipper.reporting_posts WHERE account_id = %s "
            "ORDER BY scheduled_for, platform",
            (account,),
        )
        rows = [dict(row) for row in cursor.fetchall()]
    return [
        row for row in rows
        if datetime.fromisoformat(row["scheduled_for"]).astimezone(tz).date() == day
    ]


def slot_has_published_post(account: str, scheduled_for: str) -> bool:
    account = _account_id(account)
    with _connection() as connection, connection.cursor() as cursor:
        cursor.execute(
            "SELECT 1 FROM clipper.reporting_posts WHERE account_id = %s AND scheduled_for = %s "
            "AND status IN ('published', 'success') LIMIT 1",
            (account, scheduled_for),
        )
        return cursor.fetchone() is not None


def initialize_tracking(now: datetime) -> datetime:
    _utc(now)
    with _connection() as connection, connection.cursor() as cursor:
        cursor.execute("SELECT started_at FROM clipper.reporting_tracking WHERE id = 1")
        row = cursor.fetchone()
        if row is None:
            raise RuntimeError("Monthly tracking migration has not been completed.")
        started = datetime.fromisoformat(row[0])
        _utc(started)
        return started
