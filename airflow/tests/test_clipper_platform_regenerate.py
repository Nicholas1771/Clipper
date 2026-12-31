from datetime import datetime, timedelta, timezone
from pathlib import Path
import sys
import types
import unittest
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parents[2]
for path in (ROOT / "airflow", ROOT / "clipper-common" / "src", ROOT / "clipper-scheduler" / "src"):
    sys.path.insert(0, str(path))
import clipper_platform_regenerate as regen


class PlatformRegenerationTests(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 12, 28, 12, tzinfo=timezone.utc)
        self.connection = MagicMock()
        self.cursor = self.connection.cursor.return_value.__enter__.return_value
        self.cursor.rowcount = 1
        self.plan = {
            "account_id": "sample", "platform": "instagram", "day": "2026-12-28",
            "slots": [
                {"slot_key": "instagram-000", "creator_id": "one", "slot_at": self.now.isoformat()},
                {"slot_key": "instagram-001", "creator_id": "two", "slot_at": self.now.isoformat()},
            ],
        }
        self.cursor.fetchone.return_value = None
        self.cursor.fetchall.return_value = [
            ("instagram-000", self.now, "publish_uncertain", "clip"),
            ("instagram-001", self.now + timedelta(hours=1), "pending", "clip"),
        ]
        extras = types.ModuleType("psycopg2.extras")
        extras.Json = lambda value: value
        psycopg = types.ModuleType("psycopg2")
        psycopg.extras = extras
        self.modules = {"psycopg2": psycopg, "psycopg2.extras": extras}

    def test_only_pending_slot_of_selected_platform_is_moved(self):
        when = self.now + timedelta(hours=2)
        with patch.dict(sys.modules, self.modules), \
             patch.object(regen, "selected_accounts", return_value=["sample"]), \
             patch.object(regen, "account_configs", return_value={"sample": MagicMock(timezone_name="UTC")}), \
             patch.object(regen, "connect_state_db", return_value=self.connection), \
             patch.object(regen, "load_platform_plan", return_value=self.plan), \
             patch.object(regen, "write_platform_plan") as write, \
             patch.object(regen, "new_slots", return_value=[when]):
            result = regen.regenerate_platform("sample", "instagram", self.now)
        self.assertEqual([when.isoformat()], result[0]["slots"])
        updates = [call for call in self.cursor.execute.call_args_list if "UPDATE clipper.clip" in call.args[0]]
        self.assertEqual(1, len(updates))
        self.assertEqual("instagram-001", updates[0].args[1][3])
        plan_update = write.call_args.args[1]
        self.assertEqual("one", plan_update["slots"][0]["creator_id"])
        self.assertEqual("two", plan_update["slots"][1]["creator_id"])
        self.assertEqual(when.isoformat(), plan_update["slots"][1]["slot_at"])

    def test_pending_replay_is_never_moved(self):
        self.plan["platform"] = "youtube"
        self.plan["slots"] = [{"slot_key": "youtube-000"}]
        self.cursor.fetchall.return_value = [("youtube-000", self.now, "pending", "youtube_replay")]
        with patch.dict(sys.modules, self.modules), \
             patch.object(regen, "selected_accounts", return_value=["sample"]), \
             patch.object(regen, "account_configs", return_value={"sample": MagicMock()}), \
             patch.object(regen, "replace", return_value=MagicMock(timezone_name="UTC")), \
             patch.object(regen, "connect_state_db", return_value=self.connection), \
             patch.object(regen, "load_platform_plan", return_value=self.plan):
            with self.assertRaisesRegex(RuntimeError, "replay slots"):
                regen.regenerate_platform("sample", "youtube", self.now)
        self.assertFalse(any("UPDATE clipper.clip" in call.args[0] for call in self.cursor.execute.call_args_list))


if __name__ == "__main__":
    unittest.main()
