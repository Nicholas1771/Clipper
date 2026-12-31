from __future__ import annotations

from datetime import date, datetime, timezone
from pathlib import Path
import sys
import unittest
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parents[2]
for path in (ROOT / "airflow", ROOT / "clipper-common" / "src", ROOT / "clipper-scheduler" / "src"):
    sys.path.insert(0, str(path))

import clipper_platform_activation as activation


class PlatformActivationTests(unittest.TestCase):
    def test_existing_activation_is_returned_unchanged_on_retry(self) -> None:
        connection = MagicMock()
        cursor = connection.cursor.return_value.__enter__.return_value
        cursor.fetchone.side_effect = [(date(2026, 12, 29),), None]
        now = datetime(2026, 12, 28, 12, tzinfo=timezone.utc)

        with patch.object(activation, "selected_accounts", return_value=["sample"]), \
             patch.object(activation, "account_configs",
                          return_value={"sample": MagicMock(timezone_name="UTC")}), \
             patch.object(activation, "connect_state_db", return_value=connection):
            result = activation.schedule_cutover("sample", now)

        self.assertEqual(
            [{
                "account_id": "sample",
                "start_date": "2026-12-29",
                "unresolved_publish_outcomes": False,
            }],
            result,
        )
        self.assertFalse(any(
            call.args[0].startswith("UPDATE clipper.account")
            for call in cursor.execute.call_args_list
        ))
        self.assertEqual(2, cursor.fetchone.call_count)


if __name__ == "__main__":
    unittest.main()
