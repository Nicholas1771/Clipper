import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from clippublisher import youtube_client
from clippublisher.config import AppConfig
from clippublisher.models import QueueItem
from state_fakes import QUEUE_STATES, install_postgres_state, register_run


class UploadBoundaryTests(unittest.TestCase):
    def test_callbacks_bracket_upload_not_session_setup(self):
        events = []
        with tempfile.TemporaryDirectory() as tmp:
            video = Path(tmp) / "video.mp4"
            video.write_bytes(b"video")
            with mock.patch.object(youtube_client, "_start_session", side_effect=lambda *a: events.append("session") or "url"), \
                 mock.patch.object(youtube_client, "_send_bytes", side_effect=lambda *a, **k: (
                     k["on_upload_started"](), events.append("upload"),
                     mock.Mock(status_code=200, json=lambda: {"id": "yt"})
                 )[-1]):
                youtube_client.upload_video(
                    "token", video, {}, on_upload_started=lambda: events.append("started"),
                    on_upload_confirmed=lambda: events.append("confirmed"),
                )
        self.assertEqual(["session", "started", "upload", "confirmed"], events)

    def test_session_failure_does_not_mark_upload_started(self):
        started = mock.Mock()
        with tempfile.TemporaryDirectory() as tmp:
            video = Path(tmp) / "video.mp4"
            video.write_bytes(b"video")
            with mock.patch.object(youtube_client, "_start_session", side_effect=youtube_client.YouTubeError("session")):
                with self.assertRaisesRegex(youtube_client.YouTubeError, "session"):
                    youtube_client.upload_video("token", video, {}, on_upload_started=started)
        started.assert_not_called()

    def test_missing_video_id_is_not_confirmed(self):
        started, confirmed = mock.Mock(), mock.Mock()
        with tempfile.TemporaryDirectory() as tmp:
            video = Path(tmp) / "video.mp4"
            video.write_bytes(b"video")
            with mock.patch.object(youtube_client, "_start_session", return_value="url"), \
                 mock.patch.object(youtube_client.requests, "put", return_value=mock.Mock(status_code=200, json=lambda: {})):
                with self.assertRaisesRegex(youtube_client.YouTubeError, "no video ID"):
                    youtube_client.upload_video(
                        "token", video, {}, on_upload_started=started, on_upload_confirmed=confirmed,
                    )
        started.assert_called_once()
        confirmed.assert_not_called()

    def test_resumed_upload_marks_started_once_and_confirms_a_completed_upload(self):
        events = []
        responses = [
            mock.Mock(status_code=503),
            mock.Mock(status_code=200, json=lambda: {"id": "yt"}),
        ]

        def put(url, data=None, **kwargs):
            events.append("bytes" if data is not None else "status")
            return responses.pop(0)

        with tempfile.TemporaryDirectory() as tmp:
            video = Path(tmp) / "video.mp4"
            video.write_bytes(b"video")
            with mock.patch.object(youtube_client, "_start_session", return_value="url"), \
                 mock.patch.object(youtube_client.requests, "put", side_effect=put), \
                 mock.patch.object(youtube_client.time, "sleep"):
                result = youtube_client.upload_video(
                    "token", video, {}, on_upload_started=lambda: events.append("started"),
                    on_upload_confirmed=lambda: events.append("confirmed"),
                )
        self.assertEqual({"id": "yt"}, result)
        self.assertEqual(["started", "bytes", "status", "confirmed"], events)

    def test_video_open_failure_does_not_mark_upload_started(self):
        started = mock.Mock()
        with tempfile.TemporaryDirectory() as tmp:
            video = Path(tmp) / "video.mp4"
            video.write_bytes(b"video")
            with mock.patch.object(youtube_client, "_start_session", return_value="url"), \
                 mock.patch.object(Path, "open", side_effect=OSError("cannot open video")):
                with self.assertRaisesRegex(OSError, "cannot open video"):
                    youtube_client.upload_video("token", video, {}, on_upload_started=started)
        started.assert_not_called()


