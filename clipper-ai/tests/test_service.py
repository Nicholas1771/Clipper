from __future__ import annotations

import json
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from types import ModuleType
import unittest
from unittest.mock import MagicMock, patch

APP_ROOT = Path(__file__).resolve().parents[1]
SRC_ROOT = APP_ROOT / "src"
COMMON_SRC_ROOT = APP_ROOT.parent / "clipper-common" / "src"
if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))
if str(COMMON_SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(COMMON_SRC_ROOT))

from clipai.config import AppConfig
from clipai.service import ClipAIService
from common.job import job


class PostgresStateTests(unittest.TestCase):
    def setUp(self) -> None:
        from common import run_state_store

        self.stage_states = {}
        self.enterContext(job("sample"))
        self.load_queue_state = patch.object(
            run_state_store,
            "load_queue_state",
            return_value={
                "phase": "sourced",
                "creator_snapshot": {
                    "name": "sample",
                    "display_name": "Sample",
                    "settings": {"STREAMER_NAME": "Sample"},
                },
            },
        )
        self.load_queue_state.start()
        self.addCleanup(self.load_queue_state.stop)
        self.load_stage_state = patch.object(
            run_state_store,
            "load_stage_state",
            side_effect=lambda account, run_id, stage: self.stage_states.get((run_id, stage), {}),
        )
        self.load_stage_state.start()
        self.addCleanup(self.load_stage_state.stop)
        self.stage_states[("scheduler", "scheduler")] = {"platforms": ["instagram"]}
        save_queue_state = patch.object(run_state_store, "save_queue_state")
        save_queue_state.start()
        self.addCleanup(save_queue_state.stop)
        save_stage_state = patch.object(run_state_store, "save_stage_state")
        save_stage_state.start()
        self.addCleanup(save_stage_state.stop)


