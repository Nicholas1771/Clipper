"""Read-only queries behind the dashboard."""
from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from psycopg2 import sql

from clipdashboard.redact import SECRET_VALUE

TZ = ZoneInfo("America/New_York")
USD_TO_CAD = 1.4021
PERIODS = ("today", "wtd", "mtd", "ytd")
PAGE_SIZE = 100
# Stored as text but must sort as numbers.
NUMERIC_TEXT = {"cost_usd", "fx_rate", "cad_per_1000"}
DEFAULT_SORT = ("updated_at", "occurred_at", "attempted_at", "first_seen_at", "slot_at", "checked_at",
                "sent_at", "created_at", "create_datetime_utc", "reconciled_at", "scheduled_for",
                "local_date", "report_date")
STATUS_GROUPS = {
    "published": "published", "success": "published",
    "failed": "failed", "publish_uncertain": "failed",
    "skipped": "skipped",
    "pending": "upcoming", "queued": "upcoming", "running": "upcoming", "publishing": "upcoming",
}


def rows(cursor: Any, query: Any, params: Any = None) -> list[dict[str, Any]]:
    cursor.execute(query, params)
    names = [column[0] for column in cursor.description]
    return [dict(zip(names, row)) for row in cursor.fetchall()]


def period_starts(now: datetime) -> dict[str, date]:
    today = now.astimezone(TZ).date()
    return {
        "today": today,
        "wtd": today - timedelta(days=today.weekday()),
        "mtd": today.replace(day=1),
        "ytd": today.replace(month=1, day=1),
    }


def midnight(day: date) -> datetime:
    return datetime.combine(day, time.min, TZ)


def hosting_days(today: date, period_start: date, cost_start: date) -> int:
    return max(0, (today - max(period_start, cost_start)).days + 1)


def parse_time(value: Any) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(str(value))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=TZ)


def creator_names(cursor: Any) -> tuple[dict[tuple[str, str], str], dict[str, str]]:
    """Creator per archived run folder, and the only creator of single-creator accounts."""
    by_run = {
        (row["account_id"], row["run_dir"]): row["name"]
        for row in rows(cursor,
                        "SELECT account_id, run_dir, payload->'creator_snapshot'->>'display_name' AS name "
                        "FROM clipper.run_queue_state")
        if row["name"]
    }
    only = {
        row["account_id"]: row["name"]
        for row in rows(cursor,
                        "SELECT account_id, min(streamer_name) AS name FROM clipper.account_creator "
                        "GROUP BY account_id HAVING count(*) = 1")
    }
    return by_run, only


def merge_youtube(
    clip_runs: list[dict], history: list[dict], by_run: dict, only: dict,
) -> list[dict[str, Any]]:
    """One row per YouTube post: scheduler runs, enriched by replay history, plus history from before the scheduler."""
    def creator(account: str, run_dir: str | None) -> str:
        return by_run.get((account, (run_dir or "").rsplit("/", 1)[-1])) or only.get(account, "")

    entries: dict[tuple[str, str], list[dict]] = defaultdict(list)
    for entry in history:
        entries[(entry["account_id"], str(entry["date"]))].append(entry)
    result = []
    for run in clip_runs:
        matches = entries.get((run["account_id"], str(run["local_date"])), [])
        entry = matches.pop(0) if matches and run["status"] != "skipped" else {}
        result.append({
            "account": run["account_id"], "platform": "youtube",
            "creator": creator(run["account_id"], entry.get("run_dir")),
            "status": "published" if run["status"] == "success" else run["status"], "time": run["slot_at"],
            "detail": entry.get("url") or run["error"] or "",
        })
    for remaining in entries.values():
        for entry in remaining:
            result.append({
                "account": entry["account_id"], "platform": "youtube",
                "creator": creator(entry["account_id"], entry.get("run_dir")),
                "status": entry["status"], "time": parse_time(entry.get("scheduled_for") or entry["date"]),
                "detail": entry.get("url") or entry.get("error") or "",
            })
    return result


