from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import logging
from pathlib import Path
import sys
from typing import Any
from zoneinfo import ZoneInfo

REPO_ROOT = Path(__file__).resolve().parents[1]
for app in ("clipper-common", "clipper-scheduler", "clipper-publisher", "clipper-sourcer"):
    sys.path.insert(0, str(REPO_ROOT / app / "src"))

from clipper_platform_plan import build_platform_plan, persist_platform_plan
from clipper_platform_notifications import send_schedule_email
from clipper_schedule_utils import selected_accounts
from clipper_state import (
    SLOT_GRACE, connect_state_db, finalize_failed_platform_run, lock_account_controls, platform_is_stopped,
    platform_workflows_active,
)
from clipscheduler.config import AppConfig
from clipscheduler.runner import ClipSchedulerRunner
from common.job import job
from common.logging_utils import configure_app_logging
from common.run_store import ACTIVE_STAGES, WORKING_STAGES
from common.runtime import Runtime, load_runtime

logger = logging.getLogger("clipper.airflow.platform_scheduler")
# Longer than the pipeline DAG's dagrun_timeout, so a live Airflow execution is never closed.
STALE_RUN_AGE = timedelta(hours=2, minutes=30)


def existing_plan(account_id: str, platform: str, local_day: object) -> dict | None:
    connection = connect_state_db()
    try:
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT plan FROM clipper.platform_daily_plans "
                "WHERE account_id = %s AND platform = %s AND local_date = %s",
                (account_id, platform, local_day),
            )
            row = cursor.fetchone()
            if row is None:
                return None
            if not isinstance(row[0], dict):
                raise RuntimeError("Stored platform plan has an invalid shape.")
            return row[0]
    finally:
        connection.close()


def expire_platform_slots(cursor: Any, account_id: str, platform: str, now: datetime) -> None:
    cursor.execute(
        "UPDATE clipper.clip SET stage='skipped', "
        "error='Slot expired before Airflow could start it.', updated_at=now() "
        "WHERE account_id=%s AND slot_key LIKE %s AND stage IN ('pending','queued') "
        "AND execution_owner IS NULL AND slot_at < %s",
        (account_id, f"{platform}-%", now - SLOT_GRACE),
    )


def expire_unprepared_slots(account_id: str, platform: str, now: datetime) -> None:
    connection = connect_state_db()
    try:
        with connection:
            with connection.cursor() as cursor:
                lock_account_controls(cursor)
                expire_platform_slots(cursor, account_id, platform, now)
    finally:
        connection.close()


def release_stale_runs(account_id: str, now: datetime) -> None:
    """Close runs whose Airflow execution ended while its worker was still busy, so nothing is left to resume them."""
    connection = connect_state_db()
    try:
        with connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    "SELECT run_id, execution_owner FROM clipper.clip "
                    "WHERE account_id=%s AND updated_at < %s AND ("
                    "(stage = ANY(%s) AND execution_owner IS NOT NULL) "
                    "OR (stage='queued' AND execution_owner IS NULL AND slot_key LIKE 'platform-adhoc-%%'))",
                    (account_id, now - STALE_RUN_AGE, list(WORKING_STAGES)),
                )
                stale = cursor.fetchall()
    finally:
        connection.close()
    for run_id, owner in stale:
        try:
            if finalize_failed_platform_run(run_id, owner or "0" * 64):
                logger.warning("Closed stale platform run %s; check it before reconciling.", run_id)
        except Exception:
            logger.exception("Could not close stale platform run %s.", run_id)


