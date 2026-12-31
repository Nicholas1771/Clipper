import unittest
from pathlib import Path
from unittest import mock

from common.job import job
from common.platforms import INSTAGRAM, YOUTUBE, normalize_platforms, read_slot_platforms


class PlatformStateTests(unittest.TestCase):
    def test_normalize_requires_a_valid_assignment(self):
        self.assertEqual([INSTAGRAM, YOUTUBE], normalize_platforms(["youtube", "instagram"]))
        for value in (None, [], ["unknown"]):
            with self.subTest(value=value), self.assertRaises(ValueError):
                normalize_platforms(value)

    def test_slot_platforms_require_account_and_postgres_assignment(self):
        with self.assertRaisesRegex(ValueError, "No account is selected"):
            read_slot_platforms(Path("."))

        with job("test"), mock.patch("common.run_state_store.load_stage_state", return_value={}):
            with self.assertRaisesRegex(ValueError, "platform list"):
                read_slot_platforms(Path("."))

    def test_slot_platforms_use_postgres_scheduler_state(self):
        state = {"platforms": ["youtube"]}
        with job("test"), \
             mock.patch("common.run_state_store.load_stage_state", return_value=state) as load:
            self.assertEqual([YOUTUBE], read_slot_platforms(Path(".")))
        load.assert_called_once_with("test", "scheduler", "scheduler")


if __name__ == "__main__":
    unittest.main()