def runs(cursor: Any) -> list[dict[str, Any]]:
    result = [
        {**row, "time": parse_time(row["time"])}
        for row in rows(cursor,
                        "SELECT account_id AS account, creator, platform, status, scheduled_for AS time, detail "
                        "FROM clipper.reporting_posts")
    ]
    by_run, only = creator_names(cursor)
    for row in result:
        row["creator"] = row["creator"] or only.get(row["account"], "")
    result += merge_youtube(
        rows(cursor,
             "SELECT account_id, local_date, slot_at, status, error FROM clipper.clip_runs "
             "WHERE slot_key LIKE 'youtube%' ORDER BY slot_at"),
        rows(cursor,
             "SELECT account_id, e->>'date' AS date, e->>'status' AS status, e->>'scheduled_for' AS scheduled_for, "
             "e->>'run_dir' AS run_dir, e->'youtube'->>'url' AS url, e->>'error' AS error "
             "FROM clipper.youtube_replay_state, jsonb_array_elements(history_payload->'entries') e"),
        by_run, only,
    )
    for row in result:
        row["group"] = STATUS_GROUPS.get(row["status"], "other")
    result = [row for row in result if row["time"] is not None]
    result.sort(key=lambda row: row["time"], reverse=True)
    return result


def costs(cursor: Any, now: datetime) -> dict[str, Any]:
    starts = period_starts(now)
    params = {name: midnight(day) for name, day in starts.items()}
    sums = ", ".join(
        f"COALESCE(sum({{value}}) FILTER (WHERE {{at}} >= %({name})s), 0) AS {name}" for name in PERIODS
    )
    items = []
    for kind, source, value, at in (
        ("ai", "clipper.ai_costs", "cost_cad", "occurred_at"),
        ("search", "clipper.reporting_apify", "results * cad_per_1000::numeric / 1000", "occurred_at::timestamptz"),
    ):
        estimated = "count(*) FILTER (WHERE estimated)" if kind == "ai" else "0"
        for row in rows(cursor,
                        f"SELECT account_id AS account, creator, {sums.format(value=value, at=at)}, "
                        f"{estimated} AS estimated FROM {source} WHERE {at} >= %(ytd)s GROUP BY 1, 2", params):
            items.append({"kind": kind, **row})
    models = rows(cursor,
                  f"SELECT model, stage, {sums.format(value='cost_cad', at='occurred_at')}, "
                  "count(*) AS calls FROM clipper.ai_costs WHERE occurred_at >= %(ytd)s GROUP BY 1, 2", params)

    today = starts["today"]
    fixed = rows(cursor, "SELECT item, usd_per_day, start_date FROM clipper.fixed_costs ORDER BY item")
    hosting = {
        name: sum(float(row["usd_per_day"]) * USD_TO_CAD * hosting_days(today, starts[name], row["start_date"])
                  for row in fixed)
        for name in PERIODS
    }

    first = today - timedelta(days=29)
    daily = {first + timedelta(days=offset): {"ai": 0.0, "search": 0.0, "hosting": 0.0} for offset in range(30)}
    for kind, source, value, at in (
        ("ai", "clipper.ai_costs", "cost_cad", "occurred_at"),
        ("search", "clipper.reporting_apify", "results * cad_per_1000::numeric / 1000", "occurred_at::timestamptz"),
    ):
        for row in rows(cursor,
                        f"SELECT ({at} AT TIME ZONE 'America/New_York')::date AS day, sum({value}) AS cost "
                        f"FROM {source} WHERE {at} >= %(first)s GROUP BY 1", {"first": midnight(first)}):
            if row["day"] in daily:
                daily[row["day"]][kind] = float(row["cost"] or 0)
    for day, values in daily.items():
        values["hosting"] = sum(float(row["usd_per_day"]) * USD_TO_CAD for row in fixed if day >= row["start_date"])

    return {
        "items": items, "models": models, "hosting": hosting, "fixed": fixed,
        "daily": [{"day": day, **values} for day, values in daily.items()],
    }


