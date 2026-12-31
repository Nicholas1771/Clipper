from __future__ import annotations

from datetime import date, datetime, timezone
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import sys
import threading
import unittest
from unittest.mock import MagicMock, patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
try:
    from clipdashboard import data, server
    from clipdashboard.redact import HIDDEN, redact
except ImportError:
    data = None


@unittest.skipIf(data is None, "psycopg2 is not installed")
class DashboardTests(unittest.TestCase):
    def test_secrets_are_removed_but_usage_counts_are_kept(self):
        secret = "EAAB" + "x1" * 20
        value = redact({
            "access_token": "abc", "client_secret": "def", "promptTokenCount": 12,
            "error": f"GET https://graph.facebook.com/v1?access_token={secret} failed for me@example.com",
            "nested": [{"note": f"Bearer {secret}"}],
        })
        self.assertEqual((HIDDEN, HIDDEN, 12), (value["access_token"], value["client_secret"], value["promptTokenCount"]))
        self.assertNotIn(secret, json.dumps(value))
        self.assertNotIn("me@example.com", value["error"])

    def test_periods_start_on_monday_and_new_york_midnight(self):
        starts = data.period_starts(datetime(2026, 12, 31, 3, 0, tzinfo=timezone.utc))
        self.assertEqual(
            (date(2026, 12, 30), date(2026, 12, 28), date(2026, 12, 1), date(2026, 1, 1)),
            tuple(starts[name] for name in data.PERIODS),
        )
        self.assertEqual(3, data.hosting_days(date(2026, 12, 30), date(2026, 12, 28), date(2026, 10, 10)))
        self.assertEqual(2, data.hosting_days(date(2026, 12, 30), date(2026, 1, 1), date(2026, 12, 29)))

    def test_youtube_runs_and_replay_history_are_not_double_counted(self):
        runs = [{"account_id": "a", "local_date": date(2026, 12, 30), "slot_at": "today", "status": "success", "error": None}]
        history = [
            {"account_id": "a", "date": "2026-12-30", "status": "published", "scheduled_for": None,
             "run_dir": "Archive/r1", "url": "https://youtube.com/shorts/x", "error": None},
            {"account_id": "a", "date": "2026-12-20", "status": "published", "scheduled_for": "2026-12-20T10:00:00-05:00",
             "run_dir": "Archive/r0", "url": None, "error": None},
        ]
        result = data.merge_youtube(runs, history, {("a", "r1"): "One"}, {"a": "Only"})
        self.assertEqual(
            [("published", "One", "https://youtube.com/shorts/x"), ("published", "Only", "")],
            [(row["status"], row["creator"], row["detail"]) for row in result],
        )

    def test_table_view_rejects_unlisted_tables_and_columns(self):
        cursor = MagicMock()
        with patch.object(data, "readable_tables", return_value=["clip_runs"]):
            with self.assertRaises(LookupError):
                data.table(cursor, "credential_state", "", "", 0, "")
            with patch.object(data, "rows", return_value=[{"name": "run_id"}]), self.assertRaises(LookupError):
                data.table(cursor, "clip_runs", "run_id; DROP TABLE x", "asc", 0, "")
        cursor.execute.assert_not_called()

    def test_server_is_read_only_and_redacts_responses(self):
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)
        base = f"http://127.0.0.1:{httpd.server_port}"
        server._cache.clear()

        with patch.object(server, "connect"), \
             patch.object(data, "clips", return_value=[{"refresh_token": "secret-value"}]):
            with urlopen(base + "/api/clips") as response:
                self.assertEqual([{"refresh_token": HIDDEN}], json.load(response))
                self.assertIn("default-src 'self'", response.headers["Content-Security-Policy"])
        for request, status in (
            (Request(base + "/api/clips", method="POST", data=b"{}"), 501),
            (Request(base + "/api/unknown"), 404),
            (Request(base + "/../data.py"), 404),
        ):
            with self.subTest(url=request.full_url), self.assertRaises(HTTPError) as error:
                urlopen(request)
            self.assertEqual(status, error.exception.code)


if __name__ == "__main__":
    unittest.main()
