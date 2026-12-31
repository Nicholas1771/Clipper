from __future__ import annotations

from dataclasses import replace
from datetime import date, datetime
import random
from typing import Any
from zoneinfo import ZoneInfo

from clipscheduler.config import AppConfig
from clipscheduler.runner import ClipSchedulerRunner
from clipper_state import ACCOUNT_ID_PATTERN, connect_state_db, lock_account_controls


def build_platform_plan(
    account_id: str,
    platform: str,
    config: AppConfig,
    now: datetime,
    *,
    rng: random.Random | None = None,
) -> dict[str, Any]:
    """Build one account/platform plan without persisting or publishing anything."""
    if not ACCOUNT_ID_PATTERN.fullmatch(account_id):
        raise ValueError("Invalid account identifier.")
    if platform not in {"instagram", "youtube"}:
        raise ValueError("Platform must be instagram or youtube.")
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("Current time must be timezone aware.")

    local_now = now.astimezone(ZoneInfo(config.timezone_name))
    generator = rng or random.Random()
    replay = platform == "youtube" and config.youtube_selection_mode == "instagram_top"
    if replay:
        slots = ClipSchedulerRunner(config, rng=generator)._generate_youtube_slots(local_now)
        assignments = [(slot, "", "") for slot in slots]
    else:
        creators = tuple(
            replace(
                creator,
                instagram_posts_per_day=creator.instagram_posts_per_day if platform == "instagram" else 0,
                youtube_posts_per_day=creator.youtube_posts_per_day if platform == "youtube" else 0.0,
            )
            for creator in config.creators
        )
        platform_config = replace(
            config,
            creators=creators,
            schedule_start_hour=config.schedule_start_hour if platform == "instagram" else config.youtube_start_hour,
            schedule_end_hour=config.schedule_end_hour if platform == "instagram" else config.youtube_end_hour,
            instagram_posts_per_day=config.instagram_posts_per_day if platform == "instagram" else 0,
            youtube_posts_per_day=config.youtube_posts_per_day if platform == "youtube" else 0.0,
            youtube_selection_mode="shared",
        )
        plan = ClipSchedulerRunner(platform_config, rng=generator).build_day_plan(local_now)
        assignments = [
            (
                slot,
                plan.creators[index] if plan.creators else "",
                plan.creator_names[index] if plan.creator_names else "",
            )
            for index, slot in enumerate(plan.slots)
        ]

    day = local_now.date()
    slots = []
    for index, (slot, creator_id, creator_name) in enumerate(assignments):
        key = f"{platform}-{index:03d}"
        slots.append({
            "run_id": f"{account_id}-{day:%Y%m%d}-{key}",
            "slot_key": key,
            "slot_at": slot.isoformat(),
            "kind": "youtube_replay" if replay else "clip",
            "platform": platform,
            "creator_id": creator_id,
            "creator_name": creator_name,
        })
    return {
        "account_id": account_id,
        "platform": platform,
        "day": day.isoformat(),
        "timezone": config.timezone_name,
        "slots": slots,
    }