def overview(cursor: Any, now: datetime) -> dict[str, Any]:
    starts = period_starts(now)
    return {
        "now": now,
        "starts": starts,
        "costs": costs(cursor, now),
        "accounts": rows(cursor,
                         "SELECT account_id AS account, status, instagram_account_name AS instagram, "
                         "youtube_account_name AS youtube FROM clipper.account ORDER BY 1"),
        "caches": rows(cursor,
                       "SELECT account_id AS account, creator_id AS creator, "
                       "jsonb_array_length(payload->'items') AS clips, updated_at FROM clipper.candidate_caches "
                       "ORDER BY 1, 2"),
        "upcoming": rows(cursor,
                         "SELECT account_id AS account, creator_name AS creator, platforms->>0 AS platform, "
                         "slot_at AS time, status FROM clipper.clip_runs "
                         "WHERE status IN ('pending', 'queued', 'running', 'publishing') AND slot_at >= %s "
                         "ORDER BY slot_at LIMIT 12", (now - timedelta(hours=2),)),
        "problems": rows(cursor,
                         "SELECT account_id AS account, "
                         "COALESCE(platforms->>0, split_part(split_part(slot_key, '-', 1), '_', 1)) AS platform, "
                         "slot_at AS time, status, stage, "
                         "error FROM clipper.clip_runs WHERE status IN ('failed', 'publish_uncertain') "
                         "AND slot_at >= %s ORDER BY slot_at DESC LIMIT 10", (now - timedelta(days=7),)),
        "eod": rows(cursor, "SELECT report_date, state, updated_at FROM clipper.eod_reports "
                            "ORDER BY report_date DESC LIMIT 1"),
    }


def clips(cursor: Any) -> list[dict[str, Any]]:
    return rows(cursor,
                "SELECT account_id AS account, creator_name AS creator, platform, clip_id, views, published_at, "
                "checked_at, report_month FROM clipper.eod_top_posts "
                "WHERE report_month = (SELECT max(report_month) FROM clipper.eod_top_posts) ORDER BY views DESC")


def readable_tables(cursor: Any) -> list[str]:
    # Privileges decide what is listed, so anything not granted stays invisible.
    return [
        row["name"] for row in rows(cursor,
            "SELECT c.relname AS name FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
            "WHERE n.nspname = 'clipper' AND c.relkind IN ('r', 'v') AND c.relname <> 'ai_costs' "
            "AND has_table_privilege(c.oid, 'SELECT') ORDER BY 1")
    ]


def tables(cursor: Any) -> list[dict[str, Any]]:
    result = []
    for name in readable_tables(cursor):
        cursor.execute(sql.SQL("SELECT count(*) FROM clipper.{}").format(sql.Identifier(name)))
        result.append({"name": name, "rows": cursor.fetchone()[0]})
    return result


def table(cursor: Any, name: str, sort: str, direction: str, page: int, search: str) -> dict[str, Any]:
    if name not in readable_tables(cursor):
        raise LookupError("Unknown table.")
    columns = [
        row["name"] for row in rows(cursor,
            "SELECT column_name AS name FROM information_schema.columns "
            "WHERE table_schema = 'clipper' AND table_name = %s ORDER BY ordinal_position", (name,))
    ]
    if not sort:
        sort = next((column for column in DEFAULT_SORT if column in columns), columns[0])
        direction = direction or "desc"
    if sort not in columns:
        raise LookupError("Unknown column.")
    direction = "desc" if direction == "desc" else "asc"

    source = sql.SQL("FROM clipper.{} AS t").format(sql.Identifier(name))
    where, params = sql.SQL(""), []
    if search:
        escaped = search.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        # Matching the redacted text too means a search cannot be used to guess a hidden value.
        # CASE makes the slow redaction run only on rows that already match.
        where = sql.SQL(
            " WHERE CASE WHEN t::text ILIKE %s THEN regexp_replace(t::text, %s, '', 'g') ILIKE %s ELSE false END")
        params = [f"%{escaped}%", SECRET_VALUE, f"%{escaped}%"]
    cursor.execute(sql.SQL("SELECT count(*) ") + source + where, params)
    total = cursor.fetchone()[0]

    order = sql.Identifier(sort)
    if sort in NUMERIC_TEXT:
        order = sql.SQL("NULLIF({}, '')::numeric").format(order)
    query = sql.SQL("SELECT * ") + source + where + sql.SQL(" ORDER BY {} {} NULLS LAST LIMIT %s OFFSET %s").format(
        order, sql.SQL(direction.upper()))
    cursor.execute(query, [*params, PAGE_SIZE, page * PAGE_SIZE])
    return {
        "name": name, "columns": columns, "rows": [dict(zip(columns, row)) for row in cursor.fetchall()],
        "total": total, "page": page, "page_size": PAGE_SIZE, "sort": sort, "direction": direction,
    }
