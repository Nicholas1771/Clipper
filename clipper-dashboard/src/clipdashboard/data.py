"""Read-only analytics and state queries behind the public and admin dashboards."""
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
RANGES = {"hour", "today", "7d", "30d", "90d", "all"}
PAGE_SIZE = 100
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


def range_start(now: datetime, value: str) -> datetime | None:
    if value not in RANGES:
        raise LookupError("Unknown reporting range.")
    now = now.astimezone(TZ)
    if value == "all":
        return None
    if value == "hour":
        return now - timedelta(hours=1)
    if value == "today":
        return midnight(now.date())
    return now - timedelta(days=int(value[:-1]))


def filters(
    now: datetime, period: str = "today", account: str = "", creator: str = "", flow: str = "",
) -> dict[str, Any]:
    start = range_start(now, period)
    result = {
        "period": period, "start": start, "account": account.strip(), "creator": creator.strip(),
        "flow": flow.strip(),
    }
    if any(len(result[name]) > 100 for name in ("account", "creator", "flow")):
        raise LookupError("A filter is too long.")
    if flow:
        parts = flow.split("/", 1)
        if len(parts) == 2 and not account:
            result["account"] = parts[0]
        if len(parts) == 2 and not creator:
            result["creator"] = parts[1]
    return result


def _flow_where(alias: str, selection: dict[str, Any], *, at: str) -> tuple[str, list[Any]]:
    clauses = [f"{alias}.{at} >= %s"] if selection["start"] is not None else []
    params: list[Any] = [selection["start"]] if selection["start"] is not None else []
    if selection["account"]:
        clauses.append(f"{alias}.account_id = %s")
        params.append(selection["account"])
    if selection["creator"]:
        clauses.append(
            f"({alias}.creator_id = %s OR {alias}.creator_name = %s)"
            if "creator_name" in alias else f"{alias}.creator = %s"
        )
        if "creator_name" in alias:
            params.extend([selection["creator"], selection["creator"]])
        else:
            params.append(selection["creator"])
    return (" WHERE " + " AND ".join(clauses)) if clauses else "", params


def _host_alias_where(alias: str, selection: dict[str, Any], *, at: str) -> tuple[str, list[Any]]:
    clauses: list[str] = []
    params: list[Any] = []
    if selection["start"] is not None:
        clauses.append(f"{alias}.{at}::timestamptz >= %s")
        params.append(selection["start"])
    if selection["account"]:
        clauses.append(f"{alias}.account_id = %s")
        params.append(selection["account"])
    if selection["creator"]:
        clauses.append(
            f"({alias}.creator = %s OR EXISTS (SELECT 1 FROM clipper.creator c "
            f"WHERE c.streamer_name={alias}.creator AND c.creator_id=%s))"
        )
        params.extend([selection["creator"], selection["creator"]])
    return (" WHERE " + " AND ".join(clauses)) if clauses else "", params


def filter_options(cursor: Any) -> dict[str, list[dict[str, str]]]:
    accounts = rows(
        cursor, "SELECT account_id AS account, instagram_account_name, youtube_account_name "
        "FROM clipper.account ORDER BY account_id",
    )
    creators = rows(
        cursor, "SELECT creator_id AS creator, streamer_name AS name FROM clipper.creator ORDER BY creator_id",
    )
    flows = rows(
        cursor, "SELECT account_id || '/' || creator_id AS flow, account_id AS account, creator_id AS creator "
        "FROM clipper.account_creator_flow ORDER BY account_id, creator_id",
    )
    return {"accounts": accounts, "creators": creators, "flows": flows}


