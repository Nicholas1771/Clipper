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

from common import reporting_store
from common.job import job
from common.reporting import (
    SearchUsage, cache_remaining_text, posts_for_day, publish_usage_details,
    record_post, record_search_usage, record_stage_failure, search_usage, sourcing_run,
)
from common.gemini_usage import request_gemini
from common.run_state_store import save_stage_state


@unittest.skipUnless(os.environ.get("CLIPPER_TEST_DATABASE"), "Requires an isolated PostgreSQL test database")
class ReportingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        database = os.environ["CLIPPER_TEST_DATABASE"]
        if not re.fullmatch(r"clipper_reporting_test_[a-f0-9]{32}", database) or os.environ.get("CLIPPER_STATE_DB") != database:
            raise RuntimeError("Tests require an isolated reporting test database.")

    def test_creator_survives_status_updates_and_appears_for_unscheduled_daily_rows(self):
        when = "2026-10-15T18:00:00+00:00"
        record_post(self.queue, when, ["instagram"], "in progress", creator="Nevaeh")
        record_post(self.queue, when, ["instagram"], "published", "clip123")
        rows = posts_for_day(self.queue, date(2026, 10, 15), "UTC")
        self.assertEqual(rows[0]["creator"], "Nevaeh")

    def test_existing_post_history_remains_readable(self):
        when = "2026-10-15T18:00:00+00:00"
        reporting_store.record_post(self.account, when, ["instagram"], "published", "original")
        rows = posts_for_day(self.queue, date(2026, 10, 15), "UTC")
        self.assertEqual(rows[0]["status"], "published")
        self.assertEqual(rows[0]["detail"], "original")
        self.assertEqual(rows[0]["creator"], "")

    def setUp(self):
        self.account = "test" + uuid4().hex
        self.enterContext(job(self.account, account_name="KickzsClipz"))
        with reporting_store._connection() as db, db.cursor() as cursor:
            cursor.execute(
                "INSERT INTO clipper.reporting_tracking (id, started_at) VALUES (1, %s) "
                "ON CONFLICT (id) DO UPDATE SET started_at = EXCLUDED.started_at",
                ("2026-10-15T00:00:00+00:00",),
            )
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

    def test_outcomes_persist_and_plan_resave_cannot_erase_them(self):
        when = "2026-10-15T18:00:00+00:00"
        record_post(self.queue, when, ["instagram", "youtube"], "planned")
        record_post(self.queue, when, ["instagram"], "published", "clip123")
        record_post(self.queue, when, ["youtube"], "failed", "quota")
        record_post(self.queue, when, ["instagram", "youtube"], "planned")
        rows = posts_for_day(self.queue, date(2026, 10, 15), "UTC")
        self.assertEqual(["published", "failed"], [row["status"] for row in rows])
        self.assertEqual("quota", rows[1]["detail"])
        self.assertEqual([], posts_for_day(self.queue, date(2026, 10, 16), "UTC"))
        record_post(self.queue, when, ["instagram", "youtube"], "abandoned")
        self.assertEqual(rows, posts_for_day(self.queue, date(2026, 10, 15), "UTC"))

    def test_stage_crashes_are_recorded_but_unrelated_idle_errors_are_not(self):
        when = "2026-10-15T18:00:00+00:00"
        for stage, phase in [("ClipAI", "source_consumed"), ("ClipEditor", "ai_processed")]:
            save_stage_state(self.account, "scheduler", "scheduler", phase, {
                "scheduled_for": when, "platforms": ["instagram"], "phase": phase,
            })
            with mock.patch("common.alerts.send_email_alert") as email:
                self.assertTrue(record_stage_failure(self.queue, stage, RuntimeError("service down")))
                email.assert_not_called()
            row = posts_for_day(self.queue, date(2026, 10, 15), "UTC")[0]
            self.assertEqual("failed", row["status"])
            self.assertEqual(f"{stage}: service down", row["detail"])
        save_stage_state(self.account, "scheduler", "scheduler", "complete", {
            "scheduled_for": when, "phase": "complete",
        })
        record_stage_failure(self.queue, "ClipAI", RuntimeError("unrelated"))
        self.assertEqual(row, posts_for_day(self.queue, date(2026, 10, 15), "UTC")[0])

    def test_final_stage_failure_sends_one_formatted_alert_only_when_no_publish_completed(self):
        when = "2026-10-15T18:00:00+00:00"
        save_stage_state(self.account, "scheduler", "scheduler", "source_consumed", {
            "scheduled_for": when,
            "platforms": ["instagram", "youtube"],
            "creator_name": "Cuffem",
            "phase": "source_consumed",
        })
        mail_settings = {
            "environment": "PROD", "alert_email_enabled": True, "alert_email_smtp_host": "smtp.example.com",
            "alert_email_smtp_port": 587, "alert_email_use_tls": True,
            "alert_email_from": "sender@example.com", "alert_email_to": "recipient@example.com",
            "alert_email_timeout_seconds": 20,
        }
        mail_secrets = {"alert_email_username": "", "alert_email_password": ""}
        with mock.patch("common.alerts.load_settings", return_value=mail_settings), \
             mock.patch("common.alerts.load_secrets", return_value=mail_secrets), \
             mock.patch("common.alerts.smtplib.SMTP") as smtp:
            self.assertTrue(record_stage_failure(self.queue, "ClipAI", RuntimeError("Gemini timed out")))
            self.assertTrue(record_stage_failure(self.queue, "ClipAI", RuntimeError("No publish after timeout"), final=True))
            self.assertTrue(record_stage_failure(self.queue, "ClipAI", RuntimeError("still no publish"), final=True))
        sent = smtp.return_value.__enter__.return_value.send_message
        sent.assert_called_once()
        message = sent.call_args.args[0]
        self.assertEqual("Clipper | KickzsClipz | IG/YT | Fail - ClipAI", message["Subject"])
        body = message.get_body(preferencelist=("plain",)).get_content()
        self.assertIn("Stage: ClipAI", body)
        self.assertIn("Scheduled for: 2026-10-15T18:00:00+00:00", body)
        self.assertIn("Creator: Cuffem", body)
        self.assertIn("Type: RuntimeError", body)
        self.assertIn("Gemini timed out", body)
        self.assertIn("No publish after timeout", body)
        self.assertIn("multipart/alternative", message.get_content_type())

    def test_final_stage_failure_does_not_alert_after_another_platform_published(self):
        when = "2026-10-15T18:00:00+00:00"
        save_stage_state(self.account, "scheduler", "scheduler", "ai_processed", {
            "scheduled_for": when,
            "platforms": ["instagram", "youtube"],
            "phase": "ai_processed",
        })
        record_post(self.queue, when, ["instagram"], "published", "ig123")
        with mock.patch("common.alerts.send_email_alert") as email:
            self.assertTrue(record_stage_failure(
                self.queue, "ClipEditor", RuntimeError("editor reported an error"), final=True,
            ))
        email.assert_not_called()

    def test_status_journal_failure_is_logged_without_reclassifying_publish(self):
        with mock.patch("common.reporting.reporting_store.record_post", side_effect=psycopg2.OperationalError("disk full")), \
             self.assertLogs("common.reporting", level="ERROR"):
            self.assertFalse(record_post(self.queue, "2026-10-15T18:00:00+00:00", ["instagram"], "published"))

    def test_publish_details_use_stable_run_id_and_live_cache(self):
        run = self.queue / "processing" / "clip"
        run.mkdir(parents=True)
        with sourcing_run() as run_id:
            record_search_usage(self.queue, 25)
        state = {
            "run_reporting": {"run_id": run_id, "creator_id": "creator"},
            "creator_snapshot": {"name": "creator", "display_name": "Creator", "settings": {}},
        }
        with mock.patch("common.run_state_store.load_queue_state", return_value=state), \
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
        self.assertIn("predates usage tracking", publish_usage_details(self.queue))
        self.assertIn("Search requests (run): 0", replay)
        self.assertIn("$0.0000 CAD", replay)
        self.assertIn("cache: 2", replay)

    def test_missing_and_unreadable_cache(self):
        with mock.patch("common.reporting.candidate_store.load_candidate_cache", return_value=None):
            self.assertIn("cache: 0", cache_remaining_text("creator"))
        with mock.patch("common.reporting.candidate_store.load_candidate_cache", side_effect=psycopg2.OperationalError("unavailable")), \
             self.assertLogs("common.reporting", level="WARNING"):
            self.assertIn("cache: unknown", cache_remaining_text("creator"))

