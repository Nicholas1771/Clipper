from __future__ import annotations

from dataclasses import replace
from datetime import datetime
from pathlib import Path
import random
import sys
import types
import unittest
from unittest.mock import MagicMock, PropertyMock, patch
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[2]
for path in (ROOT / "airflow", ROOT / "clipper-common" / "src", ROOT / "clipper-scheduler" / "src"):
    sys.path.insert(0, str(path))

import clipper_platform_plan
from clipper_platform_plan import build_platform_plan, persist_platform_plan
from clipscheduler.config import AppConfig
from common.creators import Creator


class PlatformPlanTests(unittest.TestCase):
    def setUp(self):
        self.zone = ZoneInfo("America/New_York")
        self.now = datetime(2026, 12, 28, 8, tzinfo=self.zone)
        self.config = AppConfig(
            queue_dir=Path("queue"),
            schedule_start_hour=10,
            schedule_end_hour=22,
            instagram_posts_per_day=3,
            youtube_posts_per_day=2.0,
            youtube_start_hour=8,
            youtube_end_hour=10,
            min_gap_minutes=10,
            timezone_name="America/New_York",
            creators=(
                Creator(
                    "first", 2, 1.0, {"STREAMER_NAME": "First"},
                    instagram_start_hour=10, instagram_end_hour=22,
                    youtube_start_hour=8, youtube_end_hour=10,
                    min_gap_minutes=10,
                ),
                Creator(
                    "second", 1, 1.0, {"STREAMER_NAME": "Second"},
                    instagram_start_hour=10, instagram_end_hour=22,
                    youtube_start_hour=8, youtube_end_hour=10,
                    min_gap_minutes=10,
                ),
            ),
        )

    def test_platforms_have_independent_windows_counts_and_ids(self):
        ig = build_platform_plan("sample", "instagram", self.config, self.now, rng=random.Random(3))
        yt = build_platform_plan("sample", "youtube", self.config, self.now, rng=random.Random(3))
        self.assertEqual(3, len(ig["slots"]))
        self.assertEqual(2, len(yt["slots"]))
        self.assertTrue(all(slot["platform"] == "instagram" for slot in ig["slots"]))
        self.assertTrue(all(slot["platform"] == "youtube" for slot in yt["slots"]))
        self.assertTrue(all(10 <= datetime.fromisoformat(slot["slot_at"]).hour < 22 for slot in ig["slots"]))
        self.assertTrue(all(8 <= datetime.fromisoformat(slot["slot_at"]).hour < 10 for slot in yt["slots"]))
        self.assertTrue(set(slot["run_id"] for slot in ig["slots"]).isdisjoint(slot["run_id"] for slot in yt["slots"]))
        self.assertCountEqual(["first", "first", "second"], [slot["creator_id"] for slot in ig["slots"]])
        self.assertCountEqual(["first", "second"], [slot["creator_id"] for slot in yt["slots"]])

    def test_replay_plan_is_youtube_only_and_has_replay_kind(self):
        config = replace(
            self.config, youtube_selection_mode="instagram_top", youtube_posts_per_day=1.5,
            creators=tuple(
                replace(creator, youtube_source_mode="instagram_top")
                for creator in self.config.creators
            ),
        )
        plan = build_platform_plan("sample", "youtube", config, self.now, rng=random.Random(1))
        self.assertIn(len(plan["slots"]), (1, 2))
        self.assertTrue(all(slot["kind"] == "youtube_replay" for slot in plan["slots"]))
        self.assertTrue(all(slot["platform"] == "youtube" for slot in plan["slots"]))
        self.assertTrue(all(slot["creator_id"] in {"first", "second"} for slot in plan["slots"]))

    def test_each_flow_uses_its_own_window(self):
        config = replace(
            self.config,
            creators=(
                replace(self.config.creators[0], instagram_start_hour=9, instagram_end_hour=12),
                replace(self.config.creators[1], instagram_start_hour=14, instagram_end_hour=22),
            ),
        )
        plan = build_platform_plan("sample", "instagram", config, self.now, rng=random.Random(7))
        for slot in plan["slots"]:
            hour = datetime.fromisoformat(slot["slot_at"]).hour
            self.assertTrue(9 <= hour < 12 if slot["creator_id"] == "first" else 14 <= hour < 22)

    def test_same_creator_can_have_multiple_named_flows(self):
        config = replace(
            self.config,
            creators=(
                replace(self.config.creators[0], flow_name="primary-flow"),
                replace(self.config.creators[0], flow_name="secondary-flow"),
            ),
        )
        plan = build_platform_plan("sample", "instagram", config, self.now, rng=random.Random(9))
        self.assertCountEqual(
            ["primary-flow", "primary-flow", "secondary-flow", "secondary-flow"],
            [slot["flow_name"] for slot in plan["slots"]],
        )

    def test_rejects_bad_inputs(self):
        for account, platform, now in (
            ("../bad", "instagram", self.now),
            ("sample", "both", self.now),
            ("sample", "instagram", self.now.replace(tzinfo=None)),
        ):
            with self.subTest(account=account, platform=platform, now=now):
                with self.assertRaises(ValueError):
                    build_platform_plan(account, platform, self.config, now)

    def test_persistence_creates_only_selected_platform_runs(self):
        plan = build_platform_plan("sample", "youtube", self.config, self.now, rng=random.Random(3))
        connection = MagicMock()
        cursor = connection.cursor.return_value.__enter__.return_value
        cursor.fetchone.return_value = None
        cursor.rowcount = 1
        extras = types.ModuleType("psycopg2.extras")
        extras.Json = lambda value: value
        psycopg = types.ModuleType("psycopg2")
        psycopg.extras = extras
        with patch.dict(sys.modules, {"psycopg2": psycopg, "psycopg2.extras": extras}), \
             patch.object(clipper_platform_plan, "connect_state_db", return_value=connection), \
             patch.object(clipper_platform_plan, "load_platform_plan", return_value=None), \
             patch.object(clipper_platform_plan, "write_platform_plan") as write:
            self.assertEqual(plan, persist_platform_plan(plan))
        write.assert_called_once()
        inserts = [call for call in cursor.execute.call_args_list if call.args[0].startswith("INSERT INTO clipper.clip ")]
        self.assertEqual(2, len(inserts))
        self.assertTrue(all(call.args[1][6] == "youtube" for call in inserts))

    def test_persistence_rejects_conflicting_existing_run(self):
        plan = build_platform_plan("sample", "youtube", self.config, self.now, rng=random.Random(3))
        connection = MagicMock()
        cursor = connection.cursor.return_value.__enter__.return_value
        cursor.fetchone.return_value = None
        cursor.fetchone.side_effect = [None, ("other-account",)]
        type(cursor).rowcount = PropertyMock(return_value=0)
        extras = types.ModuleType("psycopg2.extras")
        extras.Json = lambda value: value
        psycopg = types.ModuleType("psycopg2")
        psycopg.extras = extras
        with patch.dict(sys.modules, {"psycopg2": psycopg, "psycopg2.extras": extras}), \
             patch.object(clipper_platform_plan, "connect_state_db", return_value=connection), \
             patch.object(clipper_platform_plan, "load_platform_plan", return_value=None), \
             patch.object(clipper_platform_plan, "write_platform_plan"):
            with self.assertRaisesRegex(RuntimeError, "conflicts"):
                persist_platform_plan(plan)
        self.assertIs(connection.__exit__.call_args.args[0], RuntimeError)

    def test_concurrent_generation_keeps_first_persisted_plan(self):
        requested = build_platform_plan("sample", "instagram", self.config, self.now, rng=random.Random(3))
        existing = build_platform_plan("sample", "instagram", self.config, self.now, rng=random.Random(4))
        connection = MagicMock()
        cursor = connection.cursor.return_value.__enter__.return_value
        cursor.fetchone.return_value = None
        extras = types.ModuleType("psycopg2.extras")
        extras.Json = lambda value: value
        psycopg = types.ModuleType("psycopg2")
        psycopg.extras = extras
        with patch.dict(sys.modules, {"psycopg2": psycopg, "psycopg2.extras": extras}), \
             patch.object(clipper_platform_plan, "connect_state_db", return_value=connection), \
             patch.object(clipper_platform_plan, "load_platform_plan", return_value=existing):
            self.assertEqual(existing, persist_platform_plan(requested))
        self.assertFalse(any(call.args[0].startswith("INSERT INTO clipper.clip ")
                             for call in cursor.execute.call_args_list))

    def test_rejects_multi_platform_slot_before_opening_database(self):
        plan = build_platform_plan("sample", "instagram", self.config, self.now, rng=random.Random(3))
        plan["slots"][0]["platform"] = "youtube"
        with patch.object(clipper_platform_plan, "connect_state_db") as connect:
            with self.assertRaisesRegex(ValueError, "exactly one platform"):
                persist_platform_plan(plan)
        connect.assert_not_called()


if __name__ == "__main__":
    unittest.main()