def runs(cursor: Any, selection: dict[str, Any]) -> list[dict[str, Any]]:
    where, params = [], []
    if selection["start"] is not None:
        where.append("c.slot_at >= %s")
        params.append(selection["start"])
    if selection["account"]:
        where.append("c.account_id = %s")
        params.append(selection["account"])
    if selection["creator"]:
        where.append("(c.creator_id = %s OR c.creator_name = %s)")
        params.extend([selection["creator"], selection["creator"]])
    suffix = " WHERE " + " AND ".join(where) if where else ""
    query = (
        "SELECT c.account_id AS account, c.creator_id AS creator_id, "
        "c.creator_name AS creator, c.account_id || '/' || c.creator_id AS flow, "
        "c.platform, c.stage, c.slot_at AS time, c.run_id, c.queue_run_dir, "
        "COALESCE(c.post_url, CASE WHEN c.stage='published' THEN c.source_clip_id ELSE c.error END, '') "
        "AS detail, "
        "COALESCE((SELECT sum(a.results) FROM clipper.reporting_apify a "
        "WHERE a.account_id=c.account_id AND a.run_id=c.run_id), 0) AS source_requests, "
        "(SELECT count(*) FROM clipper.reporting_apify a "
        "WHERE a.account_id=c.account_id AND a.run_id=c.run_id) "
        "+ (SELECT count(*) FROM clipper.reporting_gemini a "
        "WHERE a.account_id=c.account_id AND a.run_id=c.run_id) AS api_requests, "
        "(c.source_clip_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM clipper.reporting_apify a "
        "WHERE a.account_id=c.account_id AND a.run_id=c.run_id)) AS sourced_from_cache "
        f"FROM clipper.clip c {suffix} "
    )
    query += " AND c.stage <> 'rejected'" if suffix else " WHERE c.stage <> 'rejected'"
    result = rows(cursor, query, params)
    for row in result:
        row["group"] = STAGE_GROUPS.get(row["stage"], "other")
    result.sort(key=lambda row: row["time"], reverse=True)
    return result


def upcoming(cursor: Any, selection: dict[str, Any]) -> list[dict[str, Any]]:
    account, creator = selection["account"], selection["creator"]
    clauses = [
        "c.stage IN ('pending','queued','source','ai','editor','publisher','publishing')",
        "c.slot_at >= now() - interval '2 hours'",
    ]
    params: list[Any] = []
    if account:
        clauses.append("c.account_id=%s")
        params.append(account)
    if creator:
        clauses.append("(c.creator_id=%s OR c.creator_name=%s)")
        params.extend([creator, creator])
    return rows(
        cursor,
        "SELECT c.account_id AS account, c.creator_id, c.creator_name AS creator, "
        "c.account_id || '/' || c.creator_id AS flow, c.platform, c.stage, c.slot_at AS time, c.run_id "
        "FROM clipper.clip c WHERE " + " AND ".join(clauses) + " ORDER BY c.slot_at LIMIT 100",
        params,
    )


