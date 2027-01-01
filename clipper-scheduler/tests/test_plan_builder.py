from __future__ import annotations

from datetime import datetime
from dataclasses import replace
from pathlib import Path
import random
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from zoneinfo import ZoneInfo

from clipscheduler.config import AppConfig
from clipscheduler.runner import ClipSchedulerRunner
from common.creators import Creator
from common.runtime import build_runtime


class PlanBuilderTests(unittest.TestCase):
    def setUp(self):
        self.config = AppConfig(
            queue_dir=Path("queue"),
            schedule_start_hour=9,
            schedule_end_hour=17,
            instagram_posts_per_day=2,
            youtube_posts_per_day=1.0,
            min_gap_minutes=60,
            timezone_name="UTC",
            creators=(Creator("alpha", 2, 1.0, {"STREAMER_NAME": "Alpha"}),),
        )
        self.now = datetime(2026, 12, 28, 8, tzinfo=ZoneInfo("UTC"))

    def test_builds_creator_assigned_slots_with_minimum_spacing(self):
        plan = ClipSchedulerRunner(self.config, rng=random.Random(3)).build_day_plan(self.now)

        self.assertEqual(2, len(plan.slots))
        self.assertEqual(["alpha", "alpha"], plan.creators)
        self.assertEqual(["Alpha", "Alpha"], plan.creator_names)
        self.assertTrue(all(plan.platforms_for(index) for index in range(len(plan.slots))))
        self.assertGreaterEqual((plan.slots[1] - plan.slots[0]).total_seconds(), 3600)

    def test_minimum_quota_is_preserved_inside_the_remaining_window(self):
        creator = replace(
            self.config.creators[0],
            instagram_posts_per_day=6,
            instagram_min_posts_per_day=3,
        )
        config = replace(self.config, creators=(creator,), instagram_posts_per_day=6)
        plan = ClipSchedulerRunner(config, rng=random.Random(4)).build_day_plan(
            datetime(2026, 12, 28, 14, 0, tzinfo=ZoneInfo("UTC")),
        )
        self.assertGreaterEqual(len(plan.slots), 3)

    def test_replay_slots_use_the_youtube_window(self):
        config = replace(
            self.config,
            youtube_selection_mode="instagram_top",
            youtube_posts_per_day=1.5,
            youtube_start_hour=10,
            youtube_end_hour=12,
        )
        plan = ClipSchedulerRunner(config, rng=random.Random(1)).build_day_plan(self.now)

        self.assertIn(len(plan.youtube_slots), (1, 2))
        self.assertTrue(all(10 <= slot.hour < 12 for slot in plan.youtube_slots))

    def test_plan_from_database_account_uses_its_windows_and_creator_quotas(self):
        creator = {
            "streamer_hashtag": "x", "source_hashtags": ["x"], "lookback_hours": 48, "minimum_view_count": 0,
            "require_source_kick_branding": False, "keyword_filter": None, "download_video_files": False,
            "authorized_download_profiles": [], "kick_branding_path": None,
        }
        runtime = build_runtime(
            {
                "account_id": "sample", "instagram_account_name": "Sample", "youtube_account_name": "Sample",
                "source_youtube_from_instagram_ranked": True, "timezone": "UTC", "queue_dir": None,
                "instagram_start_hour": 9, "instagram_end_hour": 17, "youtube_start_hour": 12,
                "youtube_end_hour": 14, "min_gap_minutes": 30,
                "creators": [
                    {**creator, "creator_id": "alpha", "streamer_name": "Alpha",
                     "instagram_posts_per_day": 2, "youtube_posts_per_day": 0.5},
                    {**creator, "creator_id": "beta", "streamer_name": "Beta",
                     "instagram_posts_per_day": 1, "youtube_posts_per_day": 0.5},
                ],
            },
            settings={},
            secrets={},
        )

        plan = ClipSchedulerRunner(AppConfig.from_runtime(runtime), rng=random.Random(2)).build_day_plan(self.now)

        self.assertEqual(["alpha", "alpha", "beta"], sorted(plan.creators))
        self.assertTrue(all(plan.platforms_for(index) == ["instagram"] for index in range(3)))
        self.assertTrue(all(9 <= slot.hour < 17 for slot in plan.slots))
        self.assertEqual(1, len(plan.youtube_slots))
        self.assertTrue(12 <= plan.youtube_slots[0].hour < 14)

    def test_replay_dispatch_rejects_mismatched_scheduler_and_publisher_quotas(self):
        config = replace(self.config, youtube_selection_mode="instagram_top", youtube_posts_per_day=0.9)
        publisher = SimpleNamespace(
            queue_dir=config.queue_dir, youtube_selection_mode="instagram_top", youtube_posts_per_day=0,
        )
        with patch("clippublisher.youtube_replay.YouTubeReplay") as replay:
            with self.assertRaisesRegex(ValueError, "selection settings do not match"):
                ClipSchedulerRunner(config)._prepare_youtube_selection(self.now, publisher)
        replay.assert_not_called()

    def test_replay_dispatch_checks_saved_slots_after_preparation(self):
        config = replace(self.config, youtube_selection_mode="instagram_top", youtube_posts_per_day=0.9)
        publisher = SimpleNamespace(
            queue_dir=config.queue_dir, youtube_selection_mode="instagram_top", youtube_posts_per_day=0.9,
        )
        slots = [self.now]
        with patch("clippublisher.youtube_replay.YouTubeReplay") as replay:
            replay.return_value.prepare.return_value = True
            self.assertTrue(ClipSchedulerRunner(config)._prepare_youtube_selection(self.now, publisher))
            replay.return_value.prepare.assert_called_once_with(self.now)


if __name__ == "__main__":
    unittest.main()
