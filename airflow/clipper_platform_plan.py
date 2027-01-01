from __future__ import annotations

from dataclasses import replace
from datetime import date, datetime
import random
from typing import Any
from zoneinfo import ZoneInfo

from clipscheduler.config import AppConfig
from clipscheduler.runner import ClipSchedulerRunner
from clipper_state import ACCOUNT_ID_PATTERN, connect_state_db, lock_account_controls


def _plan_column(platform: str) -> str:
    if platform not in {"instagram", "youtube"}:
        raise ValueError("Invalid platform.")
    return f"{platform}_plan"


def load_platform_plan(cursor: Any, account: str, platform: str, day: date) -> dict[str, Any] | None:
    column = _plan_column(platform)
    cursor.execute(
        f"SELECT flow_name, creator_id, {column} FROM clipper.account_creator_flow "
        "WHERE account_id = %s ORDER BY flow_name",
        (account,),
    )
    rows = cursor.fetchall()
    matching = []
    for flow_name, creator_id, value in rows:
        if not isinstance(value, dict):
            continue
        if value.get("account_id") != account or value.get("platform") != platform:
            continue
        if value.get("day") != day.isoformat() or not isinstance(value.get("slots"), list):
            continue
        if any(
            not isinstance(slot, dict)
            or slot.get("creator_id") != creator_id
            or slot.get("flow_name") != flow_name
            for slot in value["slots"]
        ):
            raise RuntimeError(f"Stored {platform} plan for {account}/{flow_name} is invalid.")
        matching.append(value)
    if not matching:
        return None
    timezones = {item.get("timezone") for item in matching}
    if len(timezones) != 1:
        raise RuntimeError(f"Stored {platform} plans for {account} have different timezones.")
    slots = [slot for item in matching for slot in item["slots"]]
    slots.sort(key=lambda slot: str(slot["slot_key"]))
    return {
        "account_id": account,
        "platform": platform,
        "day": day.isoformat(),
        "timezone": next(iter(timezones)),
        "slots": slots,
    }


def write_platform_plan(cursor: Any, plan: dict[str, Any]) -> None:
    account = plan["account_id"]
    platform = plan["platform"]
    column = _plan_column(platform)
    from psycopg2.extras import Json

    cursor.execute(
        "SELECT flow_name, creator_id FROM clipper.account_creator_flow "
        "WHERE account_id = %s ORDER BY flow_name",
        (account,),
    )
    flows = cursor.fetchall()
    if not flows:
        raise RuntimeError(f"Account {account} has no creator flows.")
    flow_set = {row[0] for row in flows}
    slots_by_flow = {flow: [] for flow in flow_set}
    for slot in plan["slots"]:
        flow = slot["flow_name"]
        if flow not in flow_set:
            raise RuntimeError(f"Plan slot {slot['slot_key']} has no flow named {flow}.")
        slots_by_flow[flow].append(slot)
    for flow, creator in flows:
        flow_plan = {
            "account_id": account,
            "platform": platform,
            "day": plan["day"],
            "timezone": plan["timezone"],
            "flow_name": flow,
            "slots": slots_by_flow[flow],
        }
        cursor.execute(
            f"UPDATE clipper.account_creator_flow SET {column} = %s, updated_at = now() "
            "WHERE account_id = %s AND flow_name = %s",
            (Json(flow_plan), account, flow),
        )
        if cursor.rowcount != 1:
            raise RuntimeError(f"Flow {account}/{creator} changed while saving the plan.")


