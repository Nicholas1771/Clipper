from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timezone
from decimal import Decimal
import logging
from pathlib import Path
import psycopg2
from uuid import uuid4

from common import candidate_store, reporting_store, run_store
from common.job import current_account, current_job

logger = logging.getLogger(__name__)
# Litescrape charges US$0.15 per 1,000 successful requests, at 1.4021 CAD per USD.
LITESCRAPE_CAD_PER_1000 = Decimal("0.210315")


@dataclass(frozen=True)
class SearchUsage:
    requests: int = 0
    unknown_calls: int = 0
    estimated_cost_cad: Decimal | None = None

    @property
    def cost_cad(self) -> Decimal:
        if self.estimated_cost_cad is not None:
            return self.estimated_cost_cad
        return Decimal(self.requests) * LITESCRAPE_CAD_PER_1000 / 1000

    def email_text(self, scope: str, *, compact: bool = False) -> str:
        text = (
            f"Search requests: {self.requests:,}\n"
            f"Search cost: ${self.cost_cad:.4f} CAD\n"
        ) if compact else (
            f"Search requests ({scope}): {self.requests:,}\n"
            f"Estimated search cost ({scope}): ${self.cost_cad:.4f} CAD\n"
        )
        if self.unknown_calls:
            text += (
                f"WARNING: {self.unknown_calls} search call(s) have unknown usage "
                "and are excluded from this estimate.\n"
            )
        return text


def record_search_usage(
    queue_dir: Path,
    requests: int,
    *,
    now: datetime | None = None,
    cad_per_1000: Decimal = LITESCRAPE_CAD_PER_1000,
) -> None:
    from common.creators import active_creator_name

    reporting_store.record_search(
        current_account(), current_job().run_id or uuid4().hex, now or datetime.now(timezone.utc),
        requests, str(cad_per_1000), active_creator_name.get(),
    )


def search_usage(
    queue_dir: Path, *, run_id: str | None = None, day: date | None = None, tz_name: str = "UTC"
) -> SearchUsage:
    if run_id is not None:
        rows, _ = reporting_store.usage_for_run(current_account(), run_id)
    elif day is not None:
        rows, _ = reporting_store.usage_for_day(current_account(), day, tz_name)
    else:
        raise ValueError("Search usage requires a run_id or day.")
    requests = sum(row["results"] or 0 for row in rows)
    unknown_calls = sum(row["results"] is None for row in rows)
    estimated_cost = sum(
        (Decimal(row["results"] or 0) * Decimal(row["cad_per_1000"]) / 1000 for row in rows),
        Decimal(0),
    )
    return SearchUsage(requests, unknown_calls, estimated_cost if requests else None)


def cache_remaining_text(flow_name: str, *, compact: bool = False) -> str:
    label = "Search cache count" if compact else "Clips remaining in cache"
    try:
        payload = candidate_store.load_candidate_cache(current_account(), flow_name)
        count = len(payload["items"]) if payload is not None else 0
        return f"{label}: {count:,}\n"
    except (ValueError, RuntimeError, psycopg2.Error) as error:
        logger.warning("Could not count cached clips for flow %s: %s", flow_name or "<unknown>", error)
        return f"{label}: unknown (cache could not be read)\n"


def publish_usage_details(
    queue_dir: Path, run_dir: Path | None = None, *, replay: bool = False, compact: bool = False
) -> str:
    """Usage lines for an alert. Never raises: an alert must not be lost because statistics are unavailable."""
    try:
        return _publish_usage_details(queue_dir, run_dir, replay=replay, compact=compact)
    except Exception:
        logger.exception("Could not read usage statistics for an alert.")
        return "Search requests: unknown (usage could not be read)\n"


def _publish_usage_details(queue_dir: Path, run_dir: Path | None, *, replay: bool, compact: bool) -> str:
    run = run_store.run_for_folder(run_dir) if run_dir is not None else None
    flow_name = run.get("flow_name") or run.get("creator_id") if run else ""
    if replay:
        usage_text = SearchUsage().email_text("run", compact=compact)
    elif run:
        try:
            usage_text = search_usage(queue_dir, run_id=run["run_id"]).email_text("run", compact=compact)
        except (OSError, psycopg2.Error):
            logger.exception("Could not read search usage for run %s.", run["run_id"])
            reason = "usage journal could not be read"
            usage_text = (
                f"Search requests: unknown ({reason})\nSearch cost: unknown ({reason})\n"
                if compact else f"Search requests / estimated cost (run): unknown ({reason})\n"
            )
    else:
        reason = "no run recorded for this clip"
        usage_text = (
            f"Search requests: unknown ({reason})\nSearch cost: unknown ({reason})\n"
            if compact else f"Search requests / estimated cost (run): unknown ({reason})\n"
        )
    from common.gemini_usage import gemini_publish_details

    return usage_text + cache_remaining_text(flow_name, compact=compact) + "\nGemini AI\n" + gemini_publish_details(queue_dir, run_dir)