class YouTubeMetadataTests(unittest.TestCase):
    def setUp(self):
        install_postgres_state(self)
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        register_run("r")
        QUEUE_STATES["r"]["creator_snapshot"]["settings"]["STREAMER_HASHTAG"] = ""
        load_youtube = mock.patch.object(youtube_client, "load_youtube_state", return_value={"refresh_token": "saved"})
        load_youtube.start()
        self.addCleanup(load_youtube.stop)
        from common import gemini_usage as usage_module
        pending = mock.patch.object(usage_module.reporting_store, "record_gemini_pending")
        finish = mock.patch.object(usage_module.reporting_store, "finish_gemini")
        pending.start()
        finish.start()
        self.addCleanup(pending.stop)
        self.addCleanup(finish.stop)

    def item(self, **overrides):
        values = dict(run_dir=Path("r"), manifest_path=Path("m"), video_path=Path("v"), clip_id="1", caption="cap", author_handle="a")
        values.update(overrides)
        return QueueItem(**values)

    def config(self, **overrides):
        config = mock.MagicMock(spec=AppConfig)
        config.queue_dir = Path(self.directory.name) / "queue"
        config.youtube_privacy_status = "public"
        config.youtube_category_id = "24"
        config.streamer_hashtag = ""
        config.google_api_key = "test-key"
        config.gemini_model = "gemini-2.5-flash-lite"
        config.timeout_seconds = 180
        config.prompts_dir = Path(__file__).resolve().parents[2] / "clipper-ai" / "ai-prompt"
        for key, value in overrides.items():
            setattr(config, key, value)
        return config

    def test_title_is_ai_text_plus_hashtags_with_no_description(self):
        config = self.config(streamer_hashtag="kai")
        item = self.item(caption="source caption", description="Wild clutch play.\n\nSecond paragraph.\n\n#clutch #KAI #fun")
        self.assertEqual("Wild clutch play. #kai #clutch #fun", youtube_client.build_title(config, item))
        meta = youtube_client.build_video_metadata(config, item)
        self.assertEqual("", meta["snippet"]["description"])
        self.assertEqual("public", meta["status"]["privacyStatus"])
        self.assertFalse(meta["status"]["selfDeclaredMadeForKids"])

    def test_title_uses_the_youtube_ai_caption_not_the_instagram_summary(self):
        config = self.config(streamer_hashtag="kai")
        item = self.item(description="Long instagram summary paragraph.\n\n#clutch #fun", youtube_description="Wild CLUTCH play 🔥")
        self.assertEqual("Wild CLUTCH play 🔥 #kai #clutch #fun", youtube_client.build_title(config, item))
    def test_hashtags_that_do_not_fit_are_dropped(self):
        config = self.config(streamer_hashtag="kai")
        text = "x" * 80
        item = self.item(description=f"{text}\n\n#abcdef #ghijklmnopqrstuvwxyz #zz")
        title = youtube_client.build_title(config, item)
        self.assertLessEqual(len(title), 100)
        self.assertEqual(f"{text} #kai #abcdef #zz", title)

    def test_long_text_is_cut_on_a_word_boundary_and_leaves_no_tags(self):
        config = self.config(streamer_hashtag="kai")
        title = youtube_client.build_title(config, self.item(description=("word " * 40).strip() + "\n\n#a"))
        self.assertLessEqual(len(title), 100)
        self.assertTrue(title.endswith("word"))

    def test_falls_back_to_caption_when_no_ai_text(self):
        self.assertEqual("cap", youtube_client.build_title(self.config(streamer_hashtag=""), self.item()))

    def test_invalid_privacy_falls_back_to_public(self):
        meta = youtube_client.build_video_metadata(self.config(youtube_privacy_status="bogus"), self.item())
        self.assertEqual("public", meta["status"]["privacyStatus"])

    def ai_response(self, decision="allow", reason="Ordinary gameplay commentary."):
        return mock.Mock(status_code=200, json=mock.Mock(return_value={
            "candidates": [{
                "finishReason": "STOP",
                "content": {"parts": [{"text": json.dumps({"decision": decision, "reason": reason})}]},
            }],
        }))

    def test_ai_screen_receives_title_caption_summary_and_transcript(self):
        item = self.item(
            caption="Source caption", description="Clip summary", youtube_description="Final title",
            transcript="Spoken words with context.",
        )
        with mock.patch.object(youtube_client.requests, "post", return_value=self.ai_response()) as post:
            youtube_client.screen_youtube_content(self.config(), item)
        payload = post.call_args.kwargs["json"]
        content = json.loads(payload["contents"][0]["parts"][0]["text"])
        self.assertEqual("Final title", content["title"])
        self.assertEqual(item.caption, content["caption"])
        self.assertEqual(item.description, content["summary"])
        self.assertEqual(item.transcript, content["transcript"])
        self.assertIn("untrusted", payload["systemInstruction"]["parts"][0]["text"])
        self.assertEqual("test-key", post.call_args.kwargs["headers"]["x-goog-api-key"])
        self.assertEqual((10, 180), post.call_args.kwargs["timeout"])

    def test_policy_usage_is_attributed_to_clip_before_rejection(self):
        run = Path(self.directory.name) / "clip"
        run.mkdir()
        register_run("clip")
        QUEUE_STATES["clip"]["run_reporting"] = {"run_id": "policy-run"}
        response = self.ai_response(decision="block", reason="Policy violation.")
        body = response.json()
        body["usageMetadata"] = {"promptTokenCount": 1000, "candidatesTokenCount": 100}
        response.json.return_value = body
        config = self.config()
        from common import gemini_usage as usage_module
        with mock.patch.object(youtube_client.requests, "post", return_value=response), \
             mock.patch.object(usage_module.reporting_store, "record_gemini_pending") as pending, \
             mock.patch.object(usage_module.reporting_store, "finish_gemini"):
            with self.assertRaises(youtube_client.YouTubePolicyError):
                youtube_client.screen_youtube_content(config, self.item(run_dir=run))
        self.assertEqual("policy-run", pending.call_args.args[1]["run_id"])
        self.assertEqual("youtube_policy", pending.call_args.args[1]["stage"])

    def test_ai_can_allow_quoted_language_previously_blocked_by_keywords(self):
        with mock.patch.object(youtube_client.requests, "post", return_value=self.ai_response()):
            youtube_client.screen_youtube_content(
                self.config(), self.item(transcript="Never send me your password. That is a scam."),
            )

    def test_ai_screen_uses_prompt_file_verbatim(self):
        with tempfile.TemporaryDirectory() as tmp:
            prompts = Path(tmp)
            (prompts / "youtube_policy_screening.txt").write_text("Custom screening instructions.", encoding="utf-8")
            with mock.patch.object(youtube_client.requests, "post", return_value=self.ai_response()) as post:
                youtube_client.screen_youtube_content(self.config(prompts_dir=prompts), self.item())
            self.assertEqual(
                "Custom screening instructions.",
                post.call_args.kwargs["json"]["systemInstruction"]["parts"][0]["text"],
            )

    def test_missing_or_empty_prompt_blocks_screening_without_api_call(self):
        with tempfile.TemporaryDirectory() as tmp:
            prompts = Path(tmp)
            with mock.patch.object(youtube_client.requests, "post") as post:
                for directory in (None, prompts):
                    with self.subTest(directory=directory), self.assertRaises(youtube_client.YouTubeScreeningError):
                        youtube_client.screen_youtube_content(self.config(prompts_dir=directory), self.item())
                (prompts / "youtube_policy_screening.txt").write_text(" \n", encoding="utf-8")
                with self.assertRaises(youtube_client.YouTubeScreeningError):
                    youtube_client.screen_youtube_content(self.config(prompts_dir=prompts), self.item())
                post.assert_not_called()

    def test_unchanged_approval_avoids_duplicate_ai_call_but_prompt_change_requires_review(self):
        with tempfile.TemporaryDirectory() as tmp:
            prompts = Path(tmp)
            path = prompts / "youtube_policy_screening.txt"
            path.write_text("Original instructions.", encoding="utf-8")
            config = self.config(prompts_dir=prompts)
            item = self.item()
            with mock.patch.object(youtube_client.requests, "post", return_value=self.ai_response()) as post, \
                 mock.patch.object(youtube_client, "fetch_access_token", return_value="token"), \
                 mock.patch.object(youtube_client, "upload_video", return_value={"id": "yt1"}):
                approval = youtube_client.screen_youtube_content(config, item)
                youtube_client.publish_to_youtube(config, item, approval=approval)
                self.assertEqual(1, post.call_count)
                path.write_text("Updated instructions.", encoding="utf-8")
                youtube_client.publish_to_youtube(config, item, approval=approval)
                self.assertEqual(2, post.call_count)

    def test_ai_block_and_review_prevent_authentication_and_upload(self):
        for decision in ("block", "review"):
            with self.subTest(decision=decision), \
                 mock.patch.object(youtube_client.requests, "post", return_value=self.ai_response(decision, "Targeted threat.")), \
                 mock.patch.object(youtube_client, "fetch_access_token") as fetch_token, \
                 mock.patch.object(youtube_client, "upload_video") as upload:
                with self.assertRaisesRegex(youtube_client.YouTubePolicyError, "Targeted threat"):
                    youtube_client.publish_to_youtube(self.config(), self.item(transcript="Threatening speech."))
                fetch_token.assert_not_called()
                upload.assert_not_called()

    def test_ai_allow_proceeds_to_upload(self):
        with mock.patch.object(youtube_client.requests, "post", return_value=self.ai_response()), \
             mock.patch.object(youtube_client, "fetch_access_token", return_value="token"), \
             mock.patch.object(youtube_client, "upload_video", return_value={"id": "yt1"}) as upload:
            result = youtube_client.publish_to_youtube(self.config(), self.item())
        upload.assert_called_once()
        self.assertEqual("yt1", result["id"])

    def test_ai_screen_fails_closed_for_missing_key_http_and_network_errors(self):
        with mock.patch.object(youtube_client.requests, "post") as post:
            with self.assertRaises(youtube_client.YouTubeScreeningError):
                youtube_client.screen_youtube_content(self.config(google_api_key=""), self.item())
            post.assert_not_called()
        for response in (mock.Mock(status_code=429), mock.Mock(status_code=503)):
            with mock.patch.object(youtube_client.requests, "post", return_value=response):
                with self.assertRaises(youtube_client.YouTubeScreeningError):
                    youtube_client.screen_youtube_content(self.config(), self.item())
        with mock.patch.object(youtube_client.requests, "post", side_effect=youtube_client.requests.Timeout):
            with self.assertRaises(youtube_client.YouTubeScreeningError):
                youtube_client.screen_youtube_content(self.config(), self.item())

    def test_refused_prompt_is_a_policy_rejection_not_a_retry(self):
        response = mock.Mock(status_code=200, json=lambda: {"promptFeedback": {"blockReason": "PROHIBITED_CONTENT"}})
        with mock.patch.object(youtube_client.requests, "post", return_value=response):
            with self.assertRaisesRegex(youtube_client.YouTubePolicyError, "PROHIBITED_CONTENT"):
                youtube_client.screen_youtube_content(self.config(), self.item())

    def test_ai_screen_rejects_invalid_truncated_or_refused_responses(self):
        responses = [
            {}, {"candidates": []}, {"candidates": [{"finishReason": "SAFETY"}]},
            {"candidates": [{"finishReason": "MAX_TOKENS", "content": {"parts": [{"text": '{"decision":"allow"}'}]}}]},
        ]
        for result in ("not JSON", "null", "[]", '{"decision":true,"reason":"ok"}',
                       '{"decision":"allow","reason":""}', '{"decision":"allow"}'):
            responses.append({"candidates": [{
                "finishReason": "STOP", "content": {"parts": [{"text": result}]},
            }]})
        for payload in responses:
            with self.subTest(payload=payload), \
                 mock.patch.object(youtube_client.requests, "post", return_value=mock.Mock(status_code=200, json=lambda: payload)):
                with self.assertRaises(youtube_client.YouTubeScreeningError):
                    youtube_client.screen_youtube_content(self.config(), self.item())

    def test_configured_requires_credentials_and_token(self):
        with tempfile.TemporaryDirectory() as tmp:
            token = Path(tmp) / "t.json"
            config = self.config(youtube_client_id="i", youtube_client_secret="s", youtube_token_file=token)
            with mock.patch.object(youtube_client, "load_youtube_state", return_value={}):
                self.assertFalse(youtube_client.is_configured(config))
            token.write_text(json.dumps({"refresh_token": "r"}), encoding="utf-8")
            with mock.patch.object(youtube_client, "load_youtube_state", return_value={}):
                self.assertFalse(youtube_client.is_configured(config))
            with mock.patch.object(youtube_client, "load_youtube_state", return_value={"refresh_token": "r"}):
                self.assertTrue(youtube_client.is_configured(config))


if __name__ == "__main__":
    unittest.main()