def _replay_assignments(slots: list[datetime], config: AppConfig, rng: random.Random) -> list[tuple[datetime, str, str]]:
    if not slots:
        return []
    eligible = [
        (creator.name, creator.display_name, creator.youtube_posts_per_day)
        for creator in config.creators if creator.youtube_posts_per_day > 0
    ]
    if not eligible:
        raise RuntimeError("Ranked YouTube plans require a creator with a positive YouTube quota.")
    total = sum(weight for _, _, weight in eligible)
    counts = []
    for creator_id, creator_name, quota in eligible:
        raw = len(slots) * quota / total
        counts.append([creator_id, creator_name, int(raw), raw - int(raw)])
    remaining = len(slots) - sum(item[2] for item in counts)
    order = list(range(len(counts)))
    rng.shuffle(order)
    order.sort(key=lambda index: counts[index][3], reverse=True)
    for index in order[:remaining]:
        counts[index][2] += 1
    assigned = [
        (creator_id, creator_name)
        for creator_id, creator_name, count, _ in counts
        for _ in range(count)
    ]
    rng.shuffle(assigned)
    return [(slot, creator_id, creator_name) for slot, (creator_id, creator_name) in zip(slots, assigned)]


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
    assignments: list[tuple[datetime, str, str, str, bool]] = []
    for creator in config.creators:
        flow_name = creator.flow_name or creator.name
        replay = platform == "youtube" and creator.youtube_source_mode == "instagram_top"
        start_hour = creator.instagram_start_hour if platform == "instagram" else creator.youtube_start_hour
        end_hour = creator.instagram_end_hour if platform == "instagram" else creator.youtube_end_hour
        flow_config = replace(
            config,
            creators=(creator,),
            schedule_start_hour=start_hour,
            schedule_end_hour=end_hour,
            min_gap_minutes=creator.min_gap_minutes,
            instagram_posts_per_day=creator.instagram_posts_per_day if platform == "instagram" else 0,
            youtube_posts_per_day=creator.youtube_posts_per_day if platform == "youtube" else 0,
            youtube_start_hour=creator.youtube_start_hour,
            youtube_end_hour=creator.youtube_end_hour,
            youtube_selection_mode="instagram_top" if replay else "shared",
        )
        if replay:
            slots = ClipSchedulerRunner(flow_config, rng=generator)._generate_youtube_slots(local_now)
            assignments.extend((
                slot, creator.name, creator.display_name, flow_name, True,
            ) for slot in slots)
            continue
        flow_creator = replace(
            creator,
            instagram_posts_per_day=creator.instagram_posts_per_day if platform == "instagram" else 0,
            youtube_posts_per_day=creator.youtube_posts_per_day if platform == "youtube" else 0,
            instagram_min_posts_per_day=creator.instagram_min_posts_per_day if platform == "instagram" else 0,
            youtube_min_posts_per_day=creator.youtube_min_posts_per_day if platform == "youtube" else 0,
        )
        single = replace(flow_config, creators=(flow_creator,))
        plan = ClipSchedulerRunner(single, rng=generator).build_day_plan(local_now)
        assignments.extend(
            (slot, creator.name, creator.display_name, flow_name, False)
            for slot in plan.slots
        )
    assignments.sort(key=lambda item: (item[0], item[1]))

    day = local_now.date()
    slots = []
    for index, (slot, creator_id, creator_name, flow_name, replay) in enumerate(assignments):
        key = f"{platform}-{index:03d}"
        slots.append({
            "run_id": f"{account_id}-{day:%Y%m%d}-{key}",
            "slot_key": key,
            "slot_at": slot.isoformat(),
            "kind": "youtube_replay" if replay else "clip",
            "platform": platform,
            "creator_id": creator_id,
            "creator_name": creator_name,
            "flow_name": flow_name,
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
        if (not isinstance(slot.get("creator_id"), str) or not slot["creator_id"]
                or not isinstance(slot.get("flow_name"), str) or not slot["flow_name"]
                or not isinstance(slot.get("creator_name"), str)):
            raise ValueError("Invalid creator assignment.")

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
                existing = load_platform_plan(cursor, account, platform, day)
                if existing is not None:
                    return existing
                write_platform_plan(cursor, plan)
                for slot in slots:
                    cursor.execute(
                        "INSERT INTO clipper.clip "
                        "(run_id, account_id, local_date, slot_key, slot_at, kind, stage, "
                        "platform, creator_id, creator_name, flow_name) "
                        "VALUES (%s, %s, %s, %s, %s, %s, 'pending', %s, %s, %s, %s) "
                        "ON CONFLICT (run_id) WHERE stage <> 'rejected' DO NOTHING",
                        (
                            slot["run_id"], account, day, slot["slot_key"],
                            datetime.fromisoformat(slot["slot_at"]), slot["kind"],
                            slot["platform"], slot["creator_id"], slot["creator_name"], slot["flow_name"],
                        ),
                    )
                    if cursor.rowcount == 0:
                        cursor.execute(
                            "SELECT account_id, local_date, slot_key, slot_at, kind, platform, "
                            "creator_id, creator_name, flow_name FROM clipper.clip "
                            "WHERE run_id = %s AND stage <> 'rejected'",
                            (slot["run_id"],),
                        )
                        existing = cursor.fetchone()
                        expected = (
                            account, day, slot["slot_key"], datetime.fromisoformat(slot["slot_at"]),
                            slot["kind"], slot["platform"], slot["creator_id"], slot["creator_name"],
                            slot["flow_name"],
                        )
                        if existing != expected:
                            raise RuntimeError(f"Existing run {slot['run_id']} conflicts with the platform plan.")
                return plan
    finally:
        connection.close()
