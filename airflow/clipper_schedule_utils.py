from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path
import sys

REPO_ROOT = Path(__file__).resolve().parents[1]
for app in ("clipper-common", "clipper-scheduler"):
    sys.path.insert(0, str(REPO_ROOT / app / "src"))

from clipper_state import ACCOUNT_ID_PATTERN, active_accounts
from clipscheduler.config import AppConfig
from clipscheduler.runner import ClipSchedulerRunner, MIN_GAP_FLOOR_SECONDS
from common.runtime import load_runtime


def selected_accounts(selector: str, *, allow_empty: bool = False) -> list[str]:
    if selector != "all" and not ACCOUNT_ID_PATTERN.fullmatch(selector):
        raise ValueError("Invalid account identifier.")
    accounts = active_accounts()
    if selector != "all":
        accounts = [account for account in accounts if account == selector]
    if not accounts and not (allow_empty and selector == "all"):
        raise ValueError(f"No enabled account matches {selector!r}.")
    return accounts


def new_slots(
    runner: ClipSchedulerRunner, now: datetime, count: int, occupied: list[datetime]
) -> list[datetime]:
    gap = max(MIN_GAP_FLOOR_SECONDS, runner.config.min_gap_minutes * 60)
    earliest = now + timedelta(minutes=2)
    if earliest.date() != now.date():
        raise RuntimeError("Not enough time remains today to regenerate safely.")
    for _ in range(500):
        slots = runner._generate_daily_slots(earliest, exact_count=count)
        if len(slots) != count:
            break
        if all(abs((slot - other).total_seconds()) >= gap for slot in slots for other in occupied):
            return slots
    raise RuntimeError(f"Cannot safely fit {count} remaining slots in the posting window.")


def account_configs(accounts: list[str]) -> dict[str, AppConfig]:
    return {account: AppConfig.from_runtime(load_runtime(account)) for account in accounts}
