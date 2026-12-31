import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest import mock

from PIL import Image

from clippublisher import instagram_client, media_storage
from clippublisher.config import AppConfig
from clippublisher.models import QueueItem
from state_fakes import make_runtime

PERMALINK = instagram_client._permalink


class InstagramStyleTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.run = self.root / "clip"
        self.run.mkdir()
        self.item = QueueItem(
            run_dir=self.run, manifest_path=self.run / "manifest.json",
            video_path=self.run / "video.mp4", clip_id="1",
            caption="Source caption", author_handle="creator",
            description="Generated caption\n\n#clip",
        )
        self.config = AppConfig(
            queue_dir=self.root, ready_stability_seconds=0,
            instagram_user_id="ig", facebook_app_id="", facebook_app_secret="",
            media_base_url="https://media.example/", r2_account_id="",
            r2_access_key_id="", r2_secret_access_key="", r2_bucket_name="",
            r2_public_base_url="", r2_key_prefix="processing", caption_prefix="Prefix",
            streamer_hashtag="creator", timezone_name="UTC",
        )
        self.caption = self.root / "caption.txt"
        self.cover = self.root / "cover.jpg"
        Image.new("RGB", (90, 160), "red").save(self.cover)
        self.enterContext(mock.patch.object(
            instagram_client, "_permalink", return_value="https://www.instagram.com/reel/abc/",
        ))
    def test_permalink_lookup_reads_the_post_and_never_fails_it(self):
        response = mock.Mock(status_code=200, json=lambda: {"permalink": "https://www.instagram.com/reel/abc/"})
        with mock.patch.object(instagram_client.requests, "get", return_value=response) as get:
            self.assertEqual("https://www.instagram.com/reel/abc/", PERMALINK("m1", "token"))
        self.assertEqual("permalink", get.call_args.kwargs["params"]["fields"])
        error = instagram_client.requests.ConnectionError("https://graph.facebook.com/m1?access_token=secret")
        with mock.patch.object(instagram_client.requests, "get", side_effect=error), \
             self.assertLogs(instagram_client.logger, "WARNING") as logs:
            self.assertEqual("", PERMALINK("m1", "secret"))
        self.assertNotIn("secret", "".join(logs.output))

    def test_fixed_caption_is_verbatim_without_prefix_or_hashtags(self):
        text = "\u65e5\u672c\u8a9e\n\nOnly this text.\n"
        self.caption.write_text(text, encoding="utf-8")
        config = replace(self.config, instagram_caption_file=self.caption)
        self.assertEqual(text, instagram_client.build_caption(config, self.item))

    def test_unconfigured_caption_preserves_existing_behavior(self):
        self.assertEqual(
            "Prefix Generated caption\n\n#creator #clip",
            instagram_client.build_caption(self.config, self.item),
        )

    def test_invalid_fixed_caption_does_not_fall_back(self):
        config = replace(self.config, instagram_caption_file=self.caption)
        for text in (" \n", "a" * 2201):
            self.caption.write_text(text, encoding="utf-8")
            with self.assertRaises(ValueError):
                instagram_client.build_caption(config, self.item)
        self.caption.unlink()
        with self.assertRaises(FileNotFoundError):
            instagram_client.build_caption(config, self.item)

    def test_invalid_meta_token_response_is_fatal(self):
        response = mock.Mock()
        response.json.return_value = {"error": {"code": 190}}
        with self.assertRaises(instagram_client.InstagramTokenError):
            instagram_client._raise_if_invalid_access_token(response)

    def test_caption_at_limit_is_not_truncated(self):
        self.caption.write_text("a" * 2200, encoding="utf-8")
        config = replace(self.config, instagram_caption_file=self.caption)
        self.assertEqual("a" * 2200, instagram_client.build_caption(config, self.item))

    def test_cover_is_jpeg_and_served_with_local_media(self):
        config = replace(self.config, instagram_cover_image=self.cover)
        with mock.patch.object(instagram_client, "ensure_media_base_url", return_value=config.media_base_url):
            url = instagram_client.build_public_cover_url(config, self.item)
        self.assertEqual("https://media.example/clip/publisher/instagram_cover.jpg", url)
        with Image.open(self.run / "publisher" / "instagram_cover.jpg") as image:
            self.assertEqual("JPEG", image.format)
            self.assertEqual((90, 160), image.size)
        self.assertTrue(self.cover.is_file())
        self.assertEqual(self.cover.read_bytes(), (self.run / "publisher" / "instagram_cover.jpg").read_bytes())

    def test_cover_uses_r2_with_jpeg_content_type(self):
        config = replace(
            self.config, instagram_cover_image=self.cover, r2_account_id="account",
            r2_access_key_id="key", r2_secret_access_key="secret",
            r2_bucket_name="bucket", r2_public_base_url="https://r2.example/",
        )
        with mock.patch.object(media_storage.boto3, "client") as client:
            url = instagram_client.build_public_cover_url(config, self.item)
        self.assertEqual("https://r2.example/processing/clip/publisher/instagram_cover.jpg", url)
        args = client.return_value.upload_fileobj.call_args
        self.assertEqual("image/jpeg", args.kwargs["ExtraArgs"]["ContentType"])
        self.assertEqual("processing/clip/publisher/instagram_cover.jpg", args.args[2])

    def test_video_r2_upload_is_unchanged(self):
        self.item.video_path.write_bytes(b"video")
        config = replace(
            self.config, r2_account_id="account", r2_access_key_id="key",
            r2_secret_access_key="secret", r2_bucket_name="bucket",
            r2_public_base_url="https://r2.example/",
        )
        with mock.patch.object(media_storage.boto3, "client") as client:
            url = media_storage.upload_video_and_get_url(config, self.item)
        self.assertEqual("https://r2.example/processing/clip/video.mp4", url)
        self.assertEqual(
            {"ContentType": "video/mp4"},
            client.return_value.upload_fileobj.call_args.kwargs["ExtraArgs"],
        )

    def test_video_s3_upload_uses_default_credentials_and_public_https_url(self):
        self.item.video_path.write_bytes(b"video")
        config = replace(
            self.config, s3_bucket_name="clipper-media", s3_region="us-east-2",
            s3_key_prefix="vrlclipmoments",
        )
        with mock.patch.object(media_storage.boto3, "client") as client:
            url = media_storage.upload_video_and_get_url(config, self.item)
        self.assertEqual(
            "https://clipper-media.s3.us-east-2.amazonaws.com/vrlclipmoments/clip/video.mp4",
            url,
        )
        client.assert_called_once_with("s3", region_name="us-east-2")
        self.assertEqual(
            ("clipper-media", "vrlclipmoments/clip/video.mp4"),
            client.return_value.upload_fileobj.call_args.args[1:3],
        )
        self.assertEqual(
            {"ContentType": "video/mp4"},
            client.return_value.upload_fileobj.call_args.kwargs["ExtraArgs"],
        )

    def test_video_url_uses_s3_storage_when_configured(self):
        self.item.video_path.write_bytes(b"video")
        config = replace(
            self.config, s3_bucket_name="clipper-media", s3_region="us-east-2",
            s3_key_prefix="vrlclipmoments",
        )
        with mock.patch.object(media_storage.boto3, "client") as client:
            url = instagram_client.build_public_video_url(config, self.item)
        self.assertIn("s3.us-east-2.amazonaws.com/vrlclipmoments/clip/video.mp4", url)
        client.assert_called_once_with("s3", region_name="us-east-2")

    def test_s3_configuration_prevents_cloudflare_tunnel_creation(self):
        runtime = make_runtime(self.root, settings={"s3_bucket_name": "clipper-media", "s3_region": "us-east-2"})
        with mock.patch("clippublisher.config.resolve_media_base_url", side_effect=AssertionError("tunnel must not start")):
            config = AppConfig.from_runtime(runtime)
        self.assertEqual("clipper-media", config.s3_bucket_name)
        self.assertEqual("us-east-2", config.s3_region)
        self.assertEqual("", config.media_base_url)

    def test_invalid_cover_fails_before_meta_request(self):
        self.cover.write_bytes(b"not an image")
        config = replace(self.config, instagram_cover_image=self.cover)
        with mock.patch.object(instagram_client, "build_public_video_url", return_value="https://media.example/video.mp4"), \
             mock.patch.object(instagram_client.requests, "post") as post:
            with self.assertRaises(OSError):
                instagram_client.publish_to_instagram(config, self.item, access_token="token")
        post.assert_not_called()

    def test_publication_callbacks_only_wrap_final_publish_request(self):
        events = []
        config = replace(self.config, instagram_cover_image=None)

        def post(url, **kwargs):
            events.append("publish" if url.endswith("/media_publish") else "container")
            return mock.Mock(status_code=200, json=lambda: {"id": "post"})

        with mock.patch.object(instagram_client, "build_public_video_url", return_value="https://media.example/video.mp4"), \
             mock.patch.object(instagram_client, "get_media_status", return_value="FINISHED"), \
             mock.patch.object(instagram_client.requests, "post", side_effect=post):
            instagram_client.publish_to_instagram(
                config, self.item, access_token="token",
                on_publish_started=lambda: events.append("started"),
                on_publish_confirmed=lambda: events.append("confirmed"),
            )
        self.assertEqual(["container", "started", "publish", "confirmed"], events)

    def test_preparation_failure_never_marks_publication_started(self):
        started = mock.Mock()
        with mock.patch.object(instagram_client, "build_public_video_url", side_effect=ValueError("no URL")):
            with self.assertRaisesRegex(ValueError, "no URL"):
                instagram_client.publish_to_instagram(
                    self.config, self.item, access_token="token", on_publish_started=started,
                )
        started.assert_not_called()

    def test_media_that_never_becomes_ready_is_never_marked_publishing(self):
        started = mock.Mock()
        post = mock.Mock(return_value=mock.Mock(status_code=200, json=lambda: {"id": "container"}))
        with mock.patch.object(instagram_client, "build_public_video_url", return_value="https://media.example/video.mp4"), \
             mock.patch.object(instagram_client, "get_media_status", return_value="IN_PROGRESS"), \
             mock.patch.object(instagram_client.time, "sleep"), \
             mock.patch.object(instagram_client.requests, "post", post):
            with self.assertRaisesRegex(RuntimeError, "not ready"):
                instagram_client.publish_to_instagram(
                    replace(self.config, instagram_cover_image=None), self.item, access_token="token",
                    on_publish_started=started,
                )
        started.assert_not_called()
        post.assert_called_once()

    def test_transient_status_error_is_retried_before_publishing(self):
        with mock.patch.object(instagram_client, "build_public_video_url", return_value="https://media.example/video.mp4"), \
             mock.patch.object(instagram_client, "get_media_status",
                               side_effect=[instagram_client.requests.Timeout("slow"), "FINISHED"]), \
             mock.patch.object(instagram_client.time, "sleep"), \
             mock.patch.object(instagram_client.requests, "post",
                               return_value=mock.Mock(status_code=200, json=lambda: {"id": "post"})):
            result = instagram_client.publish_to_instagram(
                replace(self.config, instagram_cover_image=None), self.item, access_token="token",
            )
        self.assertEqual({"id": "post", "url": "https://www.instagram.com/reel/abc/"}, result)

    def test_publish_timeout_is_not_confirmed(self):
        started, confirmed = mock.Mock(), mock.Mock()
        with mock.patch.object(instagram_client, "build_public_video_url", return_value="https://media.example/video.mp4"), \
             mock.patch.object(instagram_client, "get_media_status", return_value="FINISHED"), \
             mock.patch.object(instagram_client.requests, "post", side_effect=[
                 mock.Mock(status_code=200, json=lambda: {"id": "container"}),
                 instagram_client.requests.Timeout("timeout"),
             ]):
            with self.assertRaises(instagram_client.requests.Timeout):
                instagram_client.publish_to_instagram(
                    replace(self.config, instagram_cover_image=None), self.item, access_token="token",
                    on_publish_started=started, on_publish_confirmed=confirmed,
                )
        started.assert_called_once()
        confirmed.assert_not_called()

    def test_cover_size_limit_is_enforced(self):
        config = replace(self.config, instagram_cover_image=self.cover)
        for size in (8 * 1024 * 1024, 8 * 1024 * 1024 + 1):
            self.cover.write_bytes(self.cover.read_bytes() + b"x" * (size - self.cover.stat().st_size))
            with mock.patch.object(instagram_client.shutil, "copyfile"), \
                 mock.patch.object(instagram_client, "ensure_media_base_url", return_value=config.media_base_url):
                if size > 8 * 1024 * 1024:
                    with self.assertRaisesRegex(ValueError, "8 MB"):
                        instagram_client.build_public_cover_url(config, self.item)
                else:
                    self.assertTrue(instagram_client.build_public_cover_url(config, self.item).endswith(".jpg"))

    def test_png_cover_is_rejected(self):
        Image.new("RGB", (90, 160), "red").save(self.cover, format="PNG")
        with self.assertRaisesRegex(ValueError, "must be a JPEG"):
            instagram_client.build_public_cover_url(
                replace(self.config, instagram_cover_image=self.cover), self.item,
            )

    def test_media_request_only_sets_cover_when_configured(self):
        for cover in (None, self.cover):
            config = replace(self.config, instagram_cover_image=cover)
            with mock.patch.object(instagram_client, "build_public_video_url", return_value="https://media.example/video.mp4"), \
                 mock.patch.object(instagram_client, "build_public_cover_url", return_value="https://media.example/cover.jpg") as build, \
                 mock.patch.object(instagram_client, "get_media_status", return_value="FINISHED"), \
                 mock.patch.object(instagram_client.requests, "post", side_effect=[
                     mock.Mock(status_code=200, json=lambda: {"id": "container"}),
                     mock.Mock(status_code=200, json=lambda: {"id": "published"}),
                 ]) as post:
                result = instagram_client.publish_to_instagram(config, self.item, access_token="token")
                self.assertEqual({"id": "published", "url": "https://www.instagram.com/reel/abc/"}, result)
                payload = post.call_args_list[0].kwargs["data"]
                if cover:
                    self.assertEqual("https://media.example/cover.jpg", payload["cover_url"])
                    build.assert_called_once()
                else:
                    self.assertNotIn("cover_url", payload)
                    build.assert_not_called()

    def test_config_resolves_optional_files_and_rejects_missing_files(self):
        self.caption.write_text("Fixed", encoding="utf-8")
        runtime = make_runtime(
            self.root,
            account={"instagram_caption_file": "caption.txt", "instagram_cover_image": str(self.cover)},
            settings={"media_base_url": "https://media.example"},
        )
        config = AppConfig.from_runtime(runtime, resolve_media_url=False)
        self.assertEqual(self.caption, config.instagram_caption_file)
        self.assertEqual(self.cover, config.instagram_cover_image)
        self.cover.unlink()
        with self.assertRaisesRegex(ValueError, "instagram_cover_image"):
            AppConfig.from_runtime(runtime, resolve_media_url=False)

if __name__ == "__main__":
    unittest.main()
