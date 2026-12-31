from __future__ import annotations

import contextlib
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import date, datetime, timezone
from decimal import Decimal
import logging
from pathlib import Path
import psycopg2
from uuid import uuid4

from common import candidate_store, reporting_store
from common.job import current_account

logger = logging.getLogger(__name__)
# Litescrape charges US$0.15 per 1,000 successful requests, at 1.4021 CAD per USD.
LITESCRAPE_CAD_PER_1000 = Decimal("0.210315")
_usage_run: ContextVar[str | None] = ContextVar("search_usage_run", default=None)


@contextlib.contextmanager
def sourcing_run():
    run_id = uuid4().hex
    token = _usage_run.set(run_id)
    try:
        yield run_id
    finally:
        _usage_run.reset(token)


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
        current_account(), _usage_run.get() or uuid4().hex, now or datetime.now(timezone.utc),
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


def record_post(
    queue_dir: Path, scheduled_for: str, platforms: list[str], status: str, detail: str = "", *, creator: str = ""
) -> bool:
    if not scheduled_for:
        logger.warning("Cannot record %s post status without a scheduled time in %s.", status, queue_dir)
        return False
    try:
        reporting_store.record_post(current_account(), scheduled_for, platforms, status, detail, creator=creator)
        return True
    except psycopg2.Error:
        # Accounting must not turn a successful external publish into a publish failure.
        logger.exception("Could not persist %s post status in %s.", status, queue_dir)
        return False


def _slot_has_published_post(queue_dir: Path, scheduled_for: str) -> bool | None:
    try:
        return reporting_store.slot_has_published_post(current_account(), scheduled_for)
    except psycopg2.Error:
        logger.exception("Could not verify whether the scheduled slot published in %s.", queue_dir)
        return None


def record_stage_failure(queue_dir: Path, stage: str, error: Exception, *, final: bool = False) -> bool:
    account = current_account()
    from common.run_state_store import load_stage_state, save_stage_state
    state = load_stage_state(account, "scheduler", "scheduler")
    try:
        if not state:
            return False
        phases = {
            "ClipSourcer": {"scheduled", "source_failed"},
            "ClipAI": {"scheduled", "source_consumed"},
            "ClipEditor": {"ai_processed"},
            "ClipPublisher": {"edited", "publishing"},
        }
        if not isinstance(state, dict) or state.get("phase") not in phases.get(stage, set()):
            return False
        scheduled_for = str(state.get("scheduled_for") or "")
        if not scheduled_for:
            return False
        failure_message = str(error).strip() or "The stage raised an exception without an error message."
        has_published_post = _slot_has_published_post(queue_dir, scheduled_for)
        previous_failure = {
            key: state.get(key)
            for key in ("failure_stage", "failure_type", "failure_details")
        }
        if not final or not previous_failure["failure_details"]:
            state.update({
                "failure_stage": stage,
                "failure_type": type(error).__name__,
                "failure_details": failure_message,
            })
        save_stage_state(account, "scheduler", "scheduler", str(state.get("phase") or ""), state)
        if not has_published_post:
            record_post(
                queue_dir, scheduled_for,
                state.get("platforms") or ["instagram"], "failed", f"{stage}: {failure_message}",
                creator=str(state.get("creator_name") or ""),
            )
        if final and has_published_post is None:
            logger.warning("Withholding the %s failure alert because the slot's publish outcome is unknown.", stage)
        if final and has_published_post is False and state.get("failure_alert_sent_for") != scheduled_for:
            from common.alerts import send_scheduled_failure_alert

            alert_stage = str(state.get("failure_stage") or stage)
            alert_type = str(state.get("failure_type") or type(error).__name__)
            alert_details = str(state.get("failure_details") or failure_message)
            if failure_message != alert_details:
                alert_details = f"{alert_details}\nScheduled publish did not complete: {failure_message}"
            if send_scheduled_failure_alert(
                queue_dir=queue_dir,
                stage=alert_stage,
                error_type=alert_type,
                details=alert_details,
            ):
                state["failure_alert_sent_for"] = scheduled_for
                save_stage_state(account, "scheduler", "scheduler", str(state.get("phase") or ""), state)
        return True
    except (OSError, ValueError):
        logger.exception("Could not record %s failure in PostgreSQL stage state.", stage)
        return False


def posts_for_day(queue_dir: Path, day: date, tz_name: str, *, account_id: str | None = None) -> list[dict]:
    return reporting_store.posts_for_day(account_id if account_id is not None else current_account(), day, tz_name)


def read_run_reporting(run_dir: Path) -> dict:
    from common.run_state_store import load_queue_state

    payload = load_queue_state(current_account(), run_dir.name).get("run_reporting")
    if payload is None:
        return {}
    if not isinstance(payload, dict):
        raise ValueError(f"Invalid PostgreSQL reporting metadata for run {run_dir.name}.")
    return payload


def cache_remaining_text(creator_id: str, *, compact: bool = False) -> str:
    label = "Search cache count" if compact else "Clips remaining in cache"
    try:
        payload = candidate_store.load_candidate_cache(current_account(), creator_id)
        count = len(payload["items"]) if payload is not None else 0
        return f"{label}: {count:,}\n"
    except (ValueError, RuntimeError, psycopg2.Error) as error:
        logger.warning("Could not count cached clips for creator %s: %s", creator_id or "<unknown>", error)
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
    metadata = read_run_reporting(run_dir) if run_dir is not None and not replay else {}
    creator_id = metadata.get("creator_id")
    if not creator_id and run_dir is not None:
        from common.creators import read_creator

        try:
            creator_id = read_creator(run_dir).get("name")
        except (OSError, ValueError):
            logger.exception("Could not read the creator identity for cache reporting in %s.", run_dir)
    if replay:
        usage_text = SearchUsage().email_text("run", compact=compact)
    elif metadata.get("run_id"):
        try:
            usage_text = search_usage(queue_dir, run_id=metadata["run_id"]).email_text("run", compact=compact)
        except (OSError, psycopg2.Error):
            logger.exception("Could not read search usage for run %s.", metadata["run_id"])
            reason = "usage journal could not be read"
            usage_text = (
                f"Search requests: unknown ({reason})\nSearch cost: unknown ({reason})\n"
                if compact else f"Search requests / estimated cost (run): unknown ({reason})\n"
            )
    else:
        reason = "run predates usage tracking"
        usage_text = (
            f"Search requests: unknown ({reason})\nSearch cost: unknown ({reason})\n"
            if compact else f"Search requests / estimated cost (run): unknown ({reason})\n"
        )
    from common.gemini_usage import gemini_publish_details

    return usage_text + cache_remaining_text(creator_id or "", compact=compact) + "\nGemini AI\n" + gemini_publish_details(queue_dir, run_dir)
