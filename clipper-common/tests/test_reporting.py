import contextlib
from datetime import date, datetime, timezone
from decimal import Decimal
import os
import re
import psycopg2
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest import mock
from uuid import uuid4

from common import reporting_store, run_store
from common.alerts import send_scheduled_failure_alert
from common.job import current_account, job
from common.reporting import (
    SearchUsage, cache_remaining_text, publish_usage_details, record_search_usage, search_usage,
)
from common.gemini_usage import request_gemini


@contextlib.contextmanager
def sourcing_run():
    """A pipeline run whose ID usage is recorded against."""
    run_id = uuid4().hex
    with job(current_account(), run_id=run_id):
        yield run_id


@unittest.skipUnless(os.environ.get("CLIPPER_TEST_DATABASE"), "Requires an isolated PostgreSQL test database")
class ReportingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        database = os.environ["CLIPPER_TEST_DATABASE"]
        if not re.fullmatch(r"clipper_reporting_test_[a-f0-9]{32}", database) or os.environ.get("CLIPPER_STATE_DB") != database:
            raise RuntimeError("Tests require an isolated reporting test database.")

    def setUp(self):
        self.account = "test" + uuid4().hex
        self.enterContext(job(self.account, account_name="KickzsClipz"))
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.queue = self.root / "queue"
        self.queue.mkdir()
        from common.creators import active_creator_name
        token = active_creator_name.set("")
        self.addCleanup(active_creator_name.reset, token)

    def test_usage_is_counted_per_run(self):
        with sourcing_run() as first:
            record_search_usage(self.queue, 999)
            record_search_usage(self.queue, 1)
        with sourcing_run() as second:
            record_search_usage(self.queue, 0)
        usage = search_usage(self.queue, run_id=first)
        self.assertEqual(1000, usage.requests)
        self.assertEqual(Decimal("0.210315"), usage.cost_cad)
        self.assertEqual(SearchUsage(), search_usage(self.queue, run_id=second))
        self.assertIn("$0.2103 CAD", usage.email_text("run"))

    def test_existing_usage_history_preserves_rate(self):
        reporting_store.record_search(self.account, "legacy-run", datetime.now(timezone.utc), 1000, "4.26", "")
        usage = search_usage(self.queue, run_id="legacy-run")
        self.assertEqual(1000, usage.requests)
        self.assertEqual(Decimal("4.26"), usage.cost_cad)

    def test_local_day_boundaries_and_profile_isolation(self):
        day = date(2026, 10, 15)
        for at, count in [
            ("2026-10-15T03:59:59+00:00", 100),
            ("2026-10-15T04:00:00+00:00", 10),
            ("2026-10-16T03:59:59+00:00", 20),
            ("2026-10-16T04:00:00+00:00", 200),
        ]:
            record_search_usage(self.queue, count, now=datetime.fromisoformat(at))
        with job("other"):
            record_search_usage(self.root / "other_queue", 300)
        self.assertEqual(30, search_usage(self.queue, day=day, tz_name="America/New_York").requests)

    def test_unknown_usage_is_not_silently_counted_as_free(self):
        with sourcing_run() as run_id:
            reporting_store.record_search(self.account, run_id, datetime.now(timezone.utc), None, "4.26", "")
        usage = search_usage(self.queue, run_id=run_id)
        self.assertEqual(1, usage.unknown_calls)
        self.assertIn("unknown usage", usage.email_text("run"))

    def test_scheduled_failure_alert_describes_the_current_run(self):
        run = {
            "run_id": "run-1", "platforms": ["instagram", "youtube"], "creator_name": "Cuffem",
            "slot_at": datetime(2026, 10, 15, 18, tzinfo=timezone.utc),
        }
        mail_settings = {
            "environment": "PROD", "alert_email_enabled": True, "alert_email_smtp_host": "smtp.example.com",
            "alert_email_smtp_port": 587, "alert_email_use_tls": True,
            "alert_email_from": "sender@example.com", "alert_email_to": "recipient@example.com",
            "alert_email_timeout_seconds": 20,
        }
        mail_secrets = {"alert_email_username": "", "alert_email_password": ""}
        with mock.patch.object(run_store, "current_run", return_value=run), \
             mock.patch("common.alerts.load_settings", return_value=mail_settings), \
             mock.patch("common.alerts.load_secrets", return_value=mail_secrets), \
             mock.patch("common.alerts.smtplib.SMTP") as smtp:
            self.assertTrue(send_scheduled_failure_alert(
                queue_dir=self.queue, stage="ClipSourcer", error_type="RuntimeError", details="Gemini timed out",
            ))
        message = smtp.return_value.__enter__.return_value.send_message.call_args.args[0]
        self.assertEqual("Clipper | KickzsClipz | IG/YT | Fail - ClipSourcer", message["Subject"])
        body = message.get_body(preferencelist=("plain",)).get_content()
        self.assertIn("Stage: ClipSourcer", body)
        self.assertIn("Scheduled for: 2026-10-15T18:00:00+00:00", body)
        self.assertIn("Creator: Cuffem", body)
        self.assertIn("Type: RuntimeError", body)
        self.assertIn("Gemini timed out", body)
        self.assertIn("multipart/alternative", message.get_content_type())

    def test_publish_details_use_the_run_id_and_live_cache(self):
        run = self.queue / "processing" / "clip"
        run.mkdir(parents=True)
        with sourcing_run() as run_id:
            record_search_usage(self.queue, 25)
        runs = {"clip": {"run_id": run_id, "creator_id": "creator", "creator_name": "Creator"}}
        with mock.patch.object(run_store, "folder_runs", return_value=runs), \
             mock.patch("common.reporting.candidate_store.load_candidate_cache", return_value={"items": [{"id": "a"}, {"id": "b"}]}) as cache:
            body = publish_usage_details(self.queue, run)
            self.assertIn("Search requests (run): 25", body)
            self.assertIn("$0.0053 CAD", body)
            self.assertIn("cache: 2", body)
            compact = publish_usage_details(self.queue, run, compact=True)
            self.assertTrue(compact.startswith("Search requests: 25\nSearch cost: $0.0053 CAD\nSearch cache count: 2\n"))
            self.assertIn("Gemini AI cost (run): unknown", compact)
            replay = publish_usage_details(self.queue, run, replay=True)
            cache.assert_any_call(self.account, "creator")
        self.assertIn("no run recorded", publish_usage_details(self.queue))
        self.assertIn("Search requests (run): 0", replay)
        self.assertIn("$0.0000 CAD", replay)
        self.assertIn("cache: 2", replay)

    def test_missing_and_unreadable_cache(self):
        with mock.patch("common.reporting.candidate_store.load_candidate_cache", return_value=None):
            self.assertIn("cache: 0", cache_remaining_text("creator"))
        with mock.patch("common.reporting.candidate_store.load_candidate_cache", side_effect=psycopg2.OperationalError("unavailable")), \
             self.assertLogs("common.reporting", level="WARNING"):
            self.assertIn("cache: unknown", cache_remaining_text("creator"))

