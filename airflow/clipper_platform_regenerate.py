from __future__ import annotations

from copy import deepcopy
from dataclasses import replace
from datetime import datetime, timezone
import json
import sys
from zoneinfo import ZoneInfo

from clipper_schedule_utils import account_configs, new_slots, selected_accounts
from clipper_state import connect_state_db, lock_account_controls
from clipscheduler.runner import ClipSchedulerRunner
from common.run_store import ACTIVE_STAGES


def regenerate_platform(selector: str, platform: str, now: datetime) -> list[dict]:
    if platform not in {"instagram", "youtube"}:
        raise ValueError("Select exactly one platform.")
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("Current time must be timezone aware.")
    accounts = selected_accounts(selector)
    configs = account_configs(accounts)
    for account, config in configs.items():
        if platform == "youtube":
            configs[account] = replace(
                config,
                schedule_start_hour=config.youtube_start_hour,
                schedule_end_hour=config.youtube_end_hour,
            )

    from psycopg2.extras import Json

    connection = connect_state_db()
    try:
        with connection:
            with connection.cursor() as cursor:
                lock_account_controls(cursor)
                cursor.execute(
                    "SELECT account_id, stage FROM clipper.clip "
                    "WHERE account_id=ANY(%s) AND stage = ANY(%s) LIMIT 1",
                    (accounts, list(ACTIVE_STAGES)),
                )
                active = cursor.fetchone()
                if active:
                    raise RuntimeError(f"Account {active[0]} has active work ({active[1]}); try again later.")
                results = []
                for account in accounts:
                    config = configs[account]
                    local_now = now.astimezone(ZoneInfo(config.timezone_name))
                    day = local_now.date()
                    cursor.execute(
                        "SELECT plan FROM clipper.platform_daily_plans "
                        "WHERE account_id=%s AND platform=%s AND local_date=%s FOR UPDATE",
                        (account, platform, day),
                    )
                    row = cursor.fetchone()
                    if row is None or not isinstance(row[0], dict):
                        raise RuntimeError(f"No valid {platform} plan exists today for {account}.")
                    plan = deepcopy(row[0])
                    slots = plan.get("slots")
                    if (plan.get("account_id") != account or plan.get("platform") != platform
                            or plan.get("day") != day.isoformat() or not isinstance(slots, list)):
                        raise RuntimeError("The stored platform plan has an invalid identity or shape.")
                    cursor.execute(
                        "SELECT slot_key, slot_at, stage, kind FROM clipper.clip "
                        "WHERE account_id=%s AND local_date=%s AND slot_key LIKE %s AND stage <> 'rejected' "
                        "ORDER BY slot_key FOR UPDATE",
                        (account, day, f"{platform}-%"),
                    )
                    rows = cursor.fetchall()
                    expected = {f"{platform}-{index:03d}" for index in range(len(slots))}
                    if {row[0] for row in rows} != expected:
                        raise RuntimeError("The platform plan and persisted runs differ.")
                    if any(row[3] == "youtube_replay" and row[2] == "pending" for row in rows):
                        raise RuntimeError("Pending YouTube replay slots cannot safely be regenerated.")
                    pending = sorted((row for row in rows if row[2] == "pending"), key=lambda row: row[1])
                    occupied = [row[1] for row in rows if row[2] != "pending"]
                    times = new_slots(ClipSchedulerRunner(config), local_now, len(pending), occupied) if pending else []
                    for (key, _, _, _), when in zip(pending, times):
                        index = int(key.removeprefix(f"{platform}-"))
                        if not isinstance(slots[index], dict) or slots[index].get("slot_key") != key:
                            raise RuntimeError(f"Invalid platform plan slot {key}.")
                        slots[index]["slot_at"] = when.isoformat()
                        cursor.execute(
                            "UPDATE clipper.clip SET slot_at=%s, updated_at=now() "
                            "WHERE account_id=%s AND local_date=%s AND slot_key=%s AND stage='pending'",
                            (when, account, day, key),
                        )
                        if cursor.rowcount != 1:
                            raise RuntimeError(f"Slot {key} changed while regenerating.")
                    cursor.execute(
                        "UPDATE clipper.platform_daily_plans SET plan=%s "
                        "WHERE account_id=%s AND platform=%s AND local_date=%s",
                        (Json(plan), account, platform, day),
                    )
                    results.append({"account_id": account, "platform": platform, "date": day.isoformat(),
                                    "slots": [when.isoformat() for when in times]})
                return results
    finally:
        connection.close()


def main() -> int:
    if len(sys.argv) != 3:
        raise SystemExit("Usage: clipper_platform_regenerate.py <account-id|all> <instagram|youtube>")
    print(json.dumps(regenerate_platform(sys.argv[1], sys.argv[2], datetime.now(timezone.utc))))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