def persist_platform_plan(plan: dict[str, Any]) -> dict[str, Any]:
    """Persist a platform plan and its runs atomically, retaining any existing plan."""
    account = plan.get("account_id")
    platform = plan.get("platform")
    if not isinstance(account, str) or not ACCOUNT_ID_PATTERN.fullmatch(account):
        raise ValueError("Invalid account identifier.")
    if platform not in {"instagram", "youtube"}:
        raise ValueError("Invalid platform.")
    day = date.fromisoformat(plan["day"])
    tz = ZoneInfo(plan["timezone"])
    slots = plan.get("slots")
    if not isinstance(slots, list):
        raise ValueError("Plan slots must be a list.")
    for index, slot in enumerate(slots):
        if not isinstance(slot, dict):
            raise ValueError("Invalid plan slot.")
        expected_key = f"{platform}-{index:03d}"
        if slot.get("slot_key") != expected_key or slot.get("run_id") != f"{account}-{day:%Y%m%d}-{expected_key}":
            raise ValueError("Invalid slot identity.")
        if slot.get("platform") != platform:
            raise ValueError("Each slot must belong to exactly one platform.")
        if slot.get("kind") not in ({"clip", "youtube_replay"} if platform == "youtube" else {"clip"}):
            raise ValueError("Invalid slot kind.")
        slot_at = datetime.fromisoformat(slot["slot_at"])
        if slot_at.tzinfo is None or slot_at.utcoffset() is None or slot_at.astimezone(tz).date() != day:
            raise ValueError("Slot timestamp must be timezone aware and within the plan's local day.")
        if not isinstance(slot.get("creator_id"), str) or not isinstance(slot.get("creator_name"), str):
            raise ValueError("Invalid creator assignment.")

    from psycopg2.extras import Json

    connection = connect_state_db()
    try:
        with connection:
            with connection.cursor() as cursor:
                lock_account_controls(cursor)
                cursor.execute(
                    "SELECT 1 FROM clipper.clip "
                    "WHERE account_id = %s AND local_date = %s "
                    "AND slot_key NOT LIKE 'instagram-%%' "
                    "AND slot_key NOT LIKE 'youtube-%%' "
                    "AND slot_key NOT LIKE 'platform-adhoc-%%' LIMIT 1",
                    (account, day),
                )
                if cursor.fetchone() is not None:
                    raise RuntimeError(
                        f"A non-platform run already exists for {account} on {day}; reconcile it before planning."
                    )
                cursor.execute(
                    "INSERT INTO clipper.platform_daily_plans "
                    "(account_id, platform, local_date, timezone_name, plan) "
                    "VALUES (%s, %s, %s, %s, %s) ON CONFLICT DO NOTHING",
                    (account, platform, day, plan["timezone"], Json(plan)),
                )
                inserted = cursor.rowcount == 1
                cursor.execute(
                    "SELECT plan FROM clipper.platform_daily_plans "
                    "WHERE account_id = %s AND platform = %s AND local_date = %s FOR UPDATE",
                    (account, platform, day),
                )
                row = cursor.fetchone()
                if row is None or not isinstance(row[0], dict):
                    raise RuntimeError("The platform plan could not be persisted.")
                persisted = row[0]
                if not inserted:
                    if (persisted.get("account_id") != account or persisted.get("platform") != platform
                            or persisted.get("day") != day.isoformat() or not isinstance(persisted.get("slots"), list)):
                        raise RuntimeError("The existing platform plan has an invalid identity or shape.")
                    return persisted
                if persisted != plan:
                    raise RuntimeError("The saved platform plan does not match the inserted plan.")
                for slot in slots:
                    cursor.execute(
                        "INSERT INTO clipper.clip "
                        "(run_id, account_id, local_date, slot_key, slot_at, kind, stage, "
                        "platform, creator_id, creator_name) "
                        "VALUES (%s, %s, %s, %s, %s, %s, 'pending', %s, %s, %s) "
                        "ON CONFLICT (run_id) WHERE stage <> 'rejected' DO NOTHING",
                        (
                            slot["run_id"], account, day, slot["slot_key"],
                            datetime.fromisoformat(slot["slot_at"]), slot["kind"],
                            slot["platform"], slot["creator_id"], slot["creator_name"],
                        ),
                    )
                    if cursor.rowcount == 0:
                        cursor.execute(
                            "SELECT account_id, local_date, slot_key, slot_at, kind, platform, "
                            "creator_id, creator_name FROM clipper.clip "
                            "WHERE run_id = %s AND stage <> 'rejected'",
                            (slot["run_id"],),
                        )
                        existing = cursor.fetchone()
                        expected = (
                            account, day, slot["slot_key"], datetime.fromisoformat(slot["slot_at"]),
                            slot["kind"], slot["platform"], slot["creator_id"], slot["creator_name"],
                        )
                        if existing != expected:
                            raise RuntimeError(f"Existing run {slot['run_id']} conflicts with the platform plan.")
                return persisted
    finally:
        connection.close()
