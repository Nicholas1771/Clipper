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
        result["flow_name"] = parts[1] if len(parts) == 2 else flow
    else:
        result["flow_name"] = ""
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
    if selection["flow_name"]:
        clauses.append(f"{alias}.flow_name = %s")
        params.append(selection["flow_name"])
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
    if selection["flow_name"]:
        clauses.append(
            f"EXISTS (SELECT 1 FROM clipper.clip flow_clip "
            f"WHERE flow_clip.account_id={alias}.account_id AND flow_clip.run_id={alias}.run_id "
            "AND flow_clip.flow_name=%s AND flow_clip.stage <> 'rejected')"
        )
        params.append(selection["flow_name"])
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
        cursor, "SELECT account_id || '/' || flow_name AS flow, account_id AS account, creator_id AS creator "
        "FROM clipper.account_creator_flow ORDER BY account_id, flow_name",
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
    if selection["flow_name"]:
        where.append("c.flow_name = %s")
        params.append(selection["flow_name"])
    suffix = " WHERE " + " AND ".join(where) if where else ""
    query = (
        "SELECT c.account_id AS account, c.creator_id AS creator_id, "
        "c.creator_name AS creator, c.account_id || '/' || c.flow_name AS flow, "
        "c.platform, c.stage, c.slot_at AS time, c.run_id, c.queue_run_dir, "
        "c.post_url, "
        "COALESCE(CASE WHEN c.stage='published' THEN c.source_clip_id ELSE c.error END, '') "
        "AS detail, "
        "COALESCE((SELECT sum(a.results) FROM clipper.reporting_apify a "
        "WHERE a.account_id=c.account_id AND a.run_id=c.run_id), 0) AS source_requests, "
        "(SELECT count(*) FROM clipper.reporting_apify a "
        "WHERE a.account_id=c.account_id AND a.run_id=c.run_id) "
        "+ (SELECT count(*) FROM clipper.reporting_gemini a "
        "WHERE a.account_id=c.account_id AND a.run_id=c.run_id) AS api_requests, "
        "(c.kind='clip' AND c.source_clip_id IS NOT NULL "
        "AND NOT EXISTS (SELECT 1 FROM clipper.reporting_apify a "
        "WHERE a.account_id=c.account_id AND a.run_id=c.run_id)) AS sourced_from_cache "
        f"FROM clipper.clip c {suffix} "
    )
    query += " AND c.stage <> 'rejected'" if suffix else " WHERE c.stage <> 'rejected'"
    result = rows(cursor, query, params)
    for row in result:
        row["group"] = STAGE_GROUPS.get(row["stage"], "other")
    result.sort(key=lambda row: row["time"], reverse=True)
    return result


