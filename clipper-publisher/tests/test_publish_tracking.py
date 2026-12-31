import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest import mock

from clippublisher import runner as publisher
from clippublisher.config import AppConfig
from state_fakes import install_postgres_state, register_run


class PublishTrackingTests(unittest.TestCase):
    def setUp(self):
        install_postgres_state(self)
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        queue = Path(self.tmp.name) / "queue"
        self.run = queue / "item"
        (self.run / "source").mkdir(parents=True)
        (self.run / "editor").mkdir()
        (self.run / "source" / "clip.json").write_text(
            json.dumps({"clip_id": "clip-1", "author_handle": "author"}), encoding="utf-8",
        )
        (self.run / "editor" / "clip_edited.mp4").write_bytes(b"video")
        register_run(self.run.name)
        config = mock.MagicMock(spec=AppConfig)
        config.queue_dir = queue
        config.timezone_name = "UTC"
        config.ready_stability_seconds = 0
        config.media_base_url = "https://media.example"
        self.runner = publisher.QueuePublisherRunner(config)

    def test_requires_tracking_before_claiming_or_publishing(self):
        with mock.patch.object(publisher, "claim_item") as claim, \
             mock.patch.object(publisher, "publish_to_instagram") as publish:
            with self.assertRaisesRegex(RuntimeError, "Airflow-owned"):
                self.runner.process_one_ready_item()
        claim.assert_not_called()
        publish.assert_not_called()

    def test_failed_intent_prevents_external_publish(self):
        external = mock.Mock()
        confirmed = mock.Mock()

        def publish(*args, **kwargs):
            kwargs["on_publish_started"]()
            external()
            kwargs["on_publish_confirmed"]()

        with mock.patch.object(publisher, "resolve_publish_access_token", return_value="token"), \
             mock.patch.object(publisher, "publish_to_instagram", side_effect=publish), \
             mock.patch.object(publisher, "record_post"), \
             mock.patch.object(publisher, "send_email_alert"), \
             mock.patch.object(publisher, "config_for_run", side_effect=lambda config, run_dir: config), \
             self.assertLogs(publisher.logger, level="ERROR"):
            with self.assertRaisesRegex(RuntimeError, "intent unavailable"):
                self.runner.process_one_ready_item(
                    on_publish_started=mock.Mock(side_effect=RuntimeError("intent unavailable")),
                    on_publish_confirmed=confirmed,
                )
        external.assert_not_called()
        confirmed.assert_not_called()

    def test_external_callbacks_receive_actual_claimed_identity(self):
        events = []

        def publish(*args, **kwargs):
            kwargs["on_publish_started"]()
            events.append(("external", "clip-1"))
            kwargs["on_publish_confirmed"]()
            return {"id": "post"}

        with mock.patch.object(publisher, "resolve_publish_access_token", return_value="token"), \
             mock.patch.object(publisher, "publish_to_instagram", side_effect=publish), \
             mock.patch.object(publisher, "record_post"), \
             mock.patch.object(publisher, "send_posted_alert"), \
             mock.patch.object(publisher, "posted_alert_details", return_value=""), \
             mock.patch.object(publisher, "config_for_run", side_effect=lambda config, run_dir: config):
            self.assertTrue(self.runner.process_one_ready_item(
                on_publish_started=lambda clip_id: events.append(("intent", clip_id)),
                on_publish_confirmed=lambda clip_id: events.append(("confirmed", clip_id)),
            ))
        self.assertEqual([("intent", "clip-1"), ("external", "clip-1"), ("confirmed", "clip-1")], events)


if __name__ == "__main__":
    unittest.main()
