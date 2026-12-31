from datetime import datetime, timezone
import unittest
from unittest.mock import MagicMock, patch

from common import reporting_store as store


class ReportingStoreTests(unittest.TestCase):
    def setUp(self):
        self.connection = MagicMock()
        self.cursor = self.connection.cursor.return_value.__enter__.return_value
        connect = patch("psycopg2.connect", return_value=self.connection)
        self.connect = connect.start()
        self.addCleanup(connect.stop)
        self.now = datetime(2026, 12, 29, tzinfo=timezone.utc)

    def test_usage_is_account_scoped_and_preserves_unknown_values(self):
        self.cursor.fetchall.side_effect = [
            [{"account_id": "first", "results": None}],
            [{"account_id": "first", "cost_usd": None}],
        ]
        search, gemini = store.usage_between("first", self.now, self.now)
        self.assertIsNone(search[0]["results"])
        self.assertIsNone(gemini[0]["cost_usd"])
        for call in self.cursor.execute.call_args_list:
            self.assertIn("account_id = %s", call.args[0])
            self.assertEqual("first", call.args[1][0])
        self.connection.close.assert_called_once()

    def test_invalid_account_and_naive_time_fail(self):
        with self.assertRaises(ValueError):
            store.record_search("../other", "run", self.now, 1, "4.26", "")
        with self.assertRaisesRegex(ValueError, "timezone"):
            store.usage_between("first", datetime(2026, 1, 1), self.now)
        self.connect.assert_not_called()

    def test_default_database_role_is_the_current_os_user(self):
        with patch.dict("os.environ", {}, clear=True):
            store.record_search("first", "run", self.now, None, "4.26", "")
        self.assertNotIn("user", self.connect.call_args.kwargs)
        self.assertEqual("clipper_state", self.connect.call_args.kwargs["dbname"])

    def test_pending_gemini_requires_aware_time_and_normalizes_to_utc(self):
        attempt = {
            "id": "id", "run_id": "run", "occurred_at": "2026-01-01T10:00:00-05:00",
            "stage": "ai", "requested_model": "model", "actual_model": "model",
            "unknown_reason": "unknown", "pricing_date": "date", "finish_reason": "",
            "fx_rate": "1", "fx_date": "date", "creator": "",
        }
        store.record_gemini_pending("first", attempt)
        self.assertEqual("2026-01-01T15:00:00+00:00", self.cursor.execute.call_args.args[1][3])
        attempt["occurred_at"] = "2026-01-01T10:00:00"
        with self.assertRaisesRegex(ValueError, "timezone"):
            store.record_gemini_pending("first", attempt)

    def test_post_updates_preserve_terminal_outcomes_and_creator(self):
        store.record_post("first", self.now.isoformat(), ["instagram", "youtube"], "abandoned")
        self.assertEqual(2, self.cursor.execute.call_count)
        for call in self.cursor.execute.call_args_list:
            self.assertIn("current_post.status NOT IN ('published', 'failed', 'skipped')", call.args[0])
            self.assertIn("ELSE current_post.creator", call.args[0])
            self.assertEqual("first", call.args[1][0])

    def test_gemini_update_requires_matching_account_and_attempt(self):
        self.cursor.rowcount = 0
        with self.assertRaisesRegex(RuntimeError, "not found"):
            store.finish_gemini("first", "attempt", "model", None, None, "unknown", "")
        self.assertEqual(("first", "attempt"), self.cursor.execute.call_args.args[1][-2:])
        self.connection.__exit__.assert_called_once()
        self.connection.close.assert_called_once()

    def test_tracking_returns_original_start(self):
        self.cursor.fetchone.return_value = ("2026-01-01T00:00:00+00:00",)
        self.assertEqual(datetime(2026, 1, 1, tzinfo=timezone.utc), store.initialize_tracking(self.now))
        self.assertTrue(all("INSERT INTO" not in call.args[0] for call in self.cursor.execute.call_args_list))
        self.cursor.fetchone.return_value = None
        with self.assertRaisesRegex(RuntimeError, "migration"):
            store.initialize_tracking(self.now)


if __name__ == "__main__":
    unittest.main()
