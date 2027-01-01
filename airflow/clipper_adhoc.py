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


def create_run(
    account_id: str, creator_id: str, requested_platform: str, flow_name: str = "",
) -> str:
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

    matches = [item for item in effective_creators(account) if item["id"] == creator_id]
    if flow_name:
        matches = [item for item in matches if item["flow_name"] == flow_name]
    if len(matches) != 1:
        if len(matches) > 1:
            raise ValueError(
                f"Creator {creator_id} has multiple flows; provide one of: "
                + ", ".join(sorted(item["flow_name"] for item in matches)),
            )
        raise ValueError(f"Creator {creator_id} is not configured for account {account_id}.")
    creator = matches[0]

    platform = requested_platform.strip().lower()
    if platform not in {"instagram", "youtube"}:
        raise ValueError("Choose exactly one platform: instagram or youtube.")
    available = set()
    if creator["instagram_posts_per_day"] > 0:
        available.add("instagram")
    if creator["youtube_posts_per_day"] > 0:
        available.add("youtube")
    if platform not in available:
        raise ValueError(f"Selected platform is not configured for this account and creator: {platform}.")

    timezone_name = account["timezone"]
    local_now = datetime.now(ZoneInfo(timezone_name))
    return create_ad_hoc_clip_run(
        account_id=account_id,
        local_date=local_now.date(),
        slot_at=local_now,
        creator_id=creator["id"],
        creator_name=creator["settings"]["STREAMER_NAME"],
        flow_name=creator["flow_name"],
        platform=platform,
    )


def main() -> int:
    if len(sys.argv) not in {4, 5}:
        raise SystemExit("Usage: clipper_adhoc.py <account-id> <creator-id> <platform> [flow-name]")
    print(create_run(sys.argv[1], sys.argv[2], sys.argv[3], sys.argv[4] if len(sys.argv) == 5 else ""))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
