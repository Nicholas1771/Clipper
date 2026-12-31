from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parents[2]
for path in (ROOT / "airflow", ROOT / "clipper-common" / "src", ROOT / "clipper-scheduler" / "src"):
    sys.path.insert(0, str(path))
import clipper_platform_scheduler as scheduler


class PlatformSchedulerTests(unittest.TestCase):
    def setUp(self):
        self.connection = MagicMock()
        self.cursor = self.connection.cursor.return_value.__enter__.return_value
        self.now = datetime(2026, 12, 28, 12, tzinfo=timezone.utc)
        release = patch.object(scheduler, "release_stale_runs")
        release.start()
        self.addCleanup(release.stop)
        runtime = patch.object(scheduler, "load_runtime",
                               return_value=SimpleNamespace(account_id="sample", account_name="Sample"))
        runtime.start()
        self.addCleanup(runtime.stop)

    def test_paused_account_never_dispatches(self):
        self.cursor.fetchone.return_value = ("paused",)
        with patch.object(scheduler, "connect_state_db", return_value=self.connection):
            self.assertEqual([], scheduler.dispatch_one("sample", "instagram", self.now))
        self.assertFalse(any(call.args[0].startswith("UPDATE") for call in self.cursor.execute.call_args_list))

    def test_active_other_creator_does_not_block_a_new_creator(self):
        self.cursor.fetchone.return_value = None
        self.cursor.fetchall.side_effect = [
            [("one", "youtube-000", "youtube-000", "source", "youtube")],
            [("sample-instagram-000", self.now)],
        ]
        self.cursor.rowcount = 1
        with patch.object(scheduler, "connect_state_db", return_value=self.connection):
            self.assertEqual(
                [{"run_id": "sample-instagram-000"}],
                scheduler.dispatch_one("sample", "instagram", self.now),
            )
        updates = [call.args[0] for call in self.cursor.execute.call_args_list if call.args[0].startswith("UPDATE")]
        self.assertEqual(2, len(updates))
        self.assertIn("stage='skipped'", updates[0])
        self.assertIn("execution_owner IS NULL", updates[0])
        self.assertIn("'pending','queued'", updates[0])

    def test_queued_same_platform_is_returned_for_recovery(self):
        self.cursor.fetchone.return_value = None
        self.cursor.fetchall.side_effect = [
            [("one", "sample-instagram-000", "instagram-000", "queued", "instagram")],
            [],
        ]
        with patch.object(scheduler, "connect_state_db", return_value=self.connection):
            self.assertEqual(
                [{"run_id": "sample-instagram-000"}],
                scheduler.dispatch_one("sample", "instagram", self.now),
            )

    def test_dispatches_only_one_matching_platform_slot(self):
        self.cursor.fetchone.return_value = None
        self.cursor.fetchall.side_effect = [[], [("sample-instagram-000", self.now)]]
        self.cursor.rowcount = 1
        with patch.object(scheduler, "connect_state_db", return_value=self.connection):
            result = scheduler.dispatch_one("sample", "instagram", self.now)
        self.assertEqual([{"run_id": "sample-instagram-000"}], result)
        selects = [call for call in self.cursor.execute.call_args_list if "slot_key LIKE" in call.args[0]]
        self.assertTrue(all(call.args[1][1] == "instagram-%" for call in selects))

    def test_dispatches_one_slot_per_unblocked_creator(self):
        self.cursor.fetchone.return_value = None
        self.cursor.fetchall.side_effect = [
            [],
            [
                ("one-000", self.now),
                ("two-000", self.now + timedelta(seconds=1)),
            ],
        ]
        self.cursor.rowcount = 1
        with patch.object(scheduler, "connect_state_db", return_value=self.connection):
            result = scheduler.dispatch_one("sample", "instagram", self.now)
        self.assertEqual([{"run_id": "one-000"}, {"run_id": "two-000"}], result)

    def test_other_platform_is_rejected(self):
        with patch.object(scheduler, "connect_state_db") as connect:
            with self.assertRaises(ValueError):
                scheduler.dispatch_one("sample", "shared", self.now)
        connect.assert_not_called()

    def test_generate_task_reuses_plan_without_dispatching(self):
        config = MagicMock(timezone_name="UTC")
        plan = {"account_id": "sample", "platform": "instagram", "day": "2026-12-28", "slots": []}
        with patch.object(scheduler, "selected_accounts", return_value=["sample"]), \
             patch.object(scheduler.AppConfig, "from_runtime", return_value=config), \
             patch.object(scheduler, "platform_workflows_active", return_value=True), \
             patch.object(scheduler, "existing_plan", return_value=plan), \
             patch.object(scheduler, "send_schedule_email") as email, \
             patch.object(scheduler, "build_platform_plan") as build, \
             patch.object(scheduler, "dispatch_one") as dispatch:
            result = scheduler.prepare_platform("sample", "instagram", self.now, dispatch=False)
        self.assertEqual(0, result["slot_count"])
        build.assert_not_called()
        dispatch.assert_not_called()
        email.assert_not_called()

    def test_plan_is_created_before_dispatch(self):
        config = MagicMock(timezone_name="UTC", youtube_selection_mode="shared")
        plan = {"account_id": "sample", "platform": "instagram", "day": "2026-12-28", "slots": []}
        with patch.object(scheduler, "selected_accounts", return_value=["sample"]), \
             patch.object(scheduler.AppConfig, "from_runtime", return_value=config), \
             patch.object(scheduler, "platform_workflows_active", return_value=True), \
             patch.object(scheduler, "existing_plan", return_value=None), \
             patch.object(scheduler, "send_schedule_email") as email, \
             patch.object(scheduler, "build_platform_plan", return_value=plan), \
             patch.object(scheduler, "persist_platform_plan", return_value=plan) as persist, \
             patch.object(scheduler, "dispatch_one", return_value=[{"run_id": "one"}]):
            self.assertEqual([{"run_id": "one"}], scheduler.prepare_platform("sample", "instagram", self.now, dispatch=True))
        persist.assert_called_once_with(plan)
        email.assert_called_once()

    def test_expired_replay_window_does_not_prepare_or_dispatch(self):
        config = MagicMock(timezone_name="UTC", youtube_selection_mode="instagram_top", youtube_end_hour=12)
        plan = {"account_id": "sample", "platform": "youtube", "day": "2026-12-28",
                "slots": [{"slot_at": self.now.isoformat()}]}
        with patch.object(scheduler, "selected_accounts", return_value=["sample"]), \
             patch.object(scheduler.AppConfig, "from_runtime", return_value=config), \
             patch.object(scheduler, "platform_workflows_active", return_value=True), \
             patch.object(scheduler, "existing_plan", return_value=plan), \
             patch.object(scheduler, "expire_unprepared_slots") as expire, \
             patch.object(scheduler, "dispatch_one") as dispatch:
            self.assertEqual([], scheduler.prepare_platform("sample", "youtube", self.now, dispatch=True))
        expire.assert_called_once_with("sample", "youtube", self.now)
        dispatch.assert_not_called()

    def test_inactive_platform_does_not_create_or_dispatch_a_plan(self):
        config = MagicMock(timezone_name="UTC")
        with patch.object(scheduler, "selected_accounts", return_value=["sample"]), \
             patch.object(scheduler.AppConfig, "from_runtime", return_value=config), \
             patch.object(scheduler, "platform_workflows_active", return_value=False), \
             patch.object(scheduler, "existing_plan") as existing, \
             patch.object(scheduler, "dispatch_one") as dispatch:
            result = scheduler.prepare_platform("sample", "instagram", self.now, dispatch=False)
            self.assertFalse(result["active"])
            self.assertEqual([], scheduler.prepare_platform("sample", "instagram", self.now, dispatch=True))
        existing.assert_not_called()
        dispatch.assert_not_called()


if __name__ == "__main__":
    unittest.main()
