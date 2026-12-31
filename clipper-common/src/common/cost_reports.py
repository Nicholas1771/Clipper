from datetime import datetime
from decimal import Decimal

from common import reporting_store
from common.gemini_usage import GeminiUsage
from common.reporting import LITESCRAPE_CAD_PER_1000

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
