from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
import sys
import unittest
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "airflow"))
sys.path.insert(0, str(ROOT / "clipper-common" / "src"))
import clipper_platform_notifications as notifications


class PlatformNotificationTests(unittest.TestCase):
    def setUp(self):
        self.connection = MagicMock()
        self.cursor = self.connection.cursor.return_value.__enter__.return_value
        self.now = datetime(2026, 12, 28, 23, tzinfo=timezone.utc)

    def test_schedule_email_only_reads_selected_platform(self):
        self.cursor.fetchall.return_value = [(self.now, "publish_uncertain", "")]
        with patch.object(notifications, "connect_state_db", return_value=self.connection), \
             patch.object(notifications, "send_email_alert", return_value=True) as send:
            notifications.send_schedule_email("sample", "youtube", self.now)
        self.assertIn("Post 1: 11:00 PM +0000 | Unassigned | publish_uncertain", send.call_args.kwargs["body"])
        self.assertEqual("youtube", send.call_args.kwargs["platform"])
        self.assertEqual("youtube-%", self.cursor.execute.call_args.args[1][2])

    def test_failed_email_does_not_stop_scheduling(self):
        self.cursor.fetchall.return_value = []
        with patch.object(notifications, "connect_state_db", return_value=self.connection), \
             patch.object(notifications, "send_email_alert", return_value=False), \
             self.assertLogs(notifications.logger, level="ERROR"):
            notifications.send_schedule_email("sample", "instagram", self.now)


if __name__ == "__main__":
    unittest.main()
