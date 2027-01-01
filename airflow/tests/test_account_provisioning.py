from __future__ import annotations

import importlib.util
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

AIRFLOW_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(AIRFLOW_ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))
spec = importlib.util.spec_from_file_location(
    "clipper_apply_account_configs",
    AIRFLOW_ROOT / "apply_account_configs.py",
)
if spec is None or spec.loader is None:
    raise RuntimeError("Could not load the account provisioning helper.")
provision = importlib.util.module_from_spec(spec)
spec.loader.exec_module(provision)

from test_clipper_state import valid_config


class AccountProvisioningTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.repo_root = Path(self.temporary.name)
        overlay = self.repo_root / "clipper-editor" / "overlays" / "kick" / "sample.png"
        overlay.parent.mkdir(parents=True)
        overlay.write_bytes(b"test asset")
        self.statuses: list[str] = []
        self.patches = [
            patch.object(provision, "REPO_ROOT", self.repo_root),
            patch.object(
                provision,
                "_set_status",
                side_effect=lambda account_id, status: self.statuses.append(status),
            ),
        ]
        for item in self.patches:
            item.start()

    def tearDown(self) -> None:
        for item in reversed(self.patches):
            item.stop()
        self.temporary.cleanup()

    def test_provisioned_account_is_activated_without_starting_a_service(self) -> None:
        with patch.object(provision, "_preflight_account") as preflight, \
             patch.object(provision.subprocess, "run") as process:
            provision._apply_one(valid_config())
        preflight.assert_called_once_with("sampleclips")
        process.assert_not_called()
        self.assertEqual(self.statuses, ["deploying", "active"])

    def test_missing_account_asset_marks_the_account_failed(self) -> None:
        config = {**valid_config(), "instagram_cover_image": "missing.jpg"}
        with patch.object(provision, "_preflight_account") as preflight:
            with self.assertRaisesRegex(RuntimeError, "instagram_cover_image"):
                provision._apply_one(config)
        preflight.assert_not_called()
        self.assertEqual(self.statuses, ["deploying", "failed"])

    def test_dashboard_flow_assets_are_validated_without_branding(self) -> None:
        assets = self.repo_root / "dashboard-assets"
        caption = assets / "caption.txt"
        cover = assets / "cover.jpg"
        assets.mkdir()
        caption.write_text("Caption")
        cover.write_bytes(b"jpeg")
        config = valid_config()
        config["creators"][0]["kick_branding_path"] = None
        config["creators"][0]["instagram_caption_file"] = str(caption)
        config["creators"][0]["instagram_cover_image"] = str(cover)
        with patch.object(provision, "DASHBOARD_ASSET_ROOT", assets):
            provision._verify_assets(config)
        cover.unlink()
        with patch.object(provision, "DASHBOARD_ASSET_ROOT", assets), \
             self.assertRaisesRegex(RuntimeError, "instagram_cover_image"):
            provision._verify_assets(config)

    def test_pending_config_query_can_be_limited_to_one_account(self) -> None:
        with patch.object(provision, "_psql_as_airflow", return_value="[]") as query:
            self.assertEqual([], provision._get_pending_configs("sampleclips"))

        statement = query.call_args.args[0]
        self.assertIn("a.account_id = 'sampleclips'", statement)
        self.assertIn("a.status IN ('pending', 'deploying')", statement)

    def test_pending_config_query_rejects_invalid_account_selector(self) -> None:
        with patch.object(provision, "_psql_as_airflow") as query:
            with self.assertRaisesRegex(ValueError, "Invalid account identifier"):
                provision._get_pending_configs("sample/clips")
        query.assert_not_called()


if __name__ == "__main__":
    unittest.main()