class ClipAITests(PostgresStateTests):
    def test_ready_items_uses_postgres_queue_state_not_stale_file(self) -> None:
        with TemporaryDirectory() as temp_dir:
            queue_dir = Path(temp_dir)
            run_dir = queue_dir / "target"
            source_dir = run_dir / "source"
            source_dir.mkdir(parents=True)
            (source_dir / "manifest.json").write_text("{}", encoding="utf-8")
            (run_dir / "queue_state.json").write_text(
                json.dumps({"phase": "failed"}),
                encoding="utf-8",
            )
            service = ClipAIService(
                AppConfig(
                    queue_dir=queue_dir,
                    google_api_key="k",
                    gemini_model="m",
                    timeout_seconds=30,
                    timezone_name="UTC",
                )
            )
            state_store = ModuleType("common.run_state_store")
            state_store.load_queue_state = MagicMock(return_value={"phase": "sourced"})

            with patch.dict(sys.modules, {"common.run_state_store": state_store}):
                self.assertEqual(service._ready_items(), [run_dir])

            state_store.load_queue_state.assert_called_once_with("sample", "target")

    def test_targeted_run_is_idempotent_when_ai_already_completed(self) -> None:
        with TemporaryDirectory() as temp_dir:
            queue_dir = Path(temp_dir)
            run_dir = queue_dir / "target"
            run_dir.mkdir()
            service = ClipAIService(
                AppConfig(
                    queue_dir=queue_dir,
                    google_api_key="k",
                    gemini_model="m",
                    timeout_seconds=30,
                    timezone_name="UTC",
                )
            )
            with patch.object(service, "_ready_items", return_value=[]), \
                 patch.object(service, "_load_state", return_value={"phase": "ai_processed"}):
                self.assertTrue(service.process_once(run_dir=run_dir))

    def test_source_branding_requires_frames_and_uses_existing_strict_detector(self):
        service = ClipAIService(AppConfig(
            queue_dir=Path("."), google_api_key="k",
            gemini_model="m", timeout_seconds=30, timezone_name="UTC",
        ))
        with patch.object(service, "_extract_sample_frames", return_value=[]), \
             patch.object(service, "_detect_overlay_visual") as detector:
            with self.assertRaisesRegex(RuntimeError, "No source frames"):
                service.source_has_kick_branding(Path("clip.mp4"), {})
            detector.assert_not_called()
        frames = [Path("frame.jpg")]
        with patch.object(service, "_extract_sample_frames", return_value=frames), \
             patch.object(service, "_detect_overlay_visual", return_value={"has_kick_overlay": False}) as detector:
            self.assertFalse(service.source_has_kick_branding(Path("clip.mp4"), {"text": "caption"}))
            detector.assert_called_once_with({"text": "caption"}, image_paths=frames)

    def test_normalize_hashtags_excludes_streamer_and_caps_at_two(self) -> None:
        service = ClipAIService(AppConfig(
            queue_dir=Path("."), google_api_key="k",
            gemini_model="m", timeout_seconds=30, timezone_name="America/New_York", streamer_name="Sample",
        ))
        self.assertEqual(
            ["firsttag", "secondtag"],
            service._normalize_hashtags(["#FirstTag", "Sample", "firsttag", "Second Tag", "x"]),
        )
        self.assertEqual([], service._normalize_hashtags(None))

    def test_process_once_writes_analysis_and_summary(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            queue_dir = root / "queue"
            queue_dir.mkdir(parents=True, exist_ok=True)
            run_dir = queue_dir / "0001_sample_test"
            run_dir.mkdir(parents=True, exist_ok=True)
            source_dir = run_dir / "source"
            source_dir.mkdir(parents=True, exist_ok=True)
            (source_dir / "manifest.json").write_text(
                json.dumps({
                    "text": "sample best moments",
                    "author_handle": "sample",
                    "hashtags": ["sample"],
                }),
                encoding="utf-8",
            )
            config = AppConfig(
                queue_dir=queue_dir,
                google_api_key="test-key",
                gemini_model="gemini-2.5-flash-lite",
                timeout_seconds=30,
                timezone_name="America/New_York",
            )
            service = ClipAIService(config)
            from common import run_state_store

            queue_payload = {
                "phase": "sourced",
                "next_stage": "ai",
                "creator_snapshot": {
                    "name": "navaeh",
                    "display_name": "Nevaeh",
                    "settings": {
                        "STREAMER_NAME": "Nevaeh",
                        "OVERLAY_IMAGE_PATH": "clipper-editor/overlays/kick/iamnevaehakira.png",
                    },
                },
                "run_reporting": {"run_id": "test-run", "creator_id": "navaeh"},
            }
            scheduler_payload = {"phase": "source_consumed", "slot_index": 3, "platforms": ["instagram"]}
            queue_writer = MagicMock()
            scheduler_writer = MagicMock()

            with patch.object(run_state_store, "load_queue_state", return_value=queue_payload), \
                 patch.object(run_state_store, "save_queue_state", queue_writer), \
                 patch.object(run_state_store, "load_stage_state", return_value=scheduler_payload), \
                 patch.object(run_state_store, "save_stage_state", scheduler_writer), \
                 patch.object(
                service,
                "_analyze_visual",
                return_value={
                    "has_kick_overlay": False, "has_caption": True, "caption_position": "BOTTOM",
                    "caption_bands": [{"top": 78, "bottom": 92}, {"top": 0.1, "bottom": 0.05}, {"top": 0.0, "bottom": 0.9}, "bad"],
                },
            ), patch.object(
                service,
                "_analyze_clip_context",
                return_value={
                    "caption": "sample best moments",
                    "transcript": "",
                    "context_sufficient": False,
                    "hashtags": ["yera"],
                },
            ), patch.object(
                service,
                "_generate_summary",
                return_value="First paragraph with context.\n\nSecond paragraph with context.\n\nThird paragraph with context.",
            ):
                self.assertTrue(service.process_once())
                self.assertEqual(service.config.streamer_name, "Nevaeh")
                self.assertEqual(service.config.overlay_reference_image_path.name, "iamnevaehakira.png")

            analysis = json.loads((run_dir / "ai" / "analysis.json").read_text(encoding="utf-8"))
            self.assertFalse(analysis["has_kick_overlay"])
            self.assertTrue(analysis["has_caption"])
            self.assertEqual("BOTTOM", analysis["caption_position"])
            self.assertEqual([{"top": 0.05, "bottom": 0.1}, {"top": 0.78, "bottom": 0.92}], analysis["caption_bands"])
            self.assertFalse(analysis["context_sufficient"])
            self.assertEqual(
                "First paragraph with context.\n\nSecond paragraph with context.\n\nThird paragraph with context.\n\n#yera",
                (run_dir / "ai" / "summary.txt").read_text(encoding="utf-8"),
            )
            final_state = queue_writer.call_args.args[3]
            self.assertEqual("ai_processed", final_state["phase"])
            self.assertEqual("editor", final_state["next_stage"])
            self.assertEqual(queue_payload["creator_snapshot"], final_state["creator_snapshot"])
            self.assertFalse((run_dir / "queue_state.json").exists())
            self.assertEqual("ai_processed", scheduler_writer.call_args.args[4]["phase"])
            self.assertEqual(3, scheduler_writer.call_args.args[4]["slot_index"])


class YouTubeDescriptionTests(PostgresStateTests):
    def make_service(self, tmp: str) -> ClipAIService:
        prompts = Path(tmp) / "prompts"
        prompts.mkdir(exist_ok=True)
        (prompts / "youtube_description.txt").write_text("YT __STREAMER__: __CAPTION__ | __TRANSCRIPT__ | __CONTEXT_SUFFICIENT__", encoding="utf-8")
        return ClipAIService(AppConfig(
            queue_dir=Path(tmp), google_api_key="k", prompts_dir=prompts,
            gemini_model="m", timeout_seconds=30, timezone_name="America/New_York", streamer_name="Sample",
        ))

    def context(self) -> dict:
        return {"caption": "Big play", "transcript": "wow", "context_sufficient": True}

    def test_writes_youtube_files_from_dedicated_prompt(self) -> None:
        with TemporaryDirectory() as tmp:
            service = self.make_service(tmp)
            run_dir = Path(tmp) / "run"
            (run_dir / "ai").mkdir(parents=True)
            with patch.object(service, "_call_gemini", return_value={"text": "A  desc\n\n\n#tag"}) as call:
                result = service._write_youtube_files(run_dir, self.context(), "ig summary")
            self.assertEqual("YT Sample: Big play | wow | yes", call.call_args.args[0])
            self.assertEqual("A desc\n\n#tag", result)
            self.assertEqual("A desc\n\n#tag", (run_dir / "ai" / "youtube_description.txt").read_text(encoding="utf-8"))
            self.assertEqual("Big play", (run_dir / "ai" / "youtube_title.txt").read_text(encoding="utf-8"))

    def test_falls_back_to_instagram_summary_when_generation_fails(self) -> None:
        with TemporaryDirectory() as tmp:
            service = self.make_service(tmp)
            run_dir = Path(tmp) / "run"
            (run_dir / "ai").mkdir(parents=True)
            with patch.object(service, "_call_gemini", side_effect=RuntimeError("boom")):
                result = service._write_youtube_files(run_dir, self.context(), "ig summary")
            self.assertEqual("ig summary", result)
            self.assertEqual("ig summary", (run_dir / "ai" / "youtube_description.txt").read_text(encoding="utf-8"))

    def test_title_is_capped_on_a_word_boundary(self) -> None:
        with TemporaryDirectory() as tmp:
            title = self.make_service(tmp)._youtube_title("word " * 40)
            self.assertLessEqual(len(title), 100)
            self.assertTrue(title.endswith("word"))
            self.assertEqual("Sample clip", self.make_service(tmp)._youtube_title("  "))

    def test_instagram_top_mode_generates_youtube_files_without_youtube_slot(self) -> None:
        with TemporaryDirectory() as tmp:
            prompts = Path(tmp) / "prompts"
            prompts.mkdir()
            (prompts / "youtube_description.txt").write_text("x", encoding="utf-8")
            for mode, expected in (("instagram_top", True), ("shared", False)):
                service = ClipAIService(AppConfig(
                    queue_dir=Path(tmp), google_api_key="k", prompts_dir=prompts,
                    gemini_model="m", timeout_seconds=30, timezone_name="America/New_York", youtube_selection_mode=mode,
                ))
                run_dir = Path(tmp) / f"run_{mode}"
                (run_dir / "source").mkdir(parents=True)
                (run_dir / "source" / "m.json").write_text("{}", encoding="utf-8")
                context = {"caption": "c", "transcript": "t", "context_sufficient": True, "hashtags": []}
                with patch.object(service, "_ready_items", return_value=[run_dir]), \
                     patch.object(service, "_analyze_visual", return_value={}), \
                     patch.object(service, "_analyze_clip_context", return_value=context), \
                     patch.object(service, "_generate_summary", return_value="s"), \
                     patch("clipai.service.read_slot_platforms", return_value=["instagram"]), \
                     patch.object(service, "_write_youtube_files", return_value="d") as write:
                    service.process_once()
                self.assertEqual(expected, write.called, mode)


class OnScreenCaptionTests(PostgresStateTests):
    def make_service(self, root: Path) -> ClipAIService:
        return ClipAIService(AppConfig(
            queue_dir=root, google_api_key="k",
            prompts_dir=APP_ROOT / "ai-prompt",
            gemini_model="m", timeout_seconds=30, timezone_name="America/New_York",
            streamer_name="N3on", youtube_selection_mode="instagram_top",
        ))

    def test_existing_caption_call_extracts_text_without_an_extra_call(self):
        with TemporaryDirectory() as tmp:
            service = self.make_service(Path(tmp))
            frames = [Path(tmp) / "reference_frame_1.jpg"]
            payload = {
                "has_caption": True, "caption_position": "TOP",
                "confidence": 0.95, "text_bands": [{"top": 0.1, "bottom": 0.2}],
                "on_screen_caption": "  N3on meets Kai at the event  ",
            }
            with patch.object(service, "_collect_source_frames", return_value=frames), \
                 patch.object(service, "_call_gemini", return_value=payload) as call:
                result = service._detect_caption_position({"text": "#n3on"}, run_dir=Path(tmp))
            self.assertEqual("N3on meets Kai at the event", result["on_screen_caption"])
            self.assertEqual("TOP", result["caption_position"])
            call.assert_called_once()
            self.assertEqual(frames, call.call_args.kwargs["image_paths"])
            self.assertIn("on_screen_caption", call.call_args.kwargs["response_schema"]["required"])
            self.assertIn("never guess missing words", call.call_args.args[0])

    def test_absent_unreadable_or_low_confidence_text_is_empty(self):
        with TemporaryDirectory() as tmp:
            service = self.make_service(Path(tmp))
            base = {
                "has_caption": True, "caption_position": "TOP",
                "confidence": 0.9, "on_screen_caption": "visible text",
            }
            for changes, frames in [
                ({"has_caption": False}, [Path("frame.jpg")]),
                ({"confidence": 0.49}, [Path("frame.jpg")]),
                ({"caption_position": "NONE"}, [Path("frame.jpg")]),
                ({"on_screen_caption": ""}, [Path("frame.jpg")]),
                ({"on_screen_caption": None}, [Path("frame.jpg")]),
                ({}, []),
            ]:
                with self.subTest(changes=changes, frames=frames), \
                     patch.object(service, "_collect_source_frames", return_value=frames), \
                     patch.object(service, "_call_gemini", return_value={**base, **changes}):
                    result = service._detect_caption_position({})
                self.assertEqual("", result["on_screen_caption"])

    def test_hashtag_only_post_uses_visual_text_through_context_and_generators(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            service = self.make_service(root)
            run = root / "run"
            (run / "source").mkdir(parents=True)
            (run / "source" / "m.json").write_text(json.dumps({"text": "#n3on"}), encoding="utf-8")
            text = "N3on meets Kai at the event"
            with patch.object(service, "_analyze_visual", return_value={
                "has_caption": True, "caption_position": "TOP", "on_screen_caption": text,
            }), patch.object(service, "_call_gemini", side_effect=[
                {"transcript": "hello", "context_sufficient": True, "person_hashtags": ["Kai"]},
                {"text": "Instagram summary"},
                {"text": "N3on MEETS Kai"},
            ]) as call:
                self.assertTrue(service.process_once())
            self.assertEqual(3, call.call_count)
            for args in call.call_args_list:
                prompt = args.args[0]
                self.assertIn(text, prompt)
                self.assertNotIn("__ON_SCREEN_CAPTION__", prompt)
            self.assertIn("No caption provided.", call.call_args_list[0].args[0])
            analysis = json.loads((run / "ai" / "analysis.json").read_text(encoding="utf-8"))
            self.assertEqual(text, analysis["on_screen_caption"])
            self.assertEqual(["kai"], analysis["hashtags"])
            self.assertEqual("N3on MEETS Kai", (run / "ai" / "youtube_description.txt").read_text(encoding="utf-8"))
            self.assertEqual("#n3on", json.loads((run / "source" / "m.json").read_text())["text"])

    def test_all_prompt_builders_keep_original_text_and_fill_optional_context(self):
        with TemporaryDirectory() as tmp:
            service = self.make_service(Path(tmp))
            caption = "Original TikTok caption"
            text = "Readable on-screen title"
            prompts = [
                service._build_context_prompt(caption, text),
                service._build_summary_prompt(caption, "audio transcript", True, text),
                service._build_youtube_prompt(caption, "audio transcript", True, text),
            ]
            for prompt in prompts:
                self.assertIn(text, prompt)
                self.assertNotIn("__ON_SCREEN_CAPTION__", prompt)
            self.assertIn(caption, prompts[0])
            self.assertIn(caption, prompts[1])
            self.assertIn(caption, prompts[2])
            streamer_prompt = service._build_summary_prompt(caption, "audio transcript", False, text)
            self.assertNotIn(text, streamer_prompt)
            self.assertNotIn("__ON_SCREEN_CAPTION__", streamer_prompt)
            self.assertIn("None detected.", service._build_youtube_prompt(caption, "", False))


if __name__ == "__main__":
    unittest.main()
