import unittest
from unittest.mock import MagicMock, patch

from common import run_store


class PublishGuardTests(unittest.TestCase):
    def setUp(self):
        self.connection = MagicMock()
        self.cursor = self.connection.cursor.return_value.__enter__.return_value
        connect = patch.object(run_store.db, "connect", return_value=self.connection)
        connect.start()
        self.addCleanup(connect.stop)

    def statements(self):
        return [call.args[0] for call in self.cursor.execute.call_args_list]

    def test_uncertain_publish_blocks_sourcing(self):
        self.cursor.fetchone.return_value = ("uncertain-run",)
        with self.assertRaisesRegex(RuntimeError, "uncertain"):
            run_store.used_clip_ids("sample")
        self.cursor.fetchone.return_value = None
        self.cursor.fetchall.return_value = [("one",), ("two",)]
        self.assertEqual({"one", "two"}, run_store.used_clip_ids("sample"))

    def test_confirm_requires_the_owned_publishing_run(self):
        self.cursor.rowcount = 0
        with self.assertRaisesRegex(RuntimeError, "confirmation"):
            run_store.confirm_publish("sample", "run", "a" * 64, "clip")
        with self.assertRaisesRegex(ValueError, "owner"):
            run_store.confirm_publish("sample", "run", "invalid", "clip")

    def test_begin_refuses_a_run_that_is_not_owned_and_ready(self):
        self.cursor.fetchone.side_effect = [None, None]
        self.cursor.rowcount = 0
        with self.assertRaisesRegex(RuntimeError, "owned"):
            run_store.begin_publish("sample", "run", "a" * 64, "clip", "/queue/item")

    def test_begin_refuses_uncertain_or_already_published_clip(self):
        self.cursor.fetchone.side_effect = [("uncertain",)]
        with self.assertRaisesRegex(RuntimeError, "uncertain"):
            run_store.begin_publish("sample", "run", "a" * 64, "clip", "/queue/item")
        self.cursor.fetchone.side_effect = [None, (1,)]
        with self.assertRaisesRegex(RuntimeError, "already been published"):
            run_store.begin_publish("sample", "run", "a" * 64, "clip", "/queue/item")
        self.assertFalse(any("UPDATE clipper.clip" in statement for statement in self.statements()))


if __name__ == "__main__":
    unittest.main()