def dispatch_one(account_id: str, platform: str, now: datetime) -> list[dict[str, str]]:
    if platform not in {"instagram", "youtube"}:
        raise ValueError("Invalid platform.")
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("Current time must be timezone aware.")
    prefix = f"{platform}-%"
    connection = connect_state_db()
    try:
        with connection:
            with connection.cursor() as cursor:
                lock_account_controls(cursor)
                if platform_is_stopped(cursor, account_id, platform):
                    return []
                expire_platform_slots(cursor, account_id, platform, now)
                cursor.execute(
                    "SELECT creator_id, run_id, slot_key, stage, platform FROM clipper.clip "
                    "WHERE account_id=%s AND stage = ANY(%s) "
                    "ORDER BY slot_at, run_id",
                    (account_id, list(ACTIVE_STAGES)),
                )
                active = cursor.fetchall()
                blocked_creators = {str(row[0] or "") for row in active}
                working_creators = {
                    str(row[0] or "") for row in active if row[3] in WORKING_STAGES
                }
                retry = [
                    {"run_id": run_id}
                    for creator, run_id, slot_key, stage, run_platform in active
                    if stage == "queued" and run_platform == platform and str(creator or "") not in working_creators
                ]
                cursor.execute(
                    "WITH first_per_creator AS ("
                    "SELECT DISTINCT ON (creator_id) run_id, creator_id, slot_at "
                    "FROM clipper.clip WHERE account_id=%s AND slot_key LIKE %s "
                    "AND platform=%s AND stage='pending' AND slot_at <= %s AND slot_at >= %s "
                    "AND NOT (creator_id = ANY(%s)) "
                    "ORDER BY creator_id, slot_at, run_id) "
                    "SELECT run_id, slot_at FROM first_per_creator ORDER BY slot_at, run_id FOR UPDATE",
                    (account_id, prefix, platform, now, now - SLOT_GRACE, list(blocked_creators)),
                )
                pending = cursor.fetchall()
                queued = list(retry)
                for run_id, _ in pending:
                    cursor.execute(
                        "UPDATE clipper.clip SET stage='queued', updated_at=now() "
                        "WHERE run_id=%s AND stage='pending' AND stage <> 'rejected'",
                        (run_id,),
                    )
                    if cursor.rowcount != 1:
                        raise RuntimeError("The scheduled run changed during dispatch.")
                    queued.append({"run_id": run_id})
                return queued
    finally:
        connection.close()


def prepare_platform(account_id: str, platform: str, now: datetime, *, dispatch: bool) -> dict | list[dict[str, str]]:
    if platform not in {"instagram", "youtube"}:
        raise ValueError("Invalid platform.")
    if selected_accounts(account_id) != [account_id]:
        raise ValueError("Account is not enabled.")
    runtime = load_runtime(account_id)
    with job(account_id, account_name=runtime.account_name):
        return _prepare_platform(runtime, platform, now, dispatch=dispatch)


def _prepare_platform(runtime: Runtime, platform: str, now: datetime, *, dispatch: bool) -> dict | list[dict[str, str]]:
    account_id = runtime.account_id
    config = AppConfig.from_runtime(runtime)
    local_now = now.astimezone(ZoneInfo(config.timezone_name))
    if not platform_workflows_active(account_id, local_now.date()):
        if dispatch:
            return []
        return {"account_id": account_id, "platform": platform, "day": local_now.date().isoformat(),
                "slot_count": 0, "active": False}
    plan = existing_plan(account_id, platform, local_now.date())
    created = plan is None
    if created:
        plan = persist_platform_plan(build_platform_plan(account_id, platform, config, local_now))
    if plan.get("account_id") != account_id or plan.get("platform") != platform or not isinstance(plan.get("slots"), list):
        raise RuntimeError("The stored platform plan does not match the requested account and platform.")
    if created:
        send_schedule_email(account_id, platform, local_now)
    if not dispatch:
        return {"account_id": account_id, "platform": platform, "day": plan["day"], "slot_count": len(plan["slots"])}
    release_stale_runs(account_id, now)
    if platform == "youtube" and config.youtube_selection_mode == "instagram_top" and plan["slots"]:
        if local_now.hour >= config.youtube_end_hour:
            expire_unprepared_slots(account_id, platform, now)
            return []
        from clippublisher.config import AppConfig as PublisherConfig

        publisher = PublisherConfig.from_runtime(runtime, resolve_media_url=False)
        if not ClipSchedulerRunner(config)._prepare_youtube_selection(local_now, publisher):
            expire_unprepared_slots(account_id, platform, now)
            return []
    return dispatch_one(account_id, platform, now)


def main() -> int:
    configure_app_logging("ClipAirflowPlatformScheduler")
    if len(sys.argv) != 4 or sys.argv[3] not in {"generate", "dispatch"}:
        raise SystemExit("Usage: clipper_platform_scheduler.py <account-id> <instagram|youtube> <generate|dispatch>")
    print(json.dumps(prepare_platform(
        sys.argv[1], sys.argv[2], datetime.now(timezone.utc), dispatch=sys.argv[3] == "dispatch",
    )))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
