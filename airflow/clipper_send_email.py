"""Send one email for the Airflow services. Settings and credentials come from PostgreSQL."""
from __future__ import annotations

import json
import logging
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "clipper-common" / "src"))

from common.alerts import send_email_alert


def main() -> int:
    logging.basicConfig(level=logging.INFO)
    raw = sys.stdin.read(65537)
    if len(raw) > 65536:
        raise ValueError("Email payload exceeds the size limit.")
    payload = json.loads(raw)
    if not isinstance(payload, dict) or set(payload) != {
        "subject", "body", "include_platform", "include_account",
    }:
        raise ValueError("Invalid email payload.")
    if not all(isinstance(payload[key], str) for key in ("subject", "body")):
        raise ValueError("Email subject and body must be strings.")
    if not all(isinstance(payload[key], bool) for key in ("include_platform", "include_account")):
        raise ValueError("Email formatting options must be booleans.")

    if not send_email_alert(app_name="Airflow", **payload):
        raise RuntimeError("Airflow email notification was not sent.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
