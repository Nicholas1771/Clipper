"""Read-only queries behind the dashboard."""
from __future__ import annotations

from datetime import date, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from psycopg2 import sql

from clipdashboard.redact import SECRET_VALUE

TZ = ZoneInfo("America/New_York")
USD_TO_CAD = 1.4021
FIXED_COSTS = ({
    "item": "AWS server, disk, IP and snapshots",
    "usd_per_day": 0.22,
    "start_date": date(2026, 10, 10),
},)
PERIODS = ("today", "wtd", "mtd", "ytd")
PAGE_SIZE = 100
# Stored as text but must sort as numbers.
NUMERIC_TEXT = {"cost_usd", "fx_rate", "cad_per_1000"}
DEFAULT_SORT = ("updated_at", "occurred_at", "slot_at", "created_at", "create_datetime_utc", "local_date")
STAGE_GROUPS = {
    "published": "published",
    "failed": "failed", "publish_uncertain": "failed",
    "skipped": "skipped",
    **dict.fromkeys(("pending", "queued", "source", "ai", "editor", "publisher", "publishing"), "upcoming"),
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


def runs(cursor: Any) -> list[dict[str, Any]]:
    # Slots that are still ahead are listed under "Upcoming" on the overview.
    result = rows(cursor,
                  "SELECT account_id AS account, creator_name AS creator, platform, stage, slot_at AS time, "
                  "COALESCE(post_url, CASE WHEN stage = 'published' THEN source_clip_id ELSE error END, '') AS detail "
                  "FROM clipper.clip WHERE stage <> 'rejected' AND (stage <> 'pending' OR slot_at <= now()) "
                  "ORDER BY slot_at DESC")
    only = {
        row["account_id"]: row["name"]
        for row in rows(cursor,
                        "SELECT f.account_id, min(c.streamer_name) AS name "
                        "FROM clipper.account_creator_flow f JOIN clipper.creator c USING (creator_id) "
                        "GROUP BY f.account_id HAVING count(*) = 1")
    }
    for row in result:
        row["creator"] = row["creator"] or only.get(row["account"], "")
        row["group"] = STAGE_GROUPS.get(row["stage"], "other")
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
    fixed = list(FIXED_COSTS)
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
                       "jsonb_array_length(candidate_cache->'items') AS clips, "
                       "candidate_cache_updated_at AS updated_at FROM clipper.account_creator_flow "
                       "WHERE candidate_cache IS NOT NULL "
                       "ORDER BY 1, 2"),
        "upcoming": rows(cursor,
                         "SELECT account_id AS account, creator_name AS creator, platform, "
                         "slot_at AS time, stage FROM clipper.clip "
                         "WHERE stage IN ('pending', 'queued', 'source', 'ai', 'editor', 'publisher', 'publishing') "
                         "AND slot_at >= %s ORDER BY slot_at LIMIT 12", (now - timedelta(hours=2),)),
        "problems": rows(cursor,
                         "SELECT account_id AS account, platform, slot_at AS time, stage, "
                         "error FROM clipper.clip WHERE stage IN ('failed', 'publish_uncertain') "
                         "AND slot_at >= %s ORDER BY slot_at DESC LIMIT 10", (now - timedelta(days=7),)),
    }


def clips(cursor: Any) -> list[dict[str, Any]]:
    """The latest month's posts whose views passed app_settings.post_view_threshold."""
    month = "date_trunc('month', published_at AT TIME ZONE 'America/New_York')"
    return rows(cursor,
                "SELECT account_id AS account, creator_name AS creator, platform, source_clip_id AS clip_id, "
                "post_view_count AS views, published_at, post_views_checked_at AS checked_at, "
                f"{month}::date AS report_month, post_url FROM clipper.clip "
                f"WHERE post_view_count IS NOT NULL AND {month} = "
                f"(SELECT max({month}) FROM clipper.clip WHERE post_view_count IS NOT NULL) "
                "ORDER BY post_view_count DESC")


def readable_tables(cursor: Any, *, include_views: bool = False) -> list[str]:
    # Privileges decide what is listed, so anything not granted stays invisible.
    excluded = "" if include_views else "AND c.relname <> 'ai_costs'"
    return [
        row["name"] for row in rows(cursor,
            "SELECT c.relname AS name FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
            f"WHERE n.nspname = 'clipper' AND c.relkind IN ('r', 'v') {excluded} "
            "AND has_table_privilege(c.oid, 'SELECT') ORDER BY 1")
    ]


def tables(cursor: Any, *, admin: bool = False) -> list[dict[str, Any]]:
    result = []
    for name in readable_tables(cursor, include_views=admin):
        cursor.execute(sql.SQL("SELECT count(*) FROM clipper.{}").format(sql.Identifier(name)))
        result.append({"name": name, "rows": cursor.fetchone()[0]})
    return result


def table(
    cursor: Any, name: str, sort: str, direction: str, page: int, search: str,
    *, admin: bool = False,
) -> dict[str, Any]:
    if name not in readable_tables(cursor, include_views=admin):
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
