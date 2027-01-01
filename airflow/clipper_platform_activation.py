from __future__ import annotations

from datetime import datetime, timezone
import json
import sys
from zoneinfo import ZoneInfo

from clipper_schedule_utils import selected_accounts
from clipper_state import connect_state_db, lock_account_controls


def schedule_cutover(selector: str, now: datetime, *, allow_uncertain: bool = False) -> list[dict]:
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("Current time must be timezone aware.")
    if not isinstance(allow_uncertain, bool):
        raise ValueError("allow_uncertain must be a boolean.")
    accounts = selected_accounts(selector)
    connection = connect_state_db()
    try:
        with connection:
            with connection.cursor() as cursor:
                lock_account_controls(cursor)
                result = []
                for account in accounts:
                    cursor.execute(
                        "SELECT status FROM clipper.account WHERE account_id=%s FOR UPDATE",
                        (account,),
                    )
                    existing = cursor.fetchone()
                    if existing is None:
                        raise RuntimeError(f"Account {account} is not registered.")
                    start = now.astimezone(ZoneInfo("America/New_York")).date()
                    cursor.execute(
                        "SELECT run_id FROM clipper.clip "
                        "WHERE account_id=%s AND stage='publish_uncertain' LIMIT 1",
                        (account,),
                    )
                    uncertain = cursor.fetchone()
                    if uncertain and not allow_uncertain:
                        raise RuntimeError(
                            f"Account {account} has an unresolved publish outcome ({uncertain[0]}); "
                            "reconcile it before cutover."
                        )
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
