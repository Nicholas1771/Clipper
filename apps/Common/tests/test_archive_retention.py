import json
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from cleanup_archive_media import cleanup


class ArchiveRetentionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.queue = Path(self.tmp.name)
        (self.queue / "Archive").mkdir()
        self.now = datetime(2026, 11, 27, tzinfo=timezone.utc)
        self.write_json(self.queue / "youtube_history.json", {
            "entries": [{"status": "published", "date": "2026-11-20"}],
        })

    def write_json(self, path, value):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(value), encoding="utf-8")

    def run_dir(self, name, timestamp="2026-10-01T12:00:00+00:00", status="success"):
        run = self.queue / "Archive" / name
        self.write_json(run / "publisher" / "publish_state.json", {
            "phase": "published", "status": status, "updated_at": timestamp,
            "published_at": {"instagram": timestamp},
        })
        for folder in ("source", "editor"):
            (run / folder).mkdir()
            (run / folder / "video.mp4").write_bytes(b"video")
        (run / "source" / "manifest.json").write_text("{}", encoding="utf-8")
        return run

    def clean(self, apply=False):
        return cleanup(self.queue, 5, ZoneInfo("UTC"), apply=apply, now=self.now)

    def test_only_old_unreferenced_success_media_is_removed(self):
        eligible = self.run_dir("old")
        recent = self.run_dir("recent", "2026-11-24T12:00:00+00:00")
        failed = self.run_dir("failed", status="partial")
        protected = self.run_dir("protected")
        self.write_json(self.queue / "youtube_plan.json", {
            "entries": [{"run_dir": "Archive/protected", "status": "pending"}],
        })
        self.assertEqual(self.clean(), (2, 10))
        self.assertTrue((eligible / "editor" / "video.mp4").exists())
        self.assertEqual(self.clean(apply=True), (2, 10))
        self.assertFalse((eligible / "editor" / "video.mp4").exists())
        self.assertTrue((eligible / "source" / "manifest.json").exists())
        self.assertTrue((eligible / "publisher" / "publish_state.json").exists())
        self.assertEqual(self.clean(apply=True), (0, 0))
        for run in (recent, failed, protected):
            self.assertTrue((run / "editor" / "video.mp4").exists())

    def test_replay_backlog_and_unknown_history_are_preserved(self):
        backlog = self.run_dir("backlog", "2026-10-15T12:00:00+00:00")
        self.write_json(self.queue / "youtube_history.json", {
            "entries": [{"status": "published", "date": "2026-10-10"}],
        })
        self.assertEqual(self.clean(apply=True), (0, 0))
        self.assertTrue((backlog / "source" / "video.mp4").exists())
        (self.queue / "youtube_history.json").unlink()
        with self.assertRaises(FileNotFoundError):
            self.clean(apply=True)
        self.assertTrue((backlog / "source" / "video.mp4").exists())

    def test_invalid_plan_and_unsafe_retention_fail_closed(self):
        old = self.run_dir("old")
        self.write_json(self.queue / "youtube_plan.json", {"entries": [{"run_dir": "../other"}]})
        with self.assertRaises(ValueError):
            self.clean(apply=True)
        with self.assertRaises(ValueError):
            cleanup(self.queue, 4, ZoneInfo("UTC"), apply=True, now=self.now)
        self.assertTrue((old / "editor" / "video.mp4").exists())

    def test_invalid_timestamp_or_state_retains_media(self):
        invalid = self.run_dir("invalid", "2026-10-01T12:00:00")
        (self.queue / "Archive" / "missing" / "editor").mkdir(parents=True)
        unknown = self.queue / "Archive" / "missing" / "editor" / "video.mp4"
        unknown.write_bytes(b"video")
        self.assertEqual(self.clean(apply=True), (0, 0))
        self.assertTrue((invalid / "editor" / "video.mp4").exists())
        self.assertTrue(unknown.exists())

    def test_hardlinked_media_is_not_removed(self):
        run = self.run_dir("old")
        media = run / "editor" / "video.mp4"
        alias = self.queue / "other-file"
        os.link(media, alias)
        self.assertEqual(self.clean(apply=True), (1, 5))
        self.assertTrue(media.exists())
        self.assertTrue(alias.exists())

    def test_exact_five_day_cutoff(self):
        self.write_json(self.queue / "youtube_history.json", {
            "entries": [{"status": "published", "date": "2026-11-25"}],
        })
        boundary = self.now - timedelta(days=5)
        old = self.run_dir("at-cutoff", boundary.isoformat())
        recent = self.run_dir("before-cutoff", (boundary + timedelta(seconds=1)).isoformat())
        self.assertEqual(self.clean(apply=True), (2, 10))
        self.assertFalse((old / "editor" / "video.mp4").exists())
        self.assertTrue((recent / "editor" / "video.mp4").exists())
