from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from zoneinfo import ZoneInfo

import clipper_queue_cleanup as cleanup

UTC = ZoneInfo("UTC")


class QueueCleanupTests(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.queue = Path(self.tmp.name)
        (self.queue / "Archive").mkdir()
        self.now = datetime(2026, 1, 15, tzinfo=timezone.utc)
        self.history = {"entries": [{"status": "published", "date": "2026-01-12"}]}

    def media(self, name, relative="editor/render.mp4", parent="Archive"):
        path = self.queue / parent / name / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"media")
        return path

    def state(self, account, run, stage):
        timestamp = "2026-01-14T00:00:00+00:00" if run == "recent" else "2026-01-01T00:00:00+00:00"
        return {"status": "success", "phase": "published", "published_at": {"instagram": timestamp}}

    def remove_videos(self):
        return cleanup.remove_published_videos(self.queue, "sample", UTC, now=self.now, keep_days=5)

    def test_removes_only_old_successful_unprotected_videos(self):
        old = self.media("old")
        protected = self.media("protected")
        recent = self.media("recent")
        plan = {"entries": [{"run_dir": "Archive/protected"}]}
        with patch.object(cleanup, "_read_replay_state", return_value=(plan, self.history)), \
             patch.object(cleanup, "load_stage_state", side_effect=self.state):
            self.assertEqual((1, 5), self.remove_videos())
        self.assertFalse(old.exists())
        self.assertTrue(protected.exists())
        self.assertTrue(recent.exists())

    def test_preserves_video_when_replay_plan_changes_before_deletion(self):
        media = self.media("old")
        states = [(None, self.history), ({"entries": [{"run_dir": "Archive/old"}]}, self.history)]
        with patch.object(cleanup, "_read_replay_state", side_effect=states), \
             patch.object(cleanup, "load_stage_state", side_effect=self.state):
            self.assertEqual((0, 0), self.remove_videos())
        self.assertTrue(media.exists())

    def test_invalid_or_missing_replay_state_never_removes_videos(self):
        media = self.media("old")
        for state in ((None, {"entries": []}), ([], self.history), ({"entries": [{"run_dir": "../old"}]}, self.history),
                      ({"entries": [{"run_dir": ""}]}, self.history)):
            with self.subTest(state=state), patch.object(cleanup, "_read_replay_state", return_value=state):
                with self.assertRaises(RuntimeError):
                    self.remove_videos()
            self.assertTrue(media.exists())

    def test_removes_only_images_of_old_published_runs(self):
        old = self.media("old", "ai/reference_frame_1.jpg")
        summary = self.media("old", "ai/summary.txt")
        video = self.media("old")
        recent = self.media("recent", "ai/reference_frame_1.jpg")
        with patch.object(cleanup, "load_stage_state", side_effect=self.state):
            self.assertEqual((1, 5), cleanup.remove_frame_images(self.queue, "sample", now=self.now, keep_days=7))
        self.assertFalse(old.exists())
        self.assertTrue(summary.exists() and video.exists() and recent.exists())

    def test_removes_only_old_unfinished_runs(self):
        names = ("20260101_000000_failed", "20260101_000000_uncertain", "20260101_000000_published",
                 "20260114_000000_recent", "source")
        for name in names:
            self.media(name, "source/clip.mp4", parent=".")
        claimed = self.media("20260101_000000_claimed", "source/clip.mp4", parent="processing")

        def state(account, run, stage):
            return {"phase": "published"} if run.endswith("published") else {}

        with patch.object(cleanup, "_unresolved_runs", return_value={"20260101_000000_uncertain"}), \
             patch.object(cleanup, "load_stage_state", side_effect=state):
            self.assertEqual(
                (2, 10),
                cleanup.remove_unfinished_runs(self.queue, "sample", UTC, now=self.now, keep_days=7),
            )
        self.assertFalse((self.queue / names[0]).exists() or claimed.exists())
        self.assertTrue(all((self.queue / name).exists() for name in names[1:]))


if __name__ == "__main__":
    unittest.main()
