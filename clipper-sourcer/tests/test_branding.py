from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from clipsourcer.models import ClipCandidate
from clipsourcer.service import ClipSourcerService
from test_scoring import build_config
from common.creators import Creator
from common.job import job


class BrandingAdmissionTests(unittest.TestCase):
    def setUp(self):
        self.caches = {}
        self.attempted = {}

        def reserve(account, creator, clip_id):
            ids = self.attempted.setdefault((account, creator), set())
            if clip_id in ids:
                return False
            ids.add(clip_id)
            return True

        def save(account, creator, payload):
            self.caches[(account, creator)] = payload

        self.enterContext(job("sample"))
        queue_state_writer = patch("common.run_state_store.save_queue_state")
        queue_state_mock = queue_state_writer.start()
        self.addCleanup(queue_state_writer.stop)
        self.queue_state_writer = queue_state_mock
        patches = (
            patch("clipsourcer.service.candidate_store.load_attempted_ids",
                  side_effect=lambda account, creator: set(self.attempted.get((account, creator), set()))),
            patch("clipsourcer.service.candidate_store.reserve_candidate", side_effect=reserve),
            patch("clipsourcer.service.candidate_store.load_candidate_cache",
                  side_effect=lambda account, creator: self.caches.get((account, creator))),
            patch("clipsourcer.service.candidate_store.save_candidate_cache", side_effect=save),
            patch("clipsourcer.service.load_seen_ids", return_value=set()),
            patch("clipsourcer.service.record_post"),
            patch("common.run_state_store.load_stage_state", return_value={
                "phase": "scheduled", "creator": "navaeh", "creator_name": "Nevaeh",
                "scheduled_for": "2026-10-17T19:00:00-04:00", "platforms": ["instagram"],
                "airflow_run_id": "sample-instagram-000",
            }),
            patch("common.run_state_store.save_stage_state"),
        )
        for item in patches:
            item.start()
            self.addCleanup(item.stop)

    def candidate(self, name):
        return ClipCandidate.from_item({
            "id": name, "text": "sample", "createTimeISO": datetime.now(timezone.utc).isoformat(),
            "playCount": 200000, "webVideoUrl": f"https://example.com/{name}",
            "authorMeta": {"name": "sample"},
        })

    def _service(self, tmp, *, branding_check, **config):
        config = build_config(
            Path(tmp) / "queue", require_source_kick_branding=True, download_video_files=True, **config,
        )
        service = ClipSourcerService(config, branding_check=branding_check)
        service._creator = {"name": "creator", "display_name": "Creator"}
        return service

    def _attempt(self, service, names):
        downloaded = []

        def download(config, candidate):
            downloaded.append(candidate.clip_id)
            config.output_dir.mkdir(parents=True, exist_ok=True)
            path = config.output_dir / f"{candidate.clip_id}.mp4"
            path.write_bytes(b"video")
            return path

        service.fetch_items = lambda config: [self.candidate(name).raw_payload for name in names]
        with patch("clipsourcer.service.download_video_file", side_effect=download):
            outcome = service._attempt_sourcing({})
        return outcome, downloaded

    def test_screening_stops_at_the_first_branded_clip(self):
        with TemporaryDirectory() as tmp:
            service = self._service(tmp, branding_check=lambda path, manifest: manifest["id"] != "bad")
            outcome, downloaded = self._attempt(service, ["bad", "good", "spare", "another"])
            self.assertEqual(outcome.status, "sourced")
            self.assertEqual(len(downloaded), len(set(downloaded)))
            self.assertLessEqual(len(downloaded), 2)
            self.assertNotEqual(outcome.result.downloaded_video_path.stem, "bad")
            self.assertFalse((service.config.output_dir / "bad.mp4").exists())
            cached = [item["id"] for item in self.caches[("sample", "creator")]["items"]]
            self.assertFalse(set(cached) & set(downloaded))
            self.assertEqual(len(cached), 4 - len(downloaded))

    def test_optional_branding_does_not_screen(self):
        with TemporaryDirectory() as tmp:
            service = self._service(tmp, branding_check=lambda *_: self.fail("screened"))
            service.config = replace(service.config, require_source_kick_branding=False)
            outcome, downloaded = self._attempt(service, ["unbranded"])
            self.assertEqual(outcome.status, "sourced")
            self.assertEqual(downloaded, ["unbranded"])

    def test_detector_errors_do_not_admit_or_permanently_reject_candidates(self):
        def unavailable(*_):
            raise RuntimeError("unavailable")

        with TemporaryDirectory() as tmp:
            service = self._service(tmp, branding_check=unavailable)
            with self.assertRaisesRegex(RuntimeError, "unavailable"):
                self._attempt(service, ["clip", "second", "third"])
            self.assertEqual(self.attempted.get(("sample", "creator"), set()), set())
            self.assertEqual(list(service.config.output_dir.glob("*.mp4")), [])

    def test_one_unscreenable_clip_does_not_block_the_others(self):
        def check(path, manifest):
            if manifest["id"] == path.stem and path.stem == "slideshow":
                raise RuntimeError("no frames")
            return True

        with TemporaryDirectory() as tmp:
            service = self._service(tmp, branding_check=check)
            with patch("clipsourcer.service.rank_candidates", side_effect=lambda items, **_: [(c, 1.0) for c in items]):
                outcome, downloaded = self._attempt(service, ["slideshow", "good"])
            self.assertEqual(downloaded, ["slideshow", "good"])
            self.assertEqual(outcome.status, "sourced")
            self.assertEqual(self.attempted[("sample", "creator")], {"good"})

    def test_time_budget_stops_screening_and_keeps_candidates_cached(self):
        with TemporaryDirectory() as tmp:
            service = self._service(tmp, branding_check=lambda *_: False)
            service._deadline = 0.0
            outcome, downloaded = self._attempt(service, ["one", "two"])
            self.assertEqual(outcome.status, "no_match")
            self.assertIn("time budget", outcome.reason)
            self.assertEqual(downloaded, [])
            self.assertEqual(self.attempted.get(("sample", "creator"), set()), set())

    def test_branding_policy_invalidates_old_cache_scope(self):
        with TemporaryDirectory() as tmp:
            service = ClipSourcerService(build_config(Path(tmp)))
            before = service._candidate_cache_scope()
            service.config = replace(service.config, require_source_kick_branding=True)
            self.assertNotEqual(before, service._candidate_cache_scope())

    def test_scheduled_creator_is_screened_and_snapshotted(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            creators = (
                Creator("n3on", 2, 1, {"STREAMER_NAME": "N3on", "SOURCE_HASHTAG": "n3on", "REQUIRE_SOURCE_KICK_BRANDING": "false"}),
                Creator("navaeh", 2, 1, {"STREAMER_NAME": "Nevaeh", "SOURCE_HASHTAG": "nevaehakira", "REQUIRE_SOURCE_KICK_BRANDING": "true"}),
            )
            config = build_config(root, creators=creators, download_video_files=True)
            config.output_dir.mkdir()
            raw = [self.candidate(name).raw_payload for name in ("bad", "good", "reserve")]
            fetched = []

            def fetch(effective):
                fetched.append(effective.source_hashtag)
                return raw

            def download(effective, candidate):
                effective.output_dir.mkdir(parents=True, exist_ok=True)
                path = effective.output_dir / f"{candidate.clip_id}.mp4"
                path.write_bytes(b"video")
                return path

            service = ClipSourcerService(
                config, fetch_items=fetch, branding_check=lambda _, manifest: manifest["id"] != "bad",
            )
            with patch("clipsourcer.service.download_video_file", side_effect=download):
                outcome = service.run_once()
            self.assertEqual(outcome.status, "sourced")
            self.assertEqual(fetched, ["nevaehakira"])
            self.assertNotEqual(outcome.result.downloaded_video_path.stem, "bad")
            self.assertNotIn("bad", [item["id"] for item in self.caches[("sample", "navaeh")]["items"]])
            payload = self.queue_state_writer.call_args.args[3]
            self.assertEqual(payload["creator_snapshot"]["name"], "navaeh")
            self.assertEqual(payload["creator_snapshot"]["display_name"], "Nevaeh")
            self.assertEqual(payload["run_reporting"]["airflow_run_id"], "sample-instagram-000")
            run_dir = outcome.result.manifest_path.parent.parent
            self.assertFalse((run_dir / "queue_state.json").exists())
            self.assertFalse((run_dir / "creator.json").exists())
            self.assertFalse((run_dir / "reporting.json").exists())
            self.assertIn(("sample", "navaeh"), self.caches)
