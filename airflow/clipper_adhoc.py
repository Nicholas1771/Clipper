from __future__ import annotations

from datetime import datetime
from pathlib import Path
import sys
from zoneinfo import ZoneInfo

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "clipper-common" / "src"))

from clipper_state import (
    PROVISIONED_STATUSES, create_ad_hoc_clip_run, effective_creators, get_account, validate_account_config,
)


def create_run(account_id: str, creator_id: str, requested_platform: str) -> str:
    if not account_id or not creator_id:
        raise ValueError("An account ID and creator ID are required.")
    registered = get_account(account_id)
    if registered is None:
        raise ValueError(f"Unknown account: {account_id}")
    account = validate_account_config(registered["config"])
    if account["account_id"] != account_id:
        raise RuntimeError(f"Account registry ID does not match configuration for {account_id}.")
    if registered["status"] not in PROVISIONED_STATUSES:
        raise ValueError(f"Account {account_id} is not active.")

    creator = next((item for item in effective_creators(account) if item["id"] == creator_id), None)
    if creator is None:
        raise ValueError(f"Creator {creator_id} is not configured for account {account_id}.")

    platform = requested_platform.strip().lower()
    if platform not in {"instagram", "youtube"}:
        raise ValueError("Choose exactly one platform: instagram or youtube.")
    platforms = [platform]
    available = set()
    if account["instagram_account_name"]:
        available.add("instagram")
    if creator["youtube_posts_per_day"] > 0:
        available.add("youtube")
    unavailable = set(platforms) - available
    if unavailable:
        raise ValueError(
            f"Selected platform(s) are not configured for this account and creator: "
            f"{', '.join(sorted(unavailable))}."
        )

    timezone_name = account["timezone"]
    local_now = datetime.now(ZoneInfo(timezone_name))
    return create_ad_hoc_clip_run(
        account_id=account_id,
        local_date=local_now.date(),
        slot_at=local_now,
        creator_id=creator["id"],
        creator_name=creator["settings"]["STREAMER_NAME"],
        platforms=platforms,
    )


def main() -> int:
    if len(sys.argv) != 4:
        raise SystemExit("Usage: clipper_adhoc.py <account-id> <creator-id> <platform>")
    print(create_run(sys.argv[1], sys.argv[2], sys.argv[3]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
