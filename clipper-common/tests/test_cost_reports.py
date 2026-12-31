from datetime import datetime, timezone
from decimal import Decimal
import json
import os
import re
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

from common.cost_reports import initialize_monthly_tracking, monthly_cost_lines, search_cost, usage_between, usage_lines
from common.creators import active_creator_name
from common.gemini_usage import request_gemini
from common.job import job
from common import reporting_store
from common.reporting import record_search_usage
from common.cost_reports import LIGHTSAIL_DAILY_CAD


@unittest.skipUnless(os.environ.get("CLIPPER_TEST_DATABASE"), "Requires an isolated PostgreSQL test database")
class CostReportTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        database = os.environ["CLIPPER_TEST_DATABASE"]
        if not re.fullmatch(r"clipper_reporting_test_[a-f0-9]{32}", database) or os.environ.get("CLIPPER_STATE_DB") != database:
            raise RuntimeError("Tests require an isolated reporting test database.")

    def setUp(self):
        self.account = "test" + uuid4().hex
        self.enterContext(job(self.account))
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.queue = self.root / "queue"
        self.queue.mkdir()

    def at(self, month, day, hour=12):
        return datetime(2026, month, day, hour, tzinfo=timezone.utc)

    def test_monthly_excludes_past_restarts_without_double_count_and_resets(self):
        with reporting_store._connection() as db, db.cursor() as cursor:
            cursor.execute(
                "INSERT INTO clipper.reporting_tracking (id, started_at) VALUES (1, %s) "
                "ON CONFLICT (id) DO UPDATE SET started_at = EXCLUDED.started_at",
                (self.at(10, 23).isoformat(),),
            )
        record_search_usage(self.queue, 1000, now=self.at(10, 22))
        started = initialize_monthly_tracking(self.root, self.at(10, 23))
        self.assertEqual(started, initialize_monthly_tracking(self.root, self.at(10, 30)))
        record_search_usage(self.queue, 100, now=self.at(10, 24))
        response = Mock(status_code=200, json=lambda: {"usageMetadata": {"promptTokenCount": 1000, "candidatesTokenCount": 100}})
        with patch("common.gemini_usage.requests.post", return_value=response):
            request_gemini(self.queue, model="gemini-2.5-flash", stage="summary", url="https://example.invalid")
        with reporting_store._connection() as db, db.cursor() as cursor:
            cursor.execute("UPDATE clipper.reporting_gemini SET occurred_at=%s WHERE account_id=%s",
                           (self.at(10, 24).isoformat(), self.account))
        lines = monthly_cost_lines(self.root, [self.account], self.at(10, 24), "UTC", LIGHTSAIL_DAILY_CAD)
        self.assertIn("Search cost: $0.02 CAD", lines)
        self.assertIn("Hosting cost: $0.56 CAD", lines)
        self.assertEqual(lines, monthly_cost_lines(self.root, [self.account], self.at(10, 24), "UTC", LIGHTSAIL_DAILY_CAD))
        record_search_usage(self.queue, 200, now=self.at(11, 1))
        november = monthly_cost_lines(self.root, [self.account], self.at(11, 1), "UTC", LIGHTSAIL_DAILY_CAD)
        self.assertIn("Search cost: $0.04 CAD", november)
        self.assertIn("Hosting cost: $0.28 CAD", november)
        self.assertIn("AI cost: $0.00 CAD", november)

    def test_model_stages_collapsed_and_creator_saved_for_rejected_and_successful_calls(self):
        token = active_creator_name.set("Cuffem")
        self.addCleanup(active_creator_name.reset, token)
        record_search_usage(self.queue, 25)
        response = Mock(status_code=200, json=lambda: {"usageMetadata": {"promptTokenCount": 1000, "candidatesTokenCount": 100}})
        with patch("common.gemini_usage.requests.post", return_value=response):
            for stage in ("summary", "transcription_context"):
                request_gemini(self.queue, model="gemini-2.5-flash", stage=stage, url="https://example.invalid")
        with reporting_store._connection() as db, db.cursor() as cursor:
            cursor.execute("UPDATE clipper.reporting_gemini SET occurred_at=%s WHERE account_id=%s",
                           (self.at(10, 23).isoformat(), self.account))
            cursor.execute("UPDATE clipper.reporting_apify SET occurred_at=%s WHERE account_id=%s",
                           (self.at(10, 23).isoformat(), self.account))
        search, ai = usage_between(self.account, self.at(10, 1), self.at(11, 1))
        self.assertEqual("Cuffem", search[0]["creator"])
        self.assertEqual({"Cuffem"}, {r["creator"] for r in ai.rows})
        text = "\n".join(usage_lines(search, ai))
        self.assertEqual(1, text.count("gemini-2.5-flash:"))
        self.assertIn("AI calls: 2", text)
        self.assertNotIn("tokens", text)
        self.assertNotIn("summary", text)

    def test_search_cost_uses_the_recorded_rate(self):
        record_search_usage(
            self.queue,
            1000,
            now=self.at(10, 23),
            cad_per_1000=Decimal("4.26"),
        )
        rows, _ = usage_between(self.account, self.at(10, 1), self.at(11, 1))
        self.assertEqual(Decimal("4.26"), search_cost(rows))

if __name__ == "__main__":
    unittest.main()
