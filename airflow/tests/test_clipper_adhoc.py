from __future__ import annotations

from datetime import date, datetime
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

AIRFLOW_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(AIRFLOW_ROOT))
import clipper_adhoc
from test_clipper_state import valid_config


class AdHocRunTests(unittest.TestCase):
    def test_creates_run_from_registered_account(self) -> None:
        account = {"status": "active", "config": valid_config()}
        with patch.object(clipper_adhoc, "get_account", return_value=account), \
             patch.object(clipper_adhoc, "create_ad_hoc_clip_run", return_value="sampleclips-adhoc-test") as create:
            result = clipper_adhoc.create_run("sampleclips", "samplecreator", "instagram")
        self.assertEqual("sampleclips-adhoc-test", result)
        kwargs = create.call_args.kwargs
        self.assertEqual("sampleclips", kwargs["account_id"])
        self.assertEqual("samplecreator", kwargs["creator_id"])
        self.assertEqual("Sample Creator", kwargs["creator_name"])
        self.assertEqual("instagram", kwargs["platform"])
        self.assertIsInstance(kwargs["local_date"], date)
        self.assertIsInstance(kwargs["slot_at"], datetime)
        self.assertTrue(kwargs["flow_name"])

    def test_multiple_creator_flows_require_a_name(self) -> None:
        config = valid_config()
        config["creators"].append({**config["creators"][0], "flow_name": "secondary"})
        account = {"status": "active", "config": config}
        with patch.object(clipper_adhoc, "get_account", return_value=account), \
             patch.object(clipper_adhoc, "create_ad_hoc_clip_run") as create:
            with self.assertRaisesRegex(ValueError, "multiple flows"):
                clipper_adhoc.create_run("sampleclips", "samplecreator", "instagram")
            clipper_adhoc.create_run("sampleclips", "samplecreator", "instagram", "secondary")
        self.assertEqual("secondary", create.call_args.kwargs["flow_name"])

    def test_requires_exactly_one_platform(self) -> None:
        account = {"status": "active", "config": valid_config()}
        with patch.object(clipper_adhoc, "get_account", return_value=account), \
             patch.object(clipper_adhoc, "create_ad_hoc_clip_run") as create:
            with self.assertRaisesRegex(ValueError, "exactly one platform"):
                clipper_adhoc.create_run("sampleclips", "samplecreator", "instagram,youtube")
        create.assert_not_called()

    def test_rejects_unconfigured_platform_before_recording_run(self) -> None:
        config = valid_config()
        config["creators"][0]["youtube_posts_per_day"] = 0
        with patch.object(clipper_adhoc, "get_account", return_value={"status": "active", "config": config}), \
             patch.object(clipper_adhoc, "create_ad_hoc_clip_run") as create:
            with self.assertRaisesRegex(ValueError, "not configured"):
                clipper_adhoc.create_run("sampleclips", "samplecreator", "youtube")
        create.assert_not_called()

    def test_rejects_unknown_inactive_and_inconsistent_accounts(self) -> None:
        config = valid_config()
        for account, message in (
            (None, "Unknown account"),
            ({"status": "disabled", "config": config}, "not active"),
            ({"status": "active", "config": {**config, "account_id": "other"}}, "does not match"),
        ):
            with self.subTest(message=message), \
                 patch.object(clipper_adhoc, "get_account", return_value=account), \
                 patch.object(clipper_adhoc, "create_ad_hoc_clip_run") as create:
                with self.assertRaisesRegex((ValueError, RuntimeError), message):
                    clipper_adhoc.create_run("sampleclips", "samplecreator", "instagram")
                create.assert_not_called()


if __name__ == "__main__":
    unittest.main()
