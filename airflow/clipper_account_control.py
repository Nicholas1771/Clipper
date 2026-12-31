from __future__ import annotations

import json
import sys

from clipper_schedule_utils import selected_accounts
from clipper_state import set_accounts_paused


def control_accounts(selector: str, action: str) -> dict:
    if action not in {"start", "stop", "restart"}:
        raise ValueError("Action must be start, stop, or restart.")
    accounts = selected_accounts(selector)
    events = []
    if action in {"stop", "restart"}:
        stopped = set_accounts_paused(accounts, True, require_unpaused=action == "restart")
        events.extend({"account_id": account, "event": "stopped"} for account in stopped)
    if action in {"start", "restart"}:
        started = set_accounts_paused(accounts, False)
        events.extend({"account_id": account, "event": "started"} for account in started)
    return {"action": action, "accounts": accounts, "events": events}


def main() -> int:
    if len(sys.argv) != 3:
        raise SystemExit("Usage: clipper_account_control.py <account-id|all> <start|stop|restart>")
    print(json.dumps(control_accounts(sys.argv[1], sys.argv[2])))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
