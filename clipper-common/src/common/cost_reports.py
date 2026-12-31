from datetime import datetime, time
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo

from common import reporting_store
from common.gemini_usage import GeminiUsage
from common.reporting import LITESCRAPE_CAD_PER_1000

LIGHTSAIL_DAILY_CAD = Decimal("2.19") * Decimal("1.4021") / 11


def initialize_monthly_tracking(repo_root: Path, now: datetime) -> datetime:
    return reporting_store.initialize_tracking(now)


def usage_between(account_id: str, start: datetime, end: datetime) -> tuple[list[dict], GeminiUsage]:
    search, ai = reporting_store.usage_between(account_id, start, end)
    return search, GeminiUsage(tuple(ai))


def search_cost(rows: list[dict]) -> Decimal:
    return sum(
        (
            Decimal(row["results"] or 0)
            * Decimal(row.get("cad_per_1000") or LITESCRAPE_CAD_PER_1000)
            / 1000
            for row in rows
        ),
        Decimal(0),
    )


def cost_lines(search: Decimal, ai: Decimal, hosting: Decimal) -> list[str]:
    return [
        f"Total cost: ${search + ai + hosting:.2f} CAD",
        f"Search cost: ${search:.2f} CAD",
        f"AI cost: ${ai:.2f} CAD",
        f"Hosting cost: ${hosting:.2f} CAD",
    ]


def usage_lines(search: list[dict], ai: GeminiUsage) -> list[str]:
    lines = [
        f"Search requests: {sum(row['results'] or 0 for row in search):,}",
        f"Search cost: ${search_cost(search):.2f} CAD",
        f"AI calls: {len(ai.rows):,}",
        f"AI cost: ${ai.cost_cad:.2f} CAD",
    ]
    for model in sorted({row["actual_model"] for row in ai.rows}):
        usage = GeminiUsage(tuple(row for row in ai.rows if row["actual_model"] == model))
        lines.append(f"{model}: ${usage.cost_cad:.2f} CAD")
    return lines


def monthly_cost_lines(repo_root: Path, accounts: list[str], now: datetime, tz_name: str, daily_hosting: Decimal) -> list[str]:
    started = initialize_monthly_tracking(repo_root, now)
    tz = ZoneInfo(tz_name)
    local = now.astimezone(tz)
    month_start = datetime.combine(local.date().replace(day=1), time.min, tz)
    start = max(started, month_start)
    search_total = ai_total = Decimal(0)
    for account_id in accounts:
        search, ai = usage_between(account_id, start, now)
        search_total += search_cost(search)
        ai_total += ai.cost_cad
    days = max(0, (local.date() - start.astimezone(tz).date()).days + 1)
    return cost_lines(search_total, ai_total, daily_hosting * days)
