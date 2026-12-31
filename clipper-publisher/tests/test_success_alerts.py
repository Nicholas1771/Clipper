from datetime import datetime, timezone
import json
import os
import re
import sys
import types
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest import mock

from clippublisher import runner
from clippublisher.config import AppConfig
from clippublisher.models import QueueItem
from common.job import job
from common.reporting import record_search_usage, sourcing_run
from common.run_state_store import save_stage_state


@unittest.skipUnless(os.environ.get("CLIPPER_TEST_DATABASE"), "Requires an isolated PostgreSQL test database")
class SuccessAlertTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        database = os.environ["CLIPPER_TEST_DATABASE"]
        if not re.fullmatch(r"clipper_publisher_test_[a-f0-9]{32}", database) or os.environ.get("CLIPPER_STATE_DB") != database:
            raise RuntimeError("Tests require an isolated publisher test database.")

    def setUp(self):
        state = types.ModuleType("clipper_state")
        state.get_clip_run = mock.Mock(return_value={"account_id": "sample", "platforms": ["instagram"]})
        state.get_next_scheduled_slot = mock.Mock(
            return_value=datetime(2026, 10, 17, 23, 55, tzinfo=timezone.utc)
        )
        self.state = state
        modules = mock.patch.dict(sys.modules, {"clipper_state": state})
        modules.start()
        self.addCleanup(modules.stop)
        self.enterContext(job("sample", run_id="sample-instagram-000"))
        save_stage_state("sample", "scheduler", "scheduler", "scheduled", {"slot_index": 2, "total_slots": 5})
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.queue = self.root / "queue"
        self.run = self.queue / "clip"
        (self.run / "source").mkdir(parents=True)
        (self.run / "editor").mkdir()
        self.manifest = self.run / "source" / "clip.json"
        self.source = {
            "clip_id": "123", "author_handle": "original",
            "url": "https://www.tiktok.com/@original/video/123",
            "created_at": "2026-10-17T18:00:00Z",
            "engagement": {"plays": 105100},
            "text": "Original caption <not HTML> & hashtags",
        }
        self.manifest.write_text(json.dumps(self.source), encoding="utf-8")
        self.item = QueueItem(self.run, self.manifest, self.run / "editor" / "clip.mp4", "123", "Generated caption", "original")
        self.config = mock.Mock(spec=AppConfig, queue_dir=self.queue, timezone_name="America/New_York")
        self.branding = self.run / "editor" / "branding.json"
        self.branding.write_text(json.dumps({"mode": "Manual", "placement": 6}))
        with sourcing_run() as run_id:
            record_search_usage(self.queue, 25)
        self.run_id = run_id

    def details(self, **kwargs):
        metadata = {
            "creator_snapshot": {
                "name": "n3on", "display_name": "N3on", "settings": {"STREAMER_HASHTAG": "n3on"},
            },
            "run_reporting": {"run_id": self.run_id, "creator_id": "n3on"},
        }
        with mock.patch("common.run_state_store.load_queue_state", return_value=metadata), \
             mock.patch.object(runner, "datetime", wraps=datetime) as clock:
            clock.now.return_value = datetime(2026, 10, 17, 23, tzinfo=timezone.utc)
            return runner.posted_alert_details(self.config, self.item, **kwargs)

    def test_success_body_matches_requested_layout_and_html_has_clickable_link(self):
        details = self.details()
        with mock.patch.object(runner, "send_email_alert") as send:
            runner.send_posted_alert(
                clip_id="123", author_handle="original", publish_result={"id": "ig123"},
                details=details, subject=runner.alert_subject(self.config, "123", "Success"),
            )
        call = send.call_args.kwargs
        self.assertEqual("Success [3/5]", call["subject"])
        self.assertEqual(
            "Info\n"
            "Creator: N3on\n"
            "Cached Clip Count: 0\n"
            "Next scheduled run: 2026-10-17 19:55:00\n\n"
            "Source\n"
            "Clip ID: 123\n"
            "Author: @original\n"
            "Link: https://www.tiktok.com/@original/video/123\n"
            "Views: 105,100\n"
            "Age: 5.0 hours\n"
            "Caption: Original caption <not HTML> & hashtags\n\n"
            "Usage\n"
            "Search requests: 25\n"
            "AI requests: unknown (no recorded usage)\n",
            call["body"].replace("Instagram publish id: ig123\n", ""),
        )
        self.assertIn('<a href="https://www.tiktok.com/@original/video/123"', call["html_body"])
        self.assertIn("Original caption &lt;not HTML&gt; &amp; hashtags", call["html_body"])
        self.assertNotIn("Generated caption", call["body"])

    def test_editor_block_is_not_in_success_email(self):
        self.assertNotIn("Editor", self.details())
        self.assertNotIn("Branding:", self.details())

    def test_missing_postgres_creator_metadata_fails_explicitly(self):
        self.manifest.write_text('{"clip_id": "123"}')
        self.branding.unlink()
        with mock.patch("common.run_state_store.load_queue_state", return_value={"phase": "published"}):
            with self.assertRaisesRegex(RuntimeError, "PostgreSQL creator metadata is missing"):
                runner.posted_alert_details(self.config, self.item)

    def test_invalid_or_future_timestamp_is_reported_unknown(self):
        for value in ["not-a-date", "2026-10-17T18:00:00", "2026-10-18T18:00:00Z"]:
            with self.subTest(value=value):
                self.source["created_at"] = value
                self.manifest.write_text(json.dumps(self.source))
                with self.assertLogs(runner.logger, level="WARNING"):
                    self.assertIn("Age: unknown", self.details())

    def test_html_escapes_caption_and_rejects_unsafe_links(self):
        for link in ['javascript:alert(1)', 'https://[invalid']:
            html = runner.posted_alert_html(f"Source\nLink: {link}\nCaption: <script>alert(1)</script>")
            self.assertNotIn("<a ", html)
            self.assertNotIn("<script>", html)
        html = runner.posted_alert_html('Link: https://www.tiktok.com/video/123?a=1&b="quoted"')
        self.assertIn('a=1&amp;b=&quot;quoted&quot;', html)

    def test_youtube_replay_uses_zero_searches_and_same_sections(self):
        self.state.get_clip_run.return_value["platforms"] = ["youtube"]
        self.state.get_next_scheduled_slot.return_value = datetime(2026, 10, 17, 23, 30, tzinfo=timezone.utc)
        details = self.details(replay=True)
        self.assertIn("Next scheduled run: 2026-10-17 19:30:00", details)
        self.assertIn("Search requests: 0", details)
        with mock.patch.object(runner, "send_email_alert") as send:
            runner.send_posted_alert(
                clip_id="123", author_handle="original", platform="youtube",
                publish_result={"id": "yt123", "url": "https://youtube.com/shorts/yt123"},
                details=details,
            )
        self.assertIn("YouTube video: https://youtube.com/shorts/yt123\n", send.call_args.kwargs["body"])

    def test_no_remaining_schedule(self):
        self.state.get_next_scheduled_slot.return_value = None
        self.assertIn("Next scheduled run: none left today", self.details())

    def test_airflow_schedule_comes_from_postgres_instead_of_legacy_file(self):
        import sys
        import types

        state = types.ModuleType("clipper_state")
        state.get_clip_run = mock.Mock(return_value={"account_id": "sample", "platforms": ["instagram"]})
        state.get_next_scheduled_slot = mock.Mock(return_value=datetime(2026, 10, 17, 23, 30, tzinfo=timezone.utc))
        with mock.patch.dict(sys.modules, {"clipper_state": state}):
            self.assertIn("Next scheduled run: 2026-10-17 19:30:00", self.details())
        self.assertEqual("sample", state.get_next_scheduled_slot.call_args.args[0])

    def test_airflow_youtube_replay_uses_its_postgres_schedule(self):
        import sys
        import types

        state = types.ModuleType("clipper_state")
        state.get_clip_run = mock.Mock(return_value={"account_id": "sample", "platforms": ["youtube"]})
        state.get_next_scheduled_slot = mock.Mock(return_value=datetime(2026, 10, 17, 23, 30, tzinfo=timezone.utc))
        with mock.patch.dict(sys.modules, {"clipper_state": state}), \
             job("sample", run_id="sample-youtube-000"):
            self.assertIn("Next scheduled run: 2026-10-17 19:30:00", self.details(replay=True))
        self.assertEqual("sample", state.get_next_scheduled_slot.call_args.args[0])
        self.assertEqual("youtube", state.get_next_scheduled_slot.call_args.kwargs["platform"])

    def test_platform_workflow_alert_uses_its_own_schedule(self):
        import sys
        import types

        state = types.ModuleType("clipper_state")
        state.get_clip_run = mock.Mock(return_value={"account_id": "sample", "platforms": ["instagram"]})
        state.get_next_scheduled_slot = mock.Mock(return_value=datetime(2026, 10, 17, 23, 30, tzinfo=timezone.utc))
        with mock.patch.dict(sys.modules, {"clipper_state": state}):
            self.details()
        self.assertEqual("instagram", state.get_next_scheduled_slot.call_args.kwargs["platform"])

    def test_missing_airflow_context_does_not_use_local_schedule(self):
        with job("sample"), \
             self.assertLogs(runner.logger, level="ERROR"):
            result = self.details()
        self.assertIn("Next scheduled run: unavailable", result)
        self.state.get_next_scheduled_slot.assert_not_called()

    def test_database_failure_does_not_use_local_schedule(self):
        self.state.get_next_scheduled_slot.side_effect = RuntimeError("database unavailable")
        with self.assertLogs(runner.logger, level="ERROR"):
            result = self.details()
        self.assertIn("Next scheduled run: unavailable", result)

    def test_run_must_match_account_and_platform(self):
        for run in ({"account_id": "other", "platforms": ["instagram"]},
                    {"account_id": "sample", "platforms": []},
                    {"account_id": "sample", "platforms": ["instagram", "youtube"]}):
            with self.subTest(run=run):
                self.state.get_clip_run.return_value = run
                with self.assertLogs(runner.logger, level="ERROR"):
                    result = self.details()
                self.assertIn("Next scheduled run: unavailable", result)
                self.state.get_next_scheduled_slot.assert_not_called()


if __name__ == "__main__":
    unittest.main()
