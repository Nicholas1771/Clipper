from __future__ import annotations

import base64
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from clipper_pipeline_setup import (
    account_config_for_run,
    account_platform_dag_ids,
    install_overlay_upload,
    prepare_overlay_upload,
    publish_clip_dag_id,
    scheduler_dag_id,
)


class PipelineDagIdTests(unittest.TestCase):
    def test_platform_dag_ids_use_requested_names(self) -> None:
        self.assertEqual("clipper_scheduler_sample_instagram", scheduler_dag_id("sample", "instagram"))
        self.assertEqual("clipper_publish_clip_sample_instagram", publish_clip_dag_id("sample", "instagram"))
        self.assertEqual(
            (
                "clipper_publish_clip_sample_instagram",
                "clipper_publish_clip_sample_youtube",
                "clipper_prepare_youtube_sample",
            ),
            account_platform_dag_ids("sample"),
        )

    def test_invalid_account_or_platform_is_rejected(self) -> None:
        with self.assertRaises(ValueError):
            scheduler_dag_id("../sample", "instagram")
        with self.assertRaises(ValueError):
            publish_clip_dag_id("sample", "tiktok")


class PipelineConfigInputTests(unittest.TestCase):
    def test_accepts_complete_config_from_dag_run_conf(self) -> None:
        config = {"account_id": "sample"}
        self.assertIs(
            config,
            account_config_for_run(
                {"account_config": config},
                {"account_config": {}},
                lambda _: self.fail("A supplied configuration must not query PostgreSQL."),
            ),
        )

    def test_loads_existing_configuration_from_postgres_by_account_id(self) -> None:
        config = {"account_id": "sample"}
        for status in ("active", "paused"):
            account = {"status": status, "config": config}
            with self.subTest(status=status):
                self.assertIs(
                    config,
                    account_config_for_run(
                        {},
                        {"account_config": {}, "account_id": "SAMPLE"},
                        lambda account_id: account if account_id == "sample" else None,
                    ),
                )

    def test_missing_and_unavailable_configurations_fail_with_actionable_errors(self) -> None:
        with self.assertRaisesRegex(ValueError, "Provide a complete account_config"):
            account_config_for_run({}, {"account_config": {}, "account_id": ""}, lambda _: None)
        with self.assertRaisesRegex(ValueError, "not registered in PostgreSQL"):
            account_config_for_run({}, {"account_config": {}, "account_id": "sample"}, lambda _: None)
        with self.assertRaisesRegex(ValueError, "not in a deployable state"):
            account_config_for_run(
                {},
                {"account_config": {}, "account_id": "sample"},
                lambda _: {"status": "disabled", "config": {}},
            )


class OverlayUploadTests(unittest.TestCase):
    PNG_BYTES = b"\x89PNG\r\n\x1a\n" + b"test-image"

    def account_config(self) -> dict[str, object]:
        return {
            "account_id": "sample",
            "creators": [
                {"creator_id": "creator", "kick_branding_path": "clipper-editor/overlays/kick/original.png"},
            ],
        }

    def test_prepares_uploaded_png_and_installs_managed_asset(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            upload_root = root / "uploads"
            repo_root = root / "repo"
            assets_root = repo_root / "clipper-editor" / "overlays" / "kick"
            assets_root.mkdir(parents=True)
            config = self.account_config()
            config["overlay_images"] = {
                "creator":                 "data:image/png;base64," + base64.b64encode(self.PNG_BYTES).decode()
            }

            prepared, upload_id = prepare_overlay_upload(config, upload_root)

            self.assertIsNotNone(upload_id)
            self.assertNotIn("overlay_images", prepared)
            creator = prepared["creators"][0]
            self.assertEqual(
                "clipper-editor/overlays/kick/accounts/sample/creator.png",
                creator["kick_branding_path"],
            )
            target = upload_root / upload_id / "creator.png"
            self.assertEqual(self.PNG_BYTES, target.read_bytes())

            with patch("clipper_pipeline_setup.os.chown", create=True):
                install_overlay_upload(prepared, upload_id, upload_root, repo_root)
            installed = assets_root / "accounts" / "sample" / "creator.png"
            self.assertEqual(self.PNG_BYTES, installed.read_bytes())

            updated_bytes = b"\x89PNG\r\n\x1a\nupdated-image"
            updated_config = self.account_config()
            updated_config["overlay_images"] = {
                "creator": base64.b64encode(updated_bytes).decode()
            }
            prepared, retry_upload_id = prepare_overlay_upload(updated_config, upload_root)
            with patch("clipper_pipeline_setup.os.chown", create=True):
                install_overlay_upload(prepared, retry_upload_id, upload_root, repo_root)
            self.assertEqual(updated_bytes, installed.read_bytes())

    def test_rejects_bad_image_data_and_unknown_creator(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            upload_root = Path(temporary) / "uploads"
            config = self.account_config()
            config["overlay_images"] = {"creator": "not-base64"}
            with self.assertRaisesRegex(ValueError, "valid base64"):
                prepare_overlay_upload(config, upload_root)
            self.assertEqual([], list(upload_root.iterdir()))

            config["overlay_images"] = {
                "creator": base64.b64encode(b"not an image").decode()
            }
            with self.assertRaisesRegex(ValueError, "PNG or JPEG"):
                prepare_overlay_upload(config, upload_root)

            config["overlay_images"] = {"missing": base64.b64encode(self.PNG_BYTES).decode()}
            with self.assertRaisesRegex(ValueError, "IDs present in creators"):
                prepare_overlay_upload(config, upload_root)

    def test_rejects_image_larger_than_limit(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            config = self.account_config()
            config["overlay_images"] = {
                "creator": base64.b64encode(
                    b"\x89PNG\r\n\x1a\n" + b"x" * (4 * 1024 * 1024)
                ).decode()
            }
            with self.assertRaisesRegex(ValueError, "no larger than 4 MiB"):
                prepare_overlay_upload(config, Path(temporary) / "uploads")


if __name__ == "__main__":
    unittest.main()