def missed_runs(cursor: Any, selection: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        run for run in runs(cursor, selection)
        if run["stage"] in {"failed", "publish_uncertain", "skipped"}
    ]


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
    if selection["flow_name"]:
        clauses.append("c.flow_name=%s")
        params.append(selection["flow_name"])
    return rows(
        cursor,
        "SELECT c.account_id AS account, c.creator_id, c.creator_name AS creator, "
        "c.account_id || '/' || c.flow_name AS flow, c.platform, c.stage, c.slot_at AS time, c.run_id "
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
    missed = [run for run in all_runs if run["stage"] in {"failed", "publish_uncertain", "skipped"}]
    scheduled = [
        run for run in all_runs if run["stage"] not in {"rejected"}
    ]
    graph = overview_graph(cursor, now, selection)
    return {
        "period": selection["period"],
        "start": selection["start"],
        "filters": filter_options(cursor),
        "summary": {
            "posts": counts["published"],
            "scheduled": len(scheduled),
            "successful": counts["published"],
            "missed": len(missed),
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
        "graphs": graph,
        "upcoming": upcoming(cursor, selection),
        "accounts": rows(
            cursor, "SELECT account_id AS account, status, instagram_account_name AS instagram, "
            "youtube_account_name AS youtube FROM clipper.account"
            + (" WHERE account_id=%s" if selection["account"] else "")
            + " ORDER BY account_id",
            (selection["account"],) if selection["account"] else None,
        ),
        "caches": rows(
            cursor, "SELECT f.account_id AS account, f.flow_name, "
            "f.creator_id AS creator, "
            "jsonb_array_length(f.candidate_cache->'items') AS clips, "
            "f.candidate_cache_updated_at AS updated_at FROM clipper.account_creator_flow f "
            "WHERE f.candidate_cache IS NOT NULL"
            + (" AND f.account_id=%s" if selection["account"] else "")
            + (" AND f.creator_id=%s" if selection["creator"] else "")
            + (" AND f.flow_name=%s" if selection["flow_name"] else "")
            + " ORDER BY f.account_id, f.flow_name",
            tuple(
                value for value in (
                    selection["account"] if selection["account"] else None,
                    selection["creator"] if selection["creator"] else None,
                    selection["flow_name"] if selection["flow_name"] else None,
                ) if value is not None
            ) or None,
        ),
    }


def overview_graph(cursor: Any, now: datetime, selection: dict[str, Any]) -> dict[str, list[dict[str, Any]]]:
    start = selection["start"]
    period = selection["period"]
    if period == "hour":
        resolution, interval = "minute", timedelta(minutes=1)
        trunc = "date_trunc('minute', %s)"
    elif period == "today":
        resolution, interval = "hour", timedelta(hours=1)
        trunc = "date_trunc('hour', %s)"
    elif period == "all":
        resolution, interval = "month", None
        trunc = "date_trunc('month', %s)"
    else:
        resolution, interval = "day", timedelta(days=1)
        trunc = "date_trunc('day', %s)"
    lower = start or (now.astimezone(TZ) - timedelta(days=3650))
    upper = now.astimezone(TZ)

    run_where = "c.slot_at >= %s AND c.stage <> 'rejected'"
    params: list[Any] = [lower]
    if selection["account"]:
        run_where += " AND c.account_id=%s"
        params.append(selection["account"])
    if selection["creator"]:
        run_where += " AND (c.creator_id=%s OR c.creator_name=%s)"
        params.extend([selection["creator"], selection["creator"]])
    if selection["flow_name"]:
        run_where += " AND c.flow_name=%s"
        params.append(selection["flow_name"])
    slot_rows = rows(
        cursor,
        "SELECT c.slot_at, c.stage FROM clipper.clip c WHERE " + run_where,
        params,
    )

    ai_where, ai_params = _host_alias_where("g", selection, at="occurred_at")
    source_where, source_params = _host_alias_where("a", selection, at="occurred_at")
    ai_buckets = rows(
        cursor,
        f"SELECT date_trunc('{resolution}', g.occurred_at::timestamptz AT TIME ZONE "
        f"'America/New_York') AS bucket, "
        "count(*) FILTER (WHERE g.finish_reason IN ('STOP','MAX_TOKENS')) AS success, "
        "count(*) FILTER (WHERE COALESCE(g.unknown_reason,'') NOT IN ('','unpriced model') OR "
        "(COALESCE(g.finish_reason,'')='' AND g.usage_json IS NULL)) AS failed "
        "FROM clipper.reporting_gemini g" + ai_where + " GROUP BY 1",
        ai_params,
    )
    source_buckets = rows(
        cursor,
        f"SELECT date_trunc('{resolution}', a.occurred_at::timestamptz AT TIME ZONE "
        f"'America/New_York') AS bucket, "
        "count(*) FILTER (WHERE a.results IS NOT NULL) AS success, "
        "count(*) FILTER (WHERE a.results IS NULL) AS failed "
        "FROM clipper.reporting_apify a" + source_where + " GROUP BY 1",
        source_params,
    )
    buckets: dict[datetime, dict[str, int]] = {}

    def bucket(value: datetime) -> datetime:
        value = value.astimezone(TZ)
        if resolution == "minute":
            return value.replace(second=0, microsecond=0)
        if resolution == "hour":
            return value.replace(minute=0, second=0, microsecond=0)
        if resolution == "month":
            return value.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        return value.replace(hour=0, minute=0, second=0, microsecond=0)

    for item in slot_rows:
        row = buckets.setdefault(bucket(item["slot_at"]), {
            "scheduled": 0, "successful": 0, "missed": 0,
            "source_success": 0, "source_failed": 0, "ai_success": 0, "ai_failed": 0,
        })
        if item["stage"] in {
            "pending", "queued", "source", "ai", "editor", "publisher", "publishing",
            "published", "failed", "publish_uncertain", "skipped",
        }:
            row["scheduled"] += 1
        if item["stage"] == "published":
            row["successful"] += 1
        elif item["stage"] in {"failed", "publish_uncertain", "skipped"}:
            row["missed"] += 1
    for item in source_buckets:
        key = item["bucket"].replace(tzinfo=TZ) if item["bucket"].tzinfo is None else item["bucket"]
        row = buckets.setdefault(bucket(key), {
            "scheduled": 0, "successful": 0, "missed": 0,
            "source_success": 0, "source_failed": 0, "ai_success": 0, "ai_failed": 0,
        })
        row["source_success"] += int(item["success"])
        row["source_failed"] += int(item["failed"])
    for item in ai_buckets:
        key = item["bucket"].replace(tzinfo=TZ) if item["bucket"].tzinfo is None else item["bucket"]
        row = buckets.setdefault(bucket(key), {
            "scheduled": 0, "successful": 0, "missed": 0,
            "source_success": 0, "source_failed": 0, "ai_success": 0, "ai_failed": 0,
        })
        row["ai_success"] += int(item["success"])
        row["ai_failed"] += int(item["failed"])

    if interval is not None:
        current = bucket(lower)
        last = bucket(upper)
        while current <= last:
            buckets.setdefault(current, {
                "scheduled": 0, "successful": 0, "missed": 0,
                "source_success": 0, "source_failed": 0, "ai_success": 0, "ai_failed": 0,
            })
            current += interval
    return {
        "resolution": resolution,
        "posts": [bucket_label(key, resolution, values) for key, values in sorted(buckets.items())],
        "requests": [bucket_label(key, resolution, values) for key, values in sorted(buckets.items())],
    }


def bucket_label(value: datetime, resolution: str, values: dict[str, int]) -> dict[str, Any]:
    if resolution == "minute":
        label = value.strftime("%Y%m%d %H%M")
    elif resolution == "hour":
        label = value.strftime("%Y%m%d %H")
    elif resolution == "month":
        label = value.strftime("%Y-%m")
    else:
        label = value.strftime("%Y%m%d")
    return {"bucket": value.isoformat(), "label": label, **values}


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
    if selection["flow_name"]:
        clauses.append("c.flow_name=%s")
        params.append(selection["flow_name"])
    return rows(
        cursor,
        "SELECT c.account_id AS account, c.creator_id, c.creator_name AS creator, "
        "c.account_id || '/' || c.flow_name AS flow, c.platform, c.source_clip_id AS clip_id, "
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
    if selection["flow_name"]:
        event_clauses.append(
            "EXISTS (SELECT 1 FROM clipper.clip flow_clip "
            "WHERE flow_clip.account_id=error_event.account_id "
            "AND flow_clip.run_id=error_event.run_id "
            "AND flow_clip.flow_name=%s AND flow_clip.stage <> 'rejected')"
        )
        event_params.append(selection["flow_name"])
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
        "c.platform, g.finish_reason, g.unknown_reason, g.occurred_at::timestamptz AS time "
        "FROM clipper.reporting_gemini g LEFT JOIN clipper.clip c "
        "ON c.account_id=g.account_id AND c.run_id=g.run_id AND c.stage <> 'rejected' " + ai_where
        + " AND (COALESCE(g.unknown_reason,'') NOT IN ('', 'unpriced model') "
        "OR (COALESCE(g.finish_reason,'')='' AND g.usage_json IS NULL)) "
        if ai_where else
        "SELECT g.account_id AS account, g.creator, g.run_id, g.stage, "
        "c.platform, g.finish_reason, g.unknown_reason, g.occurred_at::timestamptz AS time "
        "FROM clipper.reporting_gemini g LEFT JOIN clipper.clip c "
        "ON c.account_id=g.account_id AND c.run_id=g.run_id AND c.stage <> 'rejected' "
        "WHERE COALESCE(g.unknown_reason,'') NOT IN ('', 'unpriced model') "
        "OR (COALESCE(g.finish_reason,'')='' AND g.usage_json IS NULL) "
    )
    ai_errors.extend(rows(cursor, ai_query, ai_params))
    source_where, source_params = _host_alias_where("a", selection, at="occurred_at")
    source_errors = (
        "SELECT a.account_id AS account, a.creator, a.run_id, a.occurred_at::timestamptz AS time, "
        "c.platform FROM clipper.reporting_apify a LEFT JOIN clipper.clip c "
        "ON c.account_id=a.account_id AND c.run_id=a.run_id AND c.stage <> 'rejected' "
        + source_where + " AND a.results IS NULL"
        if source_where else
        "SELECT a.account_id AS account, a.creator, a.run_id, a.occurred_at::timestamptz AS time, "
        "c.platform FROM clipper.reporting_apify a LEFT JOIN clipper.clip c "
        "ON c.account_id=a.account_id AND c.run_id=a.run_id AND c.stage <> 'rejected' "
        "WHERE a.results IS NULL"
    )
    search_errors.extend(rows(cursor, source_errors, source_params))
    for row in ai_errors:
        row["category"] = "ai"
        finish = row.pop("finish_reason") or "No usable response"
        reason = row.pop("unknown_reason")
        row["error"] = f"{finish}: {reason}" if reason else finish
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
    *, admin: bool = False, page_size: int = PAGE_SIZE,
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
    if sort and sort != "none" and sort not in columns:
        raise LookupError("Unknown column.")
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
    if sort == "none":
        cursor.execute(
            sql.SQL("SELECT * ") + source + where + sql.SQL(" LIMIT %s OFFSET %s"),
            [*params, page_size, page * page_size],
        )
        return {
            "name": name, "columns": columns,
            "rows": [dict(zip(columns, row)) for row in cursor.fetchall()],
            "total": total, "page": page, "page_size": page_size,
            "sort": "none", "direction": "",
        }
    if not sort:
        sort = next((column for column in DEFAULT_SORT if column in columns), columns[0])
        direction = direction or "desc"
    if sort not in columns:
        raise LookupError("Unknown column.")
    direction = "desc" if direction == "desc" else "asc"
    order = sql.Identifier(sort)
    if sort in NUMERIC_TEXT:
        order = sql.SQL("NULLIF({}, '')::numeric").format(order)
    cursor.execute(
        sql.SQL("SELECT * ") + source + where
        + sql.SQL(" ORDER BY {} {} NULLS LAST LIMIT %s OFFSET %s").format(
            order, sql.SQL(direction.upper()),
        ),
        [*params, page_size, page * page_size],
    )
    return {
        "name": name, "columns": columns,
        "rows": [dict(zip(columns, row)) for row in cursor.fetchall()],
        "total": total, "page": page, "page_size": page_size, "sort": sort,
        "direction": direction,
    }
