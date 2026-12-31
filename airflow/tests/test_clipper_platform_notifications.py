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

    def test_platform_report_only_reads_selected_platform(self):
        self.cursor.fetchone.return_value = ("daily_report",)
        self.cursor.fetchall.return_value = [("youtube-000", self.now, "publish_uncertain", "")]
        with patch.object(notifications, "connect_state_db", return_value=self.connection), \
             patch.object(notifications, "send_email_alert", return_value=True) as send:
            self.assertTrue(notifications.send_platform_notification("sample", "youtube", self.now, "daily_report"))
        self.assertIn("publish_uncertain", send.call_args.kwargs["body"])
        self.assertIn("Post 1: 11:00 PM +0000 | Unassigned | publish_uncertain", send.call_args.kwargs["body"])
        self.assertEqual("youtube", send.call_args.kwargs["platform"])
        self.assertEqual("youtube-%", self.cursor.execute.call_args.args[1][2])

    def test_failed_email_rolls_back_notification_record(self):
        self.cursor.fetchone.return_value = ("schedule",)
        self.cursor.fetchall.return_value = []
        with patch.object(notifications, "connect_state_db", return_value=self.connection), \
             patch.object(notifications, "send_email_alert", return_value=False):
            with self.assertRaisesRegex(RuntimeError, "Could not send"):
                notifications.send_platform_notification("sample", "instagram", self.now, "schedule")
        self.assertIs(self.connection.__exit__.call_args.args[0], RuntimeError)

    def test_daily_platform_email_is_not_sent(self):
        with patch.object(notifications, "send_platform_notification") as send:
            notifications.notify_platform_events("sample", "youtube", self.now, "22:00")
        send.assert_called_once_with("sample", "youtube", self.now, "schedule")


if __name__ == "__main__":
    unittest.main()
