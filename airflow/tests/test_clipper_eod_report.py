from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parents[2]
for path in (ROOT / "airflow", ROOT / "clipper-common" / "src", ROOT / "clipper-scheduler" / "src"):
    sys.path.insert(0, str(path))

import clipper_eod_report as report
from common.alerts import render_alert_html
from common.gemini_usage import GeminiUsage

END = datetime.fromisoformat("2026-12-28T23:00:00-05:00")


def account(queue: str, *creators: str) -> SimpleNamespace:
    return SimpleNamespace(queue_dir=Path(queue), creators=tuple(SimpleNamespace(display_name=n) for n in creators))


class EodReportTests(unittest.TestCase):
    def setUp(self):
        self.build_top_posts = self.start(report, "build_top_posts", return_value=[])
        self.selected = self.start(report, "selected_accounts", return_value=["sample"])
        self.configs = self.start(report, "account_configs", return_value={"sample": account("queue")})
        self.connection = MagicMock()
        self.runs = self.connection.cursor.return_value.__enter__.return_value.fetchall
        self.runs.return_value = []
        self.start(report, "connect_state_db", return_value=self.connection)
        self.usage = self.start(report, "usage_between", return_value=([], GeminiUsage()))

    def start(self, target, name, **kwargs):
        patcher = patch.object(target, name, **kwargs)
        self.addCleanup(patcher.stop)
        return patcher.start()

    def test_reporting_window_respects_dst(self):
        for day, expected_hours in (("2026-03-08T23:00:00-04:00", 23),
                                    ("2026-11-01T23:00:00-05:00", 25)):
            with self.subTest(day=day):
                start, cutoff, end = report.report_window(datetime.fromisoformat(day))
                hours = (end.astimezone(timezone.utc) - start.astimezone(timezone.utc)).total_seconds() / 3600
                self.assertEqual(expected_hours, hours)
                self.assertEqual(23, cutoff.hour)
        with self.assertRaises(ValueError):
            report.report_window(datetime(2026, 1, 1))

    def test_top_posts_are_appended_to_report(self):
        self.build_top_posts.return_value = [
            "", "Top Instagram posts this month (>1,000 views)", "1. Instagram | 1,234 views",
        ]
        body = report.build_report(END)
        self.assertIn("1. Instagram | 1,234 views", body)
        self.assertIn('font-size:17px">Top Instagram posts this month (&gt;1,000 views)</th>', render_alert_html(body))

    def test_view_state_failure_does_not_prevent_report(self):
        self.build_top_posts.side_effect = RuntimeError("invalid view state")
        self.assertIn("View rankings unavailable (RuntimeError)", report.build_report(END))

    def test_report_aggregates_account_creator_platform_and_unknown_costs(self):
        self.configs.return_value = {"sample": account("queue", "Creator A")}
        search = [
            {"creator": "Creator A", "results": 25, "cad_per_1000": "0.210315"},
            {"creator": "Creator A", "results": None, "cad_per_1000": "0.210315"},
        ]
        self.usage.return_value = (search, GeminiUsage(({"creator": "Creator A", "cost_usd": None, "fx_rate": "1.4"},)))
        self.runs.return_value = [
            ("sample", "Creator A", "instagram-000", "published", ["instagram"]),
            ("sample", "Creator A", "youtube-000", "publish_uncertain", ["youtube"]),
            ("sample", "Creator A", "instagram-001", "pending", ["instagram"]),
            ("sample", "Creator A", "youtube_replay-000", "publish_uncertain", []),
        ]
        body = report.build_report(END)
        self.assertEqual("sample", self.usage.call_args.args[0])
        for expected in (
            "Summary - Creator A (sample)", "Scheduled: Instagram 2 | YouTube 2",
            "Posts: 1 successful | 0 failed | 0 skipped", "Pending or in progress: 1", "Publish uncertain: 2",
            "Search requests: 25 (1 unknown)", "AI calls: 1",
            "AI cost: $0.0000 CAD known subtotal (1 unknown)",
        ):
            self.assertIn(expected, body)
        self.assertTrue(body.startswith("Summary - Creator A (sample)\nDate: 2026-12-28\n"))
        for filler in ("Usage through:", "Scheduled counts cover", "Legacy multi-platform"):
            self.assertNotIn(filler, body)
        self.assertIn('font-size:17px">Summary - Creator A (sample)</th>', render_alert_html(body))

    def test_multiple_creators_have_individual_summary_blocks(self):
        self.configs.return_value = {"sample": account("queue", "First", "Second")}
        body = report.build_report(END)
        html = render_alert_html(body)
        for name in ("First", "Second"):
            heading = f"Summary - {name} (sample)"
            self.assertIn(f'font-size:17px">{heading}</th>', html)
            block = body.split(heading, 1)[1].split("\n\n", 1)[0]
            for field in ("Scheduled:", "Posts:", "Search requests:", "Search cost:", "AI calls:", "AI cost:"):
                self.assertIn(field, block)
        self.assertNotIn("Pending or in progress:", body)
        self.assertNotIn("Publish uncertain:", body)

    def test_non_replay_slot_without_platform_is_rejected(self):
        self.runs.return_value = [("sample", "Creator A", "instagram-000", "pending", [])]
        with self.assertRaisesRegex(RuntimeError, "invalid platforms"):
            report.build_report(END)

    def test_shared_queue_is_rejected(self):
        self.selected.return_value = ["a", "b"]
        self.configs.return_value = {"a": account("shared"), "b": account("shared")}
        with self.assertRaisesRegex(RuntimeError, "double-count"):
            report.build_report(END)


if __name__ == "__main__":
    unittest.main()
