import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from clippublisher import runner as runner_module
from clippublisher.config import AppConfig
from state_fakes import QUEUE_STATES, STAGE_STATES, install_postgres_state, register_run


def make_item(queue: Path, name: str) -> Path:
    run = queue / name
    (run / "source").mkdir(parents=True)
    (run / "editor").mkdir()
    (run / "source" / "c.json").write_text(json.dumps({"clip_id": "123", "author_handle": "a"}), encoding="utf-8")
    (run / "editor" / "c_edited.mp4").write_bytes(b"x")
    register_run(name)
    return run


class SingleAttemptTests(unittest.TestCase):
    def setUp(self):
        install_postgres_state(self)
        self.started = mock.Mock()
        self.confirmed = mock.Mock()
        config_for_run = mock.patch.object(
            runner_module, "config_for_run", side_effect=lambda config, run_dir: config,
        )
        config_for_run.start()
        self.addCleanup(config_for_run.stop)
        reporting = mock.patch.object(runner_module, "record_post")
        reporting.start()
        self.addCleanup(reporting.stop)

    def process(self, runner, **kwargs):
        return runner.process_one_ready_item(
            on_publish_started=self.started,
            on_publish_confirmed=self.confirmed,
            **kwargs,
        )

    def test_missing_media_setup_fails_before_queue_claim(self):
        with tempfile.TemporaryDirectory() as tmp:
            queue = Path(tmp) / "Queue"
            run = make_item(queue, "0001_x")
            config = mock.MagicMock(spec=AppConfig)
            config.queue_dir = queue
            config.timezone_name = "UTC"
            config.ready_stability_seconds = 0
            config.media_base_url = ""
            config.s3_bucket_name = ""
            config.s3_region = ""
            config.r2_account_id = ""
            config.r2_access_key_id = ""
            config.r2_secret_access_key = ""
            config.r2_bucket_name = ""
            config.r2_public_base_url = ""
            runner = runner_module.QueuePublisherRunner(config)
            with mock.patch.object(runner, "_shared_slot_platforms", return_value=["instagram"]), \
                 mock.patch.object(runner_module, "claim_item") as claim, \
                 mock.patch.object(runner_module, "resolve_publish_access_token", return_value="token"):
                with self.assertRaisesRegex(ValueError, "public media URL or remote media storage"):
                    self.process(runner, run_dir=run)
            claim.assert_not_called()
            self.started.assert_not_called()
            self.assertEqual("edited", QUEUE_STATES[run.name]["phase"])

    def test_publish_started_callback_runs_before_external_publish(self):
        with tempfile.TemporaryDirectory() as tmp:
            queue = Path(tmp) / "Queue"
            run = make_item(queue, "0001_x")
            config = mock.MagicMock(spec=AppConfig)
            config.queue_dir = queue
            config.timezone_name = "UTC"
            config.ready_stability_seconds = 0
            config.media_base_url = "https://media.example"
            runner = runner_module.QueuePublisherRunner(config)
            events = []
            with mock.patch.object(runner, "_shared_slot_platforms", return_value=["instagram"]), \
                 mock.patch.object(runner_module, "resolve_publish_access_token", return_value="token"), \
                 mock.patch.object(runner, "_publish_claimed", side_effect=lambda *args, **kwargs: (
                     kwargs["on_publish_started"](), events.append("upload")
                 )):
                self.assertTrue(
                    runner.process_one_ready_item(
                        run_dir=run,
                        on_publish_started=lambda clip_id: events.append(("publishing", clip_id)),
                        on_publish_confirmed=self.confirmed,
                    )
                )
            self.assertEqual([("publishing", "123"), "upload"], events)

    def test_invalid_instagram_token_stops_before_queue_claim(self):
        with tempfile.TemporaryDirectory() as tmp:
            queue = Path(tmp) / "Queue"
            run = make_item(queue, "0001_x")
            config = mock.MagicMock(spec=AppConfig)
            config.queue_dir = queue
            config.timezone_name = "UTC"
            config.ready_stability_seconds = 0
            config.media_base_url = "https://media.example"
            runner = runner_module.QueuePublisherRunner(config)
            error = runner_module.InstagramTokenError("invalid token")
            with mock.patch.object(runner_module, "resolve_publish_access_token", side_effect=error), \
                 mock.patch.object(runner, "_shared_slot_platforms", return_value=["instagram"]), \
                 mock.patch.object(runner_module, "claim_item") as claim:
                with self.assertRaises(runner_module.InstagramTokenError):
                    self.process(runner)
            claim.assert_not_called()
            self.assertEqual("edited", QUEUE_STATES[run.name]["phase"])
            self.assertNotIn((run.name, "publisher"), STAGE_STATES)

    def test_invalid_token_rejected_by_meta_releases_claim_and_propagates(self):
        with tempfile.TemporaryDirectory() as tmp:
            queue = Path(tmp) / "Queue"
            run = make_item(queue, "0001_x")
            config = mock.MagicMock(spec=AppConfig)
            config.queue_dir = queue
            config.timezone_name = "UTC"
            config.ready_stability_seconds = 0
            config.media_base_url = "https://media.example"
            runner = runner_module.QueuePublisherRunner(config)
            error = runner_module.InstagramTokenError("invalid token")
            with mock.patch.object(runner_module, "resolve_publish_access_token", return_value="token"), \
                 mock.patch.object(runner, "_shared_slot_platforms", return_value=["instagram"]), \
                 mock.patch.object(runner_module, "publish_to_instagram", side_effect=error):
                with self.assertRaises(runner_module.InstagramTokenError):
                    self.process(runner)
            self.assertEqual("edited", QUEUE_STATES[run.name]["phase"])
            publish_state = STAGE_STATES[(run.name, "publisher")]
            self.assertEqual("blocked_invalid_token", publish_state["status"])
            scheduler_state = STAGE_STATES[("scheduler", "scheduler")]
            self.assertEqual("edited", scheduler_state["phase"])
            self.assertEqual("publish", scheduler_state["next_stage"])

    def test_failed_success_notification_does_not_retry_or_fail_publish(self):
        with tempfile.TemporaryDirectory() as tmp:
            queue = Path(tmp) / "Queue"
            make_item(queue, "0001_x")
            STAGE_STATES[("scheduler", "scheduler")].update({
                "phase": "edited", "platforms": ["instagram"], "completed_slots": 0,
            })
            config = mock.MagicMock(spec=AppConfig)
            config.queue_dir = queue
            config.timezone_name = "UTC"
            config.ready_stability_seconds = 0
            config.media_base_url = "https://media.example"
            runner = runner_module.QueuePublisherRunner(config)
            with mock.patch.object(runner_module, "publish_to_instagram", return_value={"id": "post"}) as publish, \
                 mock.patch.object(runner_module, "resolve_publish_access_token", return_value="token"), \
                 mock.patch.object(runner_module, "posted_alert_details", return_value="details"), \
                 mock.patch.object(runner_module, "send_posted_alert", side_effect=RuntimeError("SMTP error")), \
                 self.assertLogs(runner_module.logger, level="ERROR"):
                self.assertTrue(self.process(runner))
            publish.assert_called_once()
            self.assertTrue((queue / "Archive" / "0001_x").exists())

    def test_failed_publish_is_attempted_once_and_quarantined(self):
        with tempfile.TemporaryDirectory() as tmp:
            queue = Path(tmp) / "Queue"
            make_item(queue, "0001_x")
            config = mock.MagicMock(spec=AppConfig)
            config.queue_dir = queue
            config.timezone_name = "UTC"
            config.ready_stability_seconds = 0
            config.media_base_url = "https://media.example"
            runner = runner_module.QueuePublisherRunner(config)
            calls = []

            def boom(*a, **k):
                calls.append(1)
                raise RuntimeError("status_code=ERROR")

            with mock.patch.object(runner_module, "publish_to_instagram", boom), \
                 mock.patch.object(runner_module, "resolve_publish_access_token", lambda c: "t"), \
                 mock.patch.object(runner, "_shared_slot_platforms", return_value=["instagram"]), \
                 mock.patch.object(runner_module, "send_email_alert") as failure_email:
                with self.assertRaises(RuntimeError):
                    self.process(runner)
                failure_email.assert_called_once()
                self.assertIn("status_code=ERROR", failure_email.call_args.kwargs["body"])
                self.assertFalse(self.process(runner))
            self.assertEqual(len(calls), 1)
            self.assertEqual([], [p.name for p in queue.iterdir() if p.name not in {"processing", "Archive"}])
            self.assertTrue((queue / "Archive" / "0001_x_failed").exists())
            self.confirmed.assert_not_called()
            self.assertEqual("publish_failed", STAGE_STATES[("scheduler", "scheduler")]["phase"])


if __name__ == "__main__":
    unittest.main()
