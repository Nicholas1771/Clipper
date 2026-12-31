from dataclasses import dataclass, field
from pathlib import Path
import unittest
from unittest.mock import patch

from common.creators import config_for_run, creator_payload, creators_from_config
from common.job import job


@dataclass(frozen=True)
class Config:
    streamer_name: str = "Base"
    source_hashtag: str = ""
    lookback_hours: int = 0
    download_video_files: bool = False
    authorized_download_profiles: list = field(default_factory=list)
    overlay_image_path: Path | None = Path("inherited.png")


class CreatorConfigTests(unittest.TestCase):
    def snapshot(self, **settings):
        (creator,) = creators_from_config([{
            "id": "one", "instagram_posts_per_day": 3, "youtube_posts_per_day": 1,
            "settings": {"STREAMER_NAME": "One", **settings},
        }])
        return creator_payload(creator)

    def apply(self, snapshot, base):
        with job("sample"), patch(
            "common.run_state_store.load_queue_state", return_value={"creator_snapshot": snapshot},
        ) as load:
            result = config_for_run(base, Path("queue") / "run")
        load.assert_called_once_with("sample", "run")
        return result

    def test_queued_snapshot_is_applied_with_the_field_types_of_the_config(self):
        base = Config()
        result = self.apply(self.snapshot(
            SOURCE_HASHTAG="#one", LOOKBACK_HOURS="48", DOWNLOAD_VIDEO_FILES="true",
            AUTHORIZED_DOWNLOAD_PROFILES="a, b", OVERLAY_IMAGE_PATH="clipper-editor/overlays/kick/one.png",
        ), base)
        self.assertEqual(("One", "one", 48, True, ["a", "b"]), (
            result.streamer_name, result.source_hashtag, result.lookback_hours,
            result.download_video_files, result.authorized_download_profiles,
        ))
        self.assertEqual(("clipper-editor", "overlays", "kick", "one.png"), result.overlay_image_path.parts[-4:])
        self.assertTrue(result.overlay_image_path.is_absolute())
        self.assertEqual(Config(), base)

    def test_creator_without_branding_does_not_inherit_an_overlay(self):
        self.assertIsNone(self.apply(self.snapshot(), Config()).overlay_image_path)

    def test_run_without_a_creator_snapshot_is_rejected(self):
        with self.assertRaisesRegex(RuntimeError, "creator metadata is missing"):
            self.apply(None, Config())


if __name__ == "__main__":
    unittest.main()
