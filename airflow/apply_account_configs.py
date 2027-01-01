#!/var/lib/airflow/venv/bin/python
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import subprocess
import sys
from typing import Any

module_dir = str(Path(__file__).resolve().parent)
if module_dir not in sys.path:
    sys.path.insert(0, module_dir)

from clipper_state import (
    ACCOUNT_ID_PATTERN,
    ACCOUNT_SELECT,
    overlay_asset_path,
    validate_account_config,
)
from clipper_pipeline_setup import OVERLAY_UPLOAD_DIR, install_overlay_upload

REPO_ROOT = Path("/home/ubuntu/Clipper")
DASHBOARD_ASSET_ROOT = Path("/var/lib/clipper-dashboard/assets")
STATE_DB = "clipper_state"
PSQL = "/usr/bin/psql"
RUNUSER = "/usr/sbin/runuser"
SYSTEMD_RUN = "/usr/bin/systemd-run"
SUDOERS_USER = "airflow"


def _psql_as_airflow(query: str) -> str:
    result = subprocess.run(
        [
            RUNUSER,
            "-u",
            SUDOERS_USER,
            "--",
            PSQL,
            "-X",
            "-A",
            "-t",
            "-v",
            "ON_ERROR_STOP=1",
            "-d",
            STATE_DB,
            "-c",
            query,
        ],
        check=True,
        capture_output=True,
        text=True,
        timeout=30,
    )
    return result.stdout.strip()


def _set_status(account_id: str, status: str) -> None:
    safe_id = account_id if ACCOUNT_ID_PATTERN.fullmatch(account_id) else ""
    if not safe_id or status not in {"deploying", "active", "failed"}:
        raise ValueError("Invalid registry status update.")
    expected = "'pending', 'deploying'" if status == "deploying" else "'deploying'"
    result = _psql_as_airflow(
        f"UPDATE clipper.account SET status = '{status}' "
        f"WHERE account_id = '{safe_id}' AND status IN ({expected})"
    )
    if result != "UPDATE 1":
        raise RuntimeError("Account registry status was not updated exactly once.")


def _get_pending_configs(account_id: str | None = None) -> list[dict[str, Any]]:
    account_filter = ""
    if account_id is not None:
        if not ACCOUNT_ID_PATTERN.fullmatch(account_id):
            raise ValueError("Invalid account identifier.")
        account_filter = f" AND a.account_id = '{account_id}'"
    result = _psql_as_airflow(
        "SELECT COALESCE(json_agg(row_to_json(c)), '[]'::json)::text "
        f"FROM ({ACCOUNT_SELECT} WHERE a.status IN ('pending', 'deploying'){account_filter} "
        "ORDER BY a.create_datetime_utc, a.account_id) c"
    )
    configs = json.loads(result or "[]")
    for config in configs:
        config.pop("status")
    return configs


def _verify_assets(config: dict[str, Any]) -> None:
    dashboard_assets = DASHBOARD_ASSET_ROOT.resolve()
    for creator in config["creators"]:
        raw = creator["kick_branding_path"]
        if raw:
            path = Path(raw)
            if path.is_absolute():
                allowed = dashboard_assets in path.resolve().parents
            else:
                path = overlay_asset_path(REPO_ROOT, path)
                allowed = REPO_ROOT.resolve() in path.parents
            if not allowed or not path.is_file():
                raise RuntimeError(
                    f"Creator overlay is missing or outside an allowed asset directory: {creator['creator_id']}."
                )
        for key in ("instagram_caption_file", "instagram_cover_image"):
            raw = creator[key]
            if raw:
                path = Path(raw)
                if path.is_absolute():
                    allowed = dashboard_assets in path.resolve().parents
                else:
                    path = (REPO_ROOT / path).resolve()
                    allowed = REPO_ROOT.resolve() in path.parents
                if not allowed or not path.is_file():
                    raise RuntimeError(
                        f"Configured flow asset is missing or outside the dashboard asset store: "
                        f"{creator['creator_id']}.{key}."
                    )


def _preflight_account(account_id: str) -> None:
    subprocess.run(
        [
            SYSTEMD_RUN,
            "--quiet",
            "--wait",
            "--collect",
            f"--unit=clipper-account-preflight-{account_id}",
            "--property=User=ubuntu",
            "--property=Group=ubuntu",
            "--property=RuntimeMaxSec=300",
            "/home/ubuntu/venv/bin/python",
            str(REPO_ROOT / "airflow" / "clipper_preflight.py"),
            account_id,
        ],
        check=True,
        timeout=300,
        stdout=subprocess.DEVNULL,
    )


def _apply_one(item: dict[str, Any], overlay_upload_id: str | None = None) -> None:
    account_id = item["account_id"]
    if not ACCOUNT_ID_PATTERN.fullmatch(account_id):
        raise RuntimeError("The account registry contains an invalid account identifier.")
    _set_status(account_id, "deploying")
    try:
        config = validate_account_config(item)
        if overlay_upload_id is not None:
            install_overlay_upload(config, overlay_upload_id, OVERLAY_UPLOAD_DIR, REPO_ROOT)
        config = validate_account_config(item, repo_root=REPO_ROOT, require_assets=True)
        _verify_assets(config)
        _preflight_account(account_id)
        _set_status(account_id, "active")
        print(f"Provisioned account {account_id}.")
    except Exception:
        _set_status(account_id, "failed")
        raise


def main() -> int:
    if os.geteuid() != 0:
        raise SystemExit("This command must be run as root.")
    if len(sys.argv) > 3:
        raise SystemExit("Usage: apply_account_configs.py [account-id [overlay-upload-id]]")
    account_id = sys.argv[1] if len(sys.argv) >= 2 else None
    overlay_upload_id = sys.argv[2] if len(sys.argv) == 3 else None
    if account_id is not None and not ACCOUNT_ID_PATTERN.fullmatch(account_id):
        raise SystemExit("Invalid account identifier.")
    if overlay_upload_id is not None and (
        account_id is None or not re.fullmatch(r"[0-9a-f]{32}", overlay_upload_id)
    ):
        raise SystemExit("Invalid overlay upload identifier.")
    pending = _get_pending_configs(account_id)
    if not pending:
        print("No account configurations are pending.")
    for item in pending:
        _apply_one(item, overlay_upload_id)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
