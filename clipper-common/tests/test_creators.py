from dataclasses import dataclass, field
from pathlib import Path
import unittest
from unittest.mock import patch

from common.creators import config_for_run, creators_from_config
from common.job import job


@dataclass(frozen=True)
class Config:
    streamer_name: str = "Base"
    source_hashtag: str = ""
    lookback_hours: int = 0
    download_video_files: bool = False
    authorized_download_profiles: list = field(default_factory=list)
    overlay_image_path: Path | None = Path("inherited.png")
    creators: tuple = ()


class CreatorConfigTests(unittest.TestCase):
    def creator(self, **settings):
        (creator,) = creators_from_config([{
            "id": "one", "instagram_posts_per_day": 3, "youtube_posts_per_day": 1,
            "settings": {"STREAMER_NAME": "One", **settings},
        }])
        return creator

    def apply(self, creator, creator_id="one"):
        runs = {"run": {"run_id": "r", "creator_id": creator_id}}
        with job("sample"), patch("common.run_store.folder_runs", return_value=runs):
            return config_for_run(Config(creators=(creator,)), Path("queue") / "run")

    def test_run_creator_settings_are_applied_with_the_field_types_of_the_config(self):
        result = self.apply(self.creator(
            SOURCE_HASHTAG="#one", LOOKBACK_HOURS="48", DOWNLOAD_VIDEO_FILES="true",
            AUTHORIZED_DOWNLOAD_PROFILES="a, b", OVERLAY_IMAGE_PATH="clipper-editor/overlays/kick/one.png",
        ))
        self.assertEqual(("One", "one", 48, True, ["a", "b"]), (
            result.streamer_name, result.source_hashtag, result.lookback_hours,
            result.download_video_files, result.authorized_download_profiles,
        ))
        self.assertEqual(("clipper-editor", "overlays", "kick", "one.png"), result.overlay_image_path.parts[-4:])
        self.assertTrue(result.overlay_image_path.is_absolute())

    def test_creator_without_branding_does_not_inherit_an_overlay(self):
        self.assertIsNone(self.apply(self.creator()).overlay_image_path)

    def test_run_of_an_unconfigured_creator_is_rejected(self):
        with self.assertRaisesRegex(RuntimeError, "no configured creator"):
            self.apply(self.creator(), creator_id="removed")


if __name__ == "__main__":
    unittest.main()
