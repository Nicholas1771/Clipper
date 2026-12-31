from __future__ import annotations

from pathlib import Path
import sys
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import clipper_account_control as control
import clipper_state


class AccountControlTests(unittest.TestCase):
    def test_restart_stops_then_starts_selected_accounts(self):
        with patch.object(control, "selected_accounts", return_value=["one", "two"]), \
             patch.object(control, "set_accounts_paused", side_effect=[["one", "two"], ["one", "two"]]) as state:
            result = control.control_accounts("all", "restart")
        self.assertEqual(
            [{"account_id": "one", "event": "stopped"}, {"account_id": "two", "event": "stopped"},
             {"account_id": "one", "event": "started"}, {"account_id": "two", "event": "started"}],
            result["events"],
        )
        self.assertEqual((["one", "two"], True), state.call_args_list[0].args)
        self.assertEqual({"require_unpaused": True}, state.call_args_list[0].kwargs)
        self.assertEqual((["one", "two"], False), state.call_args_list[1].args)

    def test_stop_refuses_queued_or_running_work(self):
        connection = MagicMock()
        cursor = connection.cursor.return_value.__enter__.return_value
        cursor.fetchall.return_value = []
        cursor.fetchone.return_value = ("one", "publishing")
        with patch.object(clipper_state, "connect_state_db", return_value=connection):
            with self.assertRaisesRegex(RuntimeError, "publishing"):
                clipper_state.set_accounts_paused(["one", "two"], True)
        self.assertFalse(any(call.args[0].startswith("UPDATE") for call in cursor.execute.call_args_list))
        self.assertIs(connection.__exit__.call_args.args[0], RuntimeError)

    def test_restart_does_not_resume_a_previously_stopped_account(self):
        connection = MagicMock()
        cursor = connection.cursor.return_value.__enter__.return_value
        cursor.fetchall.return_value = [("one",)]
        with patch.object(clipper_state, "connect_state_db", return_value=connection):
            with self.assertRaisesRegex(RuntimeError, "already stopped"):
                clipper_state.set_accounts_paused(["one", "two"], True, require_unpaused=True)
        self.assertFalse(any(call.args[0].startswith("UPDATE") for call in cursor.execute.call_args_list))

    def test_paused_account_rejects_ad_hoc_clip(self):
        connection = MagicMock()
        cursor = connection.cursor.return_value.__enter__.return_value
        cursor.fetchone.return_value = ("paused",)
        from datetime import date, datetime, timezone
        import types

        extras = types.ModuleType("psycopg2.extras")
        extras.Json = lambda value: value
        psycopg = types.ModuleType("psycopg2")
        psycopg.extras = extras
        with patch.dict(sys.modules, {"psycopg2": psycopg, "psycopg2.extras": extras}), \
             patch.object(clipper_state, "connect_state_db", return_value=connection):
            with self.assertRaisesRegex(RuntimeError, "stopped"):
                clipper_state.create_ad_hoc_clip_run(
                    account_id="one", local_date=date(2026, 12, 28),
                    slot_at=datetime(2026, 12, 28, tzinfo=timezone.utc),
                    creator_id="creator", creator_name="Creator", platforms=["instagram"],
                )
        self.assertFalse(any(call.args[0].startswith("INSERT") for call in cursor.execute.call_args_list))


if __name__ == "__main__":
    unittest.main()
