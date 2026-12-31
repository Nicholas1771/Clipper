import unittest
from unittest.mock import MagicMock, patch

from common import seen_store


class SeenStoreTests(unittest.TestCase):
    def setUp(self):
        self.connection = MagicMock()
        self.cursor = self.connection.cursor.return_value.__enter__.return_value
        connect = patch.object(seen_store.db, "connect", return_value=self.connection)
        connect.start()
        self.addCleanup(connect.stop)

    def test_uncertain_publish_blocks_sourcing(self):
        self.cursor.fetchone.return_value = ("uncertain-run",)
        with self.assertRaisesRegex(RuntimeError, "uncertain"):
            seen_store.load_seen_ids("sample")
        self.cursor.fetchone.return_value = None
        self.cursor.fetchall.return_value = [("one",), ("two",)]
        self.assertEqual({"one", "two"}, seen_store.load_seen_ids("sample"))

    def test_confirm_requires_owner_and_matching_intent(self):
        self.cursor.rowcount = 0
        with self.assertRaisesRegex(RuntimeError, "intent"):
            seen_store.confirm_publish("sample", "run", "a" * 64, "clip")
        self.assertFalse(any("INSERT INTO" in call.args[0] for call in self.cursor.execute.call_args_list))
        with self.assertRaisesRegex(ValueError, "owner"):
            seen_store.confirm_publish("sample", "run", "invalid", "clip")

    def test_begin_persists_intent_only_after_owned_run_is_claimed(self):
        self.cursor.fetchone.side_effect = [None, None]
        self.cursor.rowcount = 0
        with self.assertRaisesRegex(RuntimeError, "owned"):
            seen_store.begin_publish("sample", "run", "a" * 64, "clip", "/queue/item")
        self.assertFalse(any("INSERT INTO" in call.args[0] for call in self.cursor.execute.call_args_list))

    def test_begin_refuses_uncertain_or_already_seen_clip(self):
        self.cursor.fetchone.side_effect = [("uncertain",)]
        with self.assertRaisesRegex(RuntimeError, "uncertain"):
            seen_store.begin_publish("sample", "run", "a" * 64, "clip", "/queue/item")
        self.cursor.fetchone.side_effect = [None, (1,)]
        with self.assertRaisesRegex(RuntimeError, "already been published"):
            seen_store.begin_publish("sample", "run", "a" * 64, "clip", "/queue/item")
        self.assertFalse(any("UPDATE clipper.clip_runs" in call.args[0] for call in self.cursor.execute.call_args_list))


if __name__ == "__main__":
    unittest.main()
