from __future__ import annotations

import argparse
import getpass
import re
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "clipper-common" / "src"))

from clipper_state import (
    ACCOUNT_ID_PATTERN,
    _platform_worker_units_inactive,
    account_is_paused,
    connect_state_db,
    is_platform_run,
    lock_account_controls,
)


def _text(value: str, name: str, maximum: int) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > maximum or any(
        ord(char) < 32 or ord(char) == 127 for char in value
    ):
        raise ValueError(f"{name} must be a nonempty single-line value of at most {maximum} characters.")
    return value.strip()


def reconcile_publish(
    account_id: str,
    run_id: str,
    clip_id: str,
    outcome: str,
    evidence: str,
    operator_name: str,
    *,
    worker_stopped: bool,
) -> None:
    if not isinstance(account_id, str) or not ACCOUNT_ID_PATTERN.fullmatch(account_id):
        raise ValueError("Invalid account identifier.")
    if not isinstance(run_id, str) or not re.fullmatch(r"[a-z0-9_-]{1,250}", run_id):
        raise ValueError("Invalid run identifier.")
    if not isinstance(clip_id, str) or clip_id != clip_id.strip():
        raise ValueError("Clip ID must not have leading or trailing whitespace.")
    clip_id = _text(clip_id, "Clip ID", 500)
    evidence = _text(evidence, "Evidence", 2000)
    operator_name = _text(operator_name, "Operator", 200)
    if outcome not in {"published", "not_published"}:
        raise ValueError("Outcome must be published or not_published.")
    if worker_stopped is not True:
        raise ValueError("The operator must verify that the publish worker has stopped.")

    connection = connect_state_db()
    try:
        with connection:
            with connection.cursor() as cursor:
                lock_account_controls(cursor)
                if not account_is_paused(cursor, account_id):
                    raise RuntimeError("Pause the account before reconciling a publish.")
                cursor.execute(
                    "SELECT account_id, kind, status, slot_key FROM clipper.clip_runs "
                    "WHERE run_id = %s FOR UPDATE",
                    (run_id,),
                )
                run = cursor.fetchone()
                if (run is None or run[0] != account_id or run[1] not in {"clip", "youtube_replay"}
                        or run[2] != "publish_uncertain"):
                    raise RuntimeError("The account must own an uncertain run.")
                if is_platform_run(run[3]) and not _platform_worker_units_inactive(account_id, run_id):
                    raise RuntimeError("The pipeline worker is still active; no changes were made.")
                cursor.execute(
                    "SELECT run_id FROM clipper.clip_runs WHERE account_id = %s "
                    "AND status IN ('queued', 'running', 'publishing') LIMIT 1",
                    (account_id,),
                )
                if cursor.fetchone() is not None:
                    raise RuntimeError("The account still has active work; no changes were made.")
                cursor.execute(
                    "SELECT account_id, clip_id, confirmed_at FROM clipper.publish_intents "
                    "WHERE run_id = %s FOR UPDATE",
                    (run_id,),
                )
                intent = cursor.fetchone()
                if intent is not None and (intent[0] != account_id or intent[1] != clip_id or intent[2] is not None):
                    raise RuntimeError("The supplied clip does not match an unconfirmed publish intent.")
                cursor.execute(
                    "INSERT INTO clipper.publish_reconciliations "
                    "(run_id, account_id, clip_id, outcome, evidence, operator_name) "
                    "VALUES (%s, %s, %s, %s, %s, %s)",
                    (run_id, account_id, clip_id, outcome, evidence, operator_name),
                )
                if outcome == "published":
                    cursor.execute(
                        "INSERT INTO clipper.seen_history (account_id, clip_id) VALUES (%s, %s) "
                        "ON CONFLICT DO NOTHING",
                        (account_id, clip_id),
                    )
                    if intent is not None:
                        cursor.execute(
                            "UPDATE clipper.publish_intents SET confirmed_at = now() WHERE run_id = %s",
                            (run_id,),
                        )
                cursor.execute(
                    "UPDATE clipper.clip_runs SET status = %s, stage = %s, error = %s, updated_at = now() "
                    "WHERE run_id = %s AND status = 'publish_uncertain'",
                    ("success" if outcome == "published" else "failed",
                     "complete" if outcome == "published" else "publisher",
                     "Manually reconciled; see clipper.publish_reconciliations.", run_id),
                )
                if cursor.rowcount != 1:
                    raise RuntimeError("Run changed during reconciliation; no changes were made.")
    finally:
        connection.close()


def main() -> int:
    parser = argparse.ArgumentParser(description="Reconcile an uncertain clip publish after checking the platform.")
    parser.add_argument("--account", required=True)
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--clip-id", required=True)
    parser.add_argument("--outcome", required=True, choices=("published", "not_published"))
    parser.add_argument("--evidence", required=True, help="Non-secret evidence identifying the platform check.")
    parser.add_argument("--operator", default=getpass.getuser())
    parser.add_argument("--verified-worker-stopped", action="store_true")
    args = parser.parse_args()
    reconcile_publish(
        args.account, args.run_id, args.clip_id, args.outcome, args.evidence, args.operator,
        worker_stopped=args.verified_worker_stopped,
    )
    print(f"Reconciled {args.run_id} as {args.outcome}; account remains paused.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
