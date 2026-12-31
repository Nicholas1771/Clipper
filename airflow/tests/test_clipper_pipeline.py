from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
import sys
import tempfile
import unittest
from types import ModuleType, SimpleNamespace
from unittest.mock import patch
from unittest.mock import MagicMock

AIRFLOW_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = AIRFLOW_ROOT.parent
for source in ("clipper-common", "clipper-sourcer", "clipper-ai", "clipper-editor", "clipper-publisher"):
    sys.path.insert(0, str(REPO_ROOT / source / "src"))
sys.path.insert(0, str(AIRFLOW_ROOT))

import clipper_pipeline


def runtime(queue_dir: Path = Path("queue"), youtube_account_name: str | None = "YouTubeName") -> SimpleNamespace:
    return SimpleNamespace(
        queue_dir=queue_dir, account={"timezone": "UTC", "youtube_account_name": youtube_account_name},
    )


class PlatformStateTests(unittest.TestCase):
    def test_missing_instagram_media_setup_fails_before_sourcing(self) -> None:
        run = {"platforms": ["instagram"], "run_id": "sample"}
        with (
            patch("clippublisher.config.AppConfig.from_runtime", return_value=MagicMock()),
            patch("clippublisher.media_storage.validate_instagram_media", side_effect=ValueError("media setup")),
            patch.object(clipper_pipeline, "_initialize_platform_state") as initialize,
        ):
            with self.assertRaisesRegex(ValueError, "media setup"):
                clipper_pipeline._source_clip(run, runtime())
        initialize.assert_not_called()

    def test_marker_records_the_slot_and_returns_the_account_queue(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            queue_dir = Path(temporary)
            run = {
                "run_id": "sample-20261227-clip-000",
                "account_id": "sample",
                "slot_at": datetime.fromisoformat("2026-12-27T20:13:00-05:00"),
                "creator_id": "creator",
                "creator_name": "Creator",
                "platforms": ["instagram"],
            }
            state_store = ModuleType("common.run_state_store")
            state_store.save_stage_state = MagicMock()
            with patch.dict(sys.modules, {"common.run_state_store": state_store}):
                result = clipper_pipeline._initialize_platform_state(run, runtime(queue_dir))

        self.assertEqual(result, queue_dir)
        account, run_id, stage, status, marker = state_store.save_stage_state.call_args.args
        self.assertEqual((account, run_id, stage, status), ("sample", "scheduler", "scheduler", "scheduled"))
        self.assertEqual(marker["airflow_run_id"], run["run_id"])
        self.assertEqual(marker["airflow_account_id"], "sample")
        self.assertEqual(marker["creator"], "creator")
        self.assertEqual(marker["next_stage"], "source")

    def test_replay_without_upload_is_reported_as_failure(self) -> None:
        run = {
            "run_id": "sample-20261227-youtube_replay-000",
            "slot_at": datetime.fromisoformat("2026-12-27T11:00:00-05:00"),
        }
        replay = MagicMock()
        replay.is_unassigned_slot.return_value = False
        replay.process_due.return_value = False
        with (
            patch("clippublisher.config.AppConfig.from_runtime",
                  return_value=SimpleNamespace(timezone_name="UTC")),
            patch("clippublisher.youtube_replay.YouTubeReplay", return_value=replay),
            patch.object(clipper_pipeline, "get_clip_run", return_value={"status": "running"}),
            patch.object(clipper_pipeline, "update_clip_run") as update,
        ):
            with self.assertRaisesRegex(RuntimeError, "was not uploaded"):
                clipper_pipeline._run_youtube_replay(run, runtime())
        self.assertEqual(update.call_args.kwargs["status"], "failed")

    def test_unassigned_replay_slot_is_skipped_without_upload(self) -> None:
        run = {
            "run_id": "sample-20261227-youtube_replay-000",
            "slot_at": datetime.fromisoformat("2026-12-27T11:00:00-05:00"),
        }
        replay = MagicMock()
        replay.is_unassigned_slot.return_value = True
        with (
            patch("clippublisher.config.AppConfig.from_runtime",
                  return_value=SimpleNamespace(timezone_name="UTC")),
            patch("clippublisher.youtube_replay.YouTubeReplay", return_value=replay),
            patch.object(clipper_pipeline, "update_clip_run") as update,
        ):
            clipper_pipeline._run_youtube_replay(run, runtime())
        replay.process_due.assert_not_called()
        self.assertEqual("skipped", update.call_args.kwargs["status"])

    def test_only_platform_adhoc_youtube_uses_direct_publish(self) -> None:
        publisher = MagicMock()
        publisher.process_one_ready_item.return_value = True
        for key, platforms, expected in (
            ("platform-adhoc-123", ["youtube"], True),
            ("platform-adhoc-123", ["instagram"], False),
            ("youtube-000", ["youtube"], False),
            ("adhoc-123", ["youtube"], False),
        ):
            with self.subTest(key=key, platforms=platforms), \
                 patch("clippublisher.config.AppConfig.from_runtime", return_value=MagicMock()), \
                 patch("clippublisher.runner.QueuePublisherRunner", return_value=publisher), \
                 patch.object(clipper_pipeline, "update_clip_run"):
                clipper_pipeline._publish_clip(
                    {"run_id": "sample", "account_id": "sample", "slot_key": key, "platforms": platforms},
                    runtime(), Path("item"), "a" * 64,
                )
                self.assertEqual(expected, publisher.process_one_ready_item.call_args.kwargs["direct_youtube"])

    def test_youtube_runs_are_watermarked_with_the_youtube_account_name(self) -> None:
        @dataclass(frozen=True)
        class Config:
            watermark_text: str = "InstagramName"

        for platforms, expected in ((["youtube"], "YouTubeName"), (["instagram"], "InstagramName")):
            with self.subTest(platforms=platforms), \
                 patch("clipeditor.config.AppConfig.from_runtime", return_value=Config()):
                self.assertEqual(
                    expected, clipper_pipeline._editor_config({"platforms": platforms}, runtime()).watermark_text,
                )

    def test_publisher_tracks_clip_identity_at_external_boundaries(self) -> None:
        publisher = MagicMock()
        publisher.process_one_ready_item.return_value = True
        with patch("clippublisher.config.AppConfig.from_runtime", return_value=MagicMock()), \
             patch("clippublisher.runner.QueuePublisherRunner", return_value=publisher), \
             patch("common.seen_store.begin_publish") as begin, \
             patch("common.seen_store.confirm_publish") as confirm, \
             patch.object(clipper_pipeline, "update_clip_run"):
            clipper_pipeline._publish_clip(
                {"run_id": "run", "account_id": "sample", "slot_key": "instagram-000", "platforms": ["instagram"]},
                runtime(), Path("item"), "a" * 64,
            )
            callbacks = publisher.process_one_ready_item.call_args.kwargs
            callbacks["on_publish_started"]("clip-1")
            callbacks["on_publish_confirmed"]("clip-1")
        begin.assert_called_once_with("sample", "run", "a" * 64, "clip-1", str(Path("item")))
        confirm.assert_called_once_with("sample", "run", "a" * 64, "clip-1")


if __name__ == "__main__":
    unittest.main()