def costs(cursor: Any, now: datetime, selection: dict[str, Any]) -> dict[str, Any]:
    ai_where, ai_params = _host_alias_where("g", selection, at="occurred_at")
    source_where, source_params = _host_alias_where("a", selection, at="occurred_at")
    ai_rows = rows(cursor,
                   "SELECT g.account_id AS account, g.creator, g.run_id, g.stage, g.occurred_at::timestamptz AS time, "
                   "g.requested_model, g.actual_model, g.usage_json, g.cost_usd, g.finish_reason, "
                   "g.unknown_reason, g.fx_rate::numeric AS fx_rate, c.cost_cad, c.estimated "
                   "FROM clipper.reporting_gemini g LEFT JOIN clipper.ai_costs c "
                   "ON c.account_id=g.account_id AND c.id=g.id" + ai_where
                   + " ORDER BY g.occurred_at DESC",
                   ai_params)
    source_rows = rows(cursor,
                       "SELECT a.account_id AS account, a.creator, a.run_id, a.occurred_at::timestamptz AS time, "
                       "a.results AS source_requests, a.cad_per_1000::numeric AS cad_per_1000, "
                       "COALESCE(a.results,0) * a.cad_per_1000::numeric / 1000 AS cost_cad "
                       "FROM clipper.reporting_apify a" + source_where + " ORDER BY a.occurred_at DESC",
                       source_params)

    for item in ai_rows:
        usage = item.get("usage_json")
        item["usage"] = json_usage(usage)
        item.pop("usage_json", None)
    ai_total = sum(float(item["cost_cad"] or 0) for item in ai_rows)
    source_total = sum(float(item["cost_cad"] or 0) for item in source_rows)
    start = selection["start"]
    local_day = now.astimezone(TZ).date()
    period_start = start.astimezone(TZ).date() if start else min(
        [date(2026, 10, 10), *[item["time"].astimezone(TZ).date() for item in ai_rows + source_rows]]
    )
    hosting = sum(
        float(item["usd_per_day"]) * USD_TO_CAD * hosting_days(local_day, period_start, item["start_date"])
        for item in FIXED_COSTS
    )

    ai_models: dict[tuple, dict[str, Any]] = {}
    for item in ai_rows:
        key = (item["account"], item["creator"], item["actual_model"], item["stage"])
        row = ai_models.setdefault(key, {
            "account": item["account"], "creator": item["creator"],
            "model": item["actual_model"], "stage": item["stage"], "requests": 0,
            "cost": 0.0, "prompt_tokens": 0, "output_tokens": 0, "thought_tokens": 0,
            "cached_tokens": 0, "estimated": 0, "refused": 0, "failed": 0,
        })
        usage = item["usage"]
        row["requests"] += 1
        row["cost"] += float(item["cost_cad"] or 0)
        row["prompt_tokens"] += int(usage.get("promptTokenCount") or 0)
        row["output_tokens"] += int(usage.get("candidatesTokenCount") or 0)
        row["thought_tokens"] += int(usage.get("thoughtsTokenCount") or 0)
        row["cached_tokens"] += int(usage.get("cachedContentTokenCount") or 0)
        row["estimated"] += int(bool(item["estimated"]))
        row["refused"] += int(item["finish_reason"] == "SAFETY")
        row["failed"] += int(bool(item["unknown_reason"]) and item["unknown_reason"] != "complete")

    groups: dict[tuple, dict[str, Any]] = {}
    for item in ai_rows:
        key = (item["account"], item["creator"])
        row = groups.setdefault(key, {
            "account": item["account"], "creator": item["creator"], "ai_requests": 0,
            "source_requests": 0, "ai_cost": 0.0, "source_cost": 0.0,
        })
        row["ai_requests"] += 1
        row["ai_cost"] += float(item["cost_cad"] or 0)
    for item in source_rows:
        key = (item["account"], item["creator"])
        row = groups.setdefault(key, {
            "account": item["account"], "creator": item["creator"], "ai_requests": 0,
            "source_requests": 0, "ai_cost": 0.0, "source_cost": 0.0,
        })
        row["source_requests"] += int(item["source_requests"] or 0)
        row["source_cost"] += float(item["cost_cad"] or 0)
    for row in groups.values():
        row["total"] = row["ai_cost"] + row["source_cost"]

    daily: dict[date, dict[str, Any]] = {}
    for kind, values in (("ai", ai_rows), ("search", source_rows)):
        for item in values:
            day = item["time"].astimezone(TZ).date()
            row = daily.setdefault(day, {"day": day, "ai": 0.0, "search": 0.0, "ai_requests": 0, "source_requests": 0})
            row[kind] += float(item["cost_cad"] or 0)
            row["ai_requests" if kind == "ai" else "source_requests"] += (
                1 if kind == "ai" else int(item["source_requests"] or 0)
            )
    return {
        "totals": {
            "ai": ai_total, "search": source_total, "hosting": hosting,
            "total": ai_total + source_total + hosting,
            "ai_requests": len(ai_rows),
            "source_requests": sum(int(row["source_requests"] or 0) for row in source_rows),
            "api_requests": len(ai_rows) + len(source_rows),
            "estimated": sum(bool(row["estimated"]) for row in ai_rows),
        },
        "groups": sorted(groups.values(), key=lambda item: item["total"], reverse=True),
        "ai_models": sorted(ai_models.values(), key=lambda item: item["cost"], reverse=True),
        "ai_requests": ai_rows[:1000],
        "source_requests": source_rows[:1000],
        "detail_truncated": {
            "ai": len(ai_rows) > 1000,
            "source": len(source_rows) > 1000,
        },
        "daily": [daily[key] for key in sorted(daily)[-90:]],
    }


