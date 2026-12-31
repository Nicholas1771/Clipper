from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import sys
from zoneinfo import ZoneInfo

from clipper_schedule_utils import account_configs, selected_accounts
from clipper_state import connect_state_db, lock_account_controls


def schedule_cutover(selector: str, now: datetime, *, allow_uncertain: bool = False) -> list[dict]:
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("Current time must be timezone aware.")
    if not isinstance(allow_uncertain, bool):
        raise ValueError("allow_uncertain must be a boolean.")
    accounts = selected_accounts(selector)
    dates = {
        account: now.astimezone(ZoneInfo(config.timezone_name)).date() + timedelta(days=1)
        for account, config in account_configs(accounts).items()
    }

    connection = connect_state_db()
    try:
        with connection:
            with connection.cursor() as cursor:
                lock_account_controls(cursor)
                result = []
                for account in accounts:
                    cursor.execute(
                        "SELECT platform_start_date FROM clipper.account WHERE account_id=%s FOR UPDATE",
                        (account,),
                    )
                    existing_activation = cursor.fetchone()
                    if existing_activation is None:
                        raise RuntimeError(f"Account {account} is not registered.")
                    if existing_activation[0] is not None:
                        cursor.execute(
                            "SELECT run_id FROM clipper.clip_runs "
                            "WHERE account_id=%s AND status='publish_uncertain' LIMIT 1",
                            (account,),
                        )
                        result.append({
                            "account_id": account,
                            "start_date": existing_activation[0].isoformat(),
                            "unresolved_publish_outcomes": cursor.fetchone() is not None,
                        })
                        continue

                    start = dates[account]
                    cursor.execute(
                        "SELECT run_id FROM clipper.clip_runs "
                        "WHERE account_id=%s AND status='publish_uncertain' LIMIT 1",
                        (account,),
                    )
                    uncertain = cursor.fetchone()
                    if uncertain and not allow_uncertain:
                        raise RuntimeError(
                            f"Account {account} has an unresolved publish outcome ({uncertain[0]}); "
                            "reconcile it before cutover."
                        )
                    cursor.execute(
                        "SELECT 1 FROM clipper.clip_runs WHERE account_id=%s AND local_date >= %s "
                        "AND slot_key NOT LIKE 'instagram-%%' AND slot_key NOT LIKE 'youtube-%%' "
                        "AND slot_key NOT LIKE 'platform-adhoc-%%' LIMIT 1",
                        (account, start),
                    )
                    if cursor.fetchone() is not None:
                        raise RuntimeError(f"A non-platform run already exists on or after activation for {account}.")
                    cursor.execute(
                        "UPDATE clipper.account SET platform_start_date=%s "
                        "WHERE account_id=%s AND platform_start_date IS NULL",
                        (start, account),
                    )
                    cursor.execute(
                        "SELECT platform_start_date FROM clipper.account WHERE account_id=%s",
                        (account,),
                    )
                    row = cursor.fetchone()
                    if row is None or row[0] != start:
                        raise RuntimeError(f"A different cutover is already configured for {account}.")
                    result.append({
                        "account_id": account, "start_date": start.isoformat(),
                        "unresolved_publish_outcomes": bool(uncertain),
                    })
                return result
    finally:
        connection.close()


def main() -> int:
    if len(sys.argv) not in {2, 3} or (len(sys.argv) == 3 and sys.argv[2] != "--allow-uncertain"):
        raise SystemExit("Usage: clipper_platform_activation.py <account-id|all> [--allow-uncertain]")
    print(json.dumps(schedule_cutover(
        sys.argv[1], datetime.now(timezone.utc), allow_uncertain=len(sys.argv) == 3,
    )))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