def json_usage(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return value
    if not value:
        return {}
    import json

    try:
        result = json.loads(value)
        return result if isinstance(result, dict) else {}
    except (TypeError, ValueError):
        return {}


def overview(cursor: Any, now: datetime, selection: dict[str, Any]) -> dict[str, Any]:
    all_runs = runs(cursor, selection)
    cost = costs(cursor, now, selection)
    counts = {
        group: sum(run["group"] == group for run in all_runs)
        for group in ("published", "failed", "skipped", "upcoming", "other")
    }
    return {
        "period": selection["period"],
        "start": selection["start"],
        "filters": filter_options(cursor),
        "summary": {
            "posts": counts["published"],
            "source_requests": cost["totals"]["source_requests"],
            "source_cost": cost["totals"]["search"],
            "ai_requests": cost["totals"]["ai_requests"],
            "ai_cost": cost["totals"]["ai"],
            "failed": counts["failed"],
            "skipped": counts["skipped"],
        },
        "costs": {
            "totals": cost["totals"],
            "daily": cost["daily"],
        },
        "upcoming": upcoming(cursor, selection),
        "accounts": rows(
            cursor, "SELECT account_id AS account, status, instagram_account_name AS instagram, "
            "youtube_account_name AS youtube FROM clipper.account ORDER BY account_id",
        ),
        "caches": rows(
            cursor, "SELECT f.account_id AS account, f.creator_id AS creator, "
            "jsonb_array_length(f.candidate_cache->'items') AS clips, "
            "f.candidate_cache_updated_at AS updated_at FROM clipper.account_creator_flow f "
            "WHERE f.candidate_cache IS NOT NULL ORDER BY f.account_id, f.creator_id",
        ),
    }


def clips(cursor: Any, selection: dict[str, Any]) -> list[dict[str, Any]]:
    clauses = ["c.stage='published'", "c.post_view_count IS NOT NULL"]
    params: list[Any] = []
    if selection["start"] is not None:
        clauses.append("c.published_at >= %s")
        params.append(selection["start"])
    if selection["account"]:
        clauses.append("c.account_id=%s")
        params.append(selection["account"])
    if selection["creator"]:
        clauses.append("(c.creator_id=%s OR c.creator_name=%s)")
        params.extend([selection["creator"], selection["creator"]])
    return rows(
        cursor,
        "SELECT c.account_id AS account, c.creator_id, c.creator_name AS creator, "
        "c.account_id || '/' || c.creator_id AS flow, c.platform, c.source_clip_id AS clip_id, "
        "c.post_view_count AS views, c.published_at, c.post_views_checked_at AS checked_at, c.post_url "
        "FROM clipper.clip c WHERE " + " AND ".join(clauses) + " ORDER BY c.post_view_count DESC",
        params,
    )


def errors(cursor: Any, selection: dict[str, Any]) -> dict[str, Any]:
    event_clauses: list[str] = []
    event_params: list[Any] = []
    if selection["start"] is not None:
        event_clauses.append("occurred_at >= %s")
        event_params.append(selection["start"])
    if selection["account"]:
        event_clauses.append("account_id=%s")
        event_params.append(selection["account"])
    if selection["creator"]:
        event_clauses.append("creator_id=%s")
        event_params.append(selection["creator"])
    event_where = " WHERE " + " AND ".join(event_clauses) if event_clauses else ""
    events = rows(
        cursor,
        "SELECT id, category, dag_id, task_id, dag_run_id, run_id, account_id AS account, "
        "creator_id AS creator, platform, stage, error, log_url, occurred_at AS time "
        "FROM clipper.error_event" + event_where + " ORDER BY occurred_at DESC LIMIT 1000",
        event_params,
    )
    run_errors = [
        {
            "category": "runs", "run_id": run["run_id"], "account": run["account"],
            "creator": run["creator"], "platform": run["platform"], "stage": run["stage"],
            "error": run["detail"], "time": run["time"],
        }
        for run in runs(cursor, selection) if run["group"] == "failed"
    ]
    ai_errors: list[dict[str, Any]] = []
    search_errors: list[dict[str, Any]] = []
    ai_where, ai_params = _host_alias_where("g", selection, at="occurred_at")
    ai_query = (
        "SELECT g.account_id AS account, g.creator, g.run_id, g.stage, "
        "g.finish_reason, g.unknown_reason, g.occurred_at::timestamptz AS time "
        "FROM clipper.reporting_gemini g" + ai_where
        + " AND (g.finish_reason NOT IN ('STOP','MAX_TOKENS') OR g.unknown_reason <> 'complete') "
        if ai_where else
        "SELECT g.account_id AS account, g.creator, g.run_id, g.stage, "
        "g.finish_reason, g.unknown_reason, g.occurred_at::timestamptz AS time "
        "FROM clipper.reporting_gemini g WHERE "
        "(g.finish_reason NOT IN ('STOP','MAX_TOKENS') OR g.unknown_reason <> 'complete') "
    )
    ai_errors.extend(rows(cursor, ai_query, ai_params))
    source_where, source_params = _host_alias_where("a", selection, at="occurred_at")
    source_errors = (
        "SELECT a.account_id AS account, a.creator, a.run_id, a.occurred_at::timestamptz AS time "
        "FROM clipper.reporting_apify a" + source_where + " AND a.results IS NULL"
        if source_where else
        "SELECT a.account_id AS account, a.creator, a.run_id, a.occurred_at::timestamptz AS time "
        "FROM clipper.reporting_apify a WHERE a.results IS NULL"
    )
    search_errors.extend(rows(cursor, source_errors, source_params))
    for row in ai_errors:
        row["category"] = "ai"
        row["error"] = f"{row.pop('finish_reason')}: {row.pop('unknown_reason')}"
    for row in search_errors:
        row.update({"category": "search", "stage": "source", "error": "Search request usage was unavailable."})

    sections = {
        "runs": run_errors,
        "airflow": [item for item in events if item["category"] == "airflow"],
        "schedule": [item for item in events if item["category"] == "schedule"],
        "ai": ai_errors + [item for item in events if item["category"] == "ai"],
        "search": search_errors + [item for item in events if item["category"] == "search"],
    }
    return {
        "counts": {name: len(items) for name, items in sections.items()},
        "total": sum(len(items) for items in sections.values()),
        "sections": sections,
    }


def readable_tables(cursor: Any, *, include_views: bool = False) -> list[str]:
    excluded = "" if include_views else "AND c.relname <> 'ai_costs'"
    return [
        row["name"] for row in rows(
            cursor,
            "SELECT c.relname AS name FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace "
            f"WHERE n.nspname='clipper' AND c.relkind IN ('r','v') {excluded} "
            "AND has_table_privilege(c.oid,'SELECT') ORDER BY 1",
        )
    ]


def tables(cursor: Any, *, admin: bool = False) -> list[dict[str, Any]]:
    return [
        {"name": name, **rows(
            cursor, sql.SQL("SELECT count(*) AS rows FROM clipper.{}").format(sql.Identifier(name)),
        )[0]}
        for name in readable_tables(cursor, include_views=admin)
    ]


def table(
    cursor: Any, name: str, sort: str, direction: str, page: int, search: str,
    *, admin: bool = False,
) -> dict[str, Any]:
    if name not in readable_tables(cursor, include_views=admin):
        raise LookupError("Unknown table.")
    columns = [
        row["name"] for row in rows(
            cursor,
            "SELECT column_name AS name FROM information_schema.columns "
            "WHERE table_schema='clipper' AND table_name=%s ORDER BY ordinal_position",
            (name,),
        )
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
        where = sql.SQL(
            " WHERE CASE WHEN t::text ILIKE %s THEN regexp_replace(t::text, %s, '', 'g') "
            "ILIKE %s ELSE false END"
        )
        params = [f"%{escaped}%", SECRET_VALUE, f"%{escaped}%"]
    cursor.execute(sql.SQL("SELECT count(*) ") + source + where, params)
    total = cursor.fetchone()[0]
    order = sql.Identifier(sort)
    if sort in NUMERIC_TEXT:
        order = sql.SQL("NULLIF({}, '')::numeric").format(order)
    cursor.execute(
        sql.SQL("SELECT * ") + source + where
        + sql.SQL(" ORDER BY {} {} NULLS LAST LIMIT %s OFFSET %s").format(
            order, sql.SQL(direction.upper()),
        ),
        [*params, PAGE_SIZE, page * PAGE_SIZE],
    )
    return {
        "name": name, "columns": columns,
        "rows": [dict(zip(columns, row)) for row in cursor.fetchall()],
        "total": total, "page": page, "page_size": PAGE_SIZE, "sort": sort,
        "direction": direction,
    }
