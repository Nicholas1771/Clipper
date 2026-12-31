from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import re
import sys
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch
import uuid

ROOT = Path(__file__).resolve().parents[2]
for source in ("clipper-common", "clipper-scheduler", "clipper-sourcer", "clipper-ai", "clipper-editor", "clipper-publisher"):
    sys.path.insert(0, str(ROOT / source / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import clipper_platform_plan as planning
import clipper_platform_activation as activation
import clipper_platform_scheduler as scheduler
import clipper_staged_pipeline as staged
import clipper_state
from common import run_store
from test_clipper_state import valid_config


@unittest.skipUnless(os.environ.get("CLIPPER_TEST_DATABASE"), "Requires an isolated PostgreSQL test database")
class PlatformPostgresIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        database = os.environ["CLIPPER_TEST_DATABASE"]
        if not re.fullmatch(r"clipper_platform_test_[a-f0-9]{32}", database):
            raise RuntimeError("Integration tests require a uniquely named disposable database.")
        if os.environ.get("CLIPPER_STATE_DB") != database:
            raise RuntimeError("The state connection is not pointed at the disposable test database.")

    def setUp(self):
        self.account = "test" + uuid.uuid4().hex[:12]
        self.now = datetime.now(timezone.utc).replace(hour=12, minute=0, second=0, microsecond=0)
        secrets = patch("common.runtime.load_secrets", return_value={})
        secrets.start()
        self.addCleanup(secrets.stop)
        self.register_account()

    def plan(self, platform: str, offset: int) -> dict:
        day = self.now.date()
        key = f"{platform}-000"
        return {
            "account_id": self.account, "platform": platform, "day": day.isoformat(), "timezone": "UTC",
            "slots": [{
                "run_id": f"{self.account}-{day:%Y%m%d}-{key}", "slot_key": key,
                "slot_at": (self.now + timedelta(minutes=offset)).isoformat(), "kind": "clip",
                "platform": platform, "creator_id": "creator", "creator_name": "Creator",
            }],
        }

    def test_simultaneous_generators_keep_exactly_one_plan(self):
        plans = [self.plan("instagram", 1), self.plan("instagram", 2)]
        barrier = threading.Barrier(2)

        def persist(plan):
            barrier.wait(timeout=10)
            return planning.persist_platform_plan(plan)

        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(executor.map(persist, plans))
        self.assertEqual(results[0], results[1])
        connection = clipper_state.connect_state_db()
        try:
            with connection.cursor() as cursor:
                cursor.execute(
                    "SELECT slot_at, count(*) FROM clipper.clip WHERE account_id=%s GROUP BY slot_at",
                    (self.account,),
                )
                rows = cursor.fetchall()
            self.assertEqual(1, len(rows))
            self.assertEqual(1, rows[0][1])
            self.assertEqual(datetime.fromisoformat(results[0]["slots"][0]["slot_at"]), rows[0][0])
        finally:
            connection.close()

    def test_failed_youtube_preparation_closes_only_due_youtube_slots(self):
        self.now = datetime.now(timezone.utc).replace(microsecond=0)
        due, instagram = self.plan("youtube", -5), self.plan("instagram", -6)
        planning.persist_platform_plan(due)
        planning.persist_platform_plan(instagram)
        self.assertEqual(1, clipper_state.fail_unprepared_youtube_slots(self.account, "preparation failed"))
        run = clipper_state.get_clip_run(due["slots"][0]["run_id"])
        self.assertEqual(("failed", "preparation failed"), (run["stage"], run["error"]))
        self.assertEqual("pending", clipper_state.get_clip_run(instagram["slots"][0]["run_id"])["stage"])

        self.account = "test" + uuid.uuid4().hex[:12]
        planning.persist_platform_plan(self.plan("youtube", 5))
        self.assertEqual(0, clipper_state.fail_unprepared_youtube_slots(self.account, "preparation failed"))

    def test_account_claims_are_serial_and_execution_owned(self):
        first = self.plan("instagram", 1)
        second = self.plan("youtube", 2)
        planning.persist_platform_plan(first)
        planning.persist_platform_plan(second)
        first_id = first["slots"][0]["run_id"]
        second_id = second["slots"][0]["run_id"]
        connection = clipper_state.connect_state_db()
        try:
            with connection:
                with connection.cursor() as cursor:
                    cursor.execute(
                        "UPDATE clipper.clip SET stage='queued' WHERE run_id IN (%s,%s)",
                        (first_id, second_id),
                    )
        finally:
            connection.close()
        owner = "a" * 64
        self.assertEqual("source", staged.claim_stage_run(first_id, self.account, "instagram", owner)["stage"])
        staged.assert_stage_owner(first_id, owner, "source")
        with self.assertRaisesRegex(RuntimeError, "different Airflow execution"):
            staged.assert_stage_owner(first_id, "b" * 64, "source")
        with self.assertRaisesRegex(RuntimeError, "already has active"):
            staged.claim_stage_run(second_id, self.account, "youtube", "b" * 64)

    def test_source_retry_boundary_uses_persisted_claim_and_failure_state(self):
        self.register_account()
        run_id = self.queued_run()
        with patch.object(clipper_state, "_platform_worker_units_inactive", return_value=True), \
             patch.object(staged, "_source_clip", side_effect=RuntimeError("source failed")), \
             self.assertLogs(staged.logger, level="ERROR"):
            self.assertTrue(clipper_state.source_retry_is_safe(run_id, self.account, "instagram"))
            with self.assertRaisesRegex(RuntimeError, "source failed"):
                staged.execute_stage(run_id, self.account, "instagram", "source", "a" * 64)
            self.assertEqual("failed", clipper_state.get_clip_run(run_id)["stage"])
            self.assertFalse(clipper_state.source_retry_is_safe(run_id, self.account, "instagram"))
            clipper_state.update_clip_run(run_id, stage="publish_uncertain")
            self.assertFalse(clipper_state.source_retry_is_safe(run_id, self.account, "instagram"))

    def test_missing_instagram_media_setup_cannot_create_an_uncertain_publish(self):
        self.register_account()
        run_id = self.queued_run()
        config = SimpleNamespace(
            media_base_url="", s3_bucket_name="", s3_region="", r2_account_id="",
            r2_access_key_id="", r2_secret_access_key="", r2_bucket_name="", r2_public_base_url="",
        )
        with patch("clippublisher.config.AppConfig.from_runtime", return_value=config), \
             self.assertLogs(staged.logger, level="ERROR"):
            with self.assertRaisesRegex(ValueError, "public media URL or remote media storage"):
                staged.execute_stage(run_id, self.account, "instagram", "source", "a" * 64)
        run = clipper_state.get_clip_run(run_id)
        self.assertEqual(("failed", None), (run["stage"], run["source_clip_id"]))

    def test_a_run_records_every_clip_it_tries_and_no_clip_is_used_twice(self):
        run_id = self.queued_run()

        def source(clip_id):
            return {"source_clip_id": clip_id, "source_clip_view_count": 10, "viral_score": 1.5}

        self.assertTrue(run_store.claim_clip(run_id, source("a")))
        run_store.reject_clip(run_id, source("a"), "Video download failed")
        run_store.reject_clip(run_id, source("b"), "Required source Kick branding is absent.")
        self.assertTrue(run_store.claim_clip(run_id, source("c")))
        self.assertTrue(run_store.claim_clip(run_id, source("d")))
        other = self.queued_run()
        for clip_id in "abcd":
            self.assertFalse(run_store.claim_clip(other, source(clip_id)))
        self.assertEqual({"a", "b", "c", "d"}, run_store.used_clip_ids(self.account))
        clipper_state.update_clip_run(run_id, stage="failed")
        connection = clipper_state.connect_state_db()
        try:
            with connection, connection.cursor() as cursor:
                cursor.execute(
                    "SELECT source_clip_id, stage, rejection_reason, source_clip_view_count FROM clipper.clip "
                    "WHERE run_id = %s ORDER BY id", (run_id,),
                )
                rows = cursor.fetchall()
        finally:
            connection.close()
        self.assertEqual([
            ("d", "failed", None, 10),
            ("a", "rejected", "Video download failed", 10),
            ("b", "rejected", "Required source Kick branding is absent.", 10),
            ("c", "rejected", "Sourcing was interrupted before this clip was saved.", 10),
        ], rows)

    def test_replay_clips_are_assigned_to_the_days_slots(self):
        day = self.now.date()
        posted = self.queued_run()
        run_store.claim_clip(posted, {"source_clip_id": "clip-1", "source_clip_view_count": 5000})
        clipper_state.update_clip_run(posted, stage="published")
        plan = self.plan("youtube", 1)
        first = plan["slots"][0]
        first.update(kind="youtube_replay", creator_id="", creator_name="")
        second = dict(first, run_id=f"{self.account}-{day:%Y%m%d}-youtube-001", slot_key="youtube-001",
                      slot_at=(self.now + timedelta(minutes=30)).isoformat())
        plan["slots"].append(second)
        planning.persist_platform_plan(plan)
        pick = {"clip_id": "clip-1", "queue_run_dir": "/queue/Archive/item", "creator_id": "creator",
                "creator_name": "Creator"}

        run_store.assign_replay_clips({first["run_id"]: pick, second["run_id"]: None})
        assigned, skipped = run_store.replay_runs(self.account, day)
        self.assertEqual(("pending", "clip-1", "Creator", 5000), (
            assigned["stage"], assigned["source_clip_id"], assigned["creator_name"],
            assigned["source_clip_view_count"],
        ))
        self.assertEqual(("skipped", None), (skipped["stage"], skipped["source_clip_id"]))
        self.assertEqual({}, run_store.folder_runs(self.account))
        self.assertEqual([], run_store.used_youtube_runs(self.account))
        clipper_state.update_clip_run(first["run_id"], stage="published")
        self.assertEqual(["clip-1"], [run["source_clip_id"] for run in run_store.used_youtube_runs(self.account)])
        run_store.release_clip(first["run_id"])
        self.assertIsNone(run_store.get_run(first["run_id"])["source_clip_id"])

    def test_simultaneous_claims_have_only_one_owner(self):
        run_id = clipper_state.create_ad_hoc_clip_run(
            account_id=self.account, local_date=self.now.date(), slot_at=self.now,
            creator_id="creator", creator_name="Creator", platform="instagram",
        )
        barrier = threading.Barrier(2)

        def claim(owner):
            barrier.wait(timeout=10)
            try:
                staged.claim_stage_run(run_id, self.account, "instagram", owner)
                return owner
            except RuntimeError:
                return None

        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(executor.map(claim, ("a" * 64, "b" * 64)))
        winners = [owner for owner in results if owner is not None]
        self.assertEqual(1, len(winners))
        staged.assert_stage_owner(run_id, winners[0], "source")

    def test_different_creators_claim_independent_pipelines(self):
        connection = clipper_state.connect_state_db()
        try:
            with connection, connection.cursor() as cursor:
                cursor.execute(
                    "INSERT INTO clipper.creator "
                    "(creator_id, streamer_name, streamer_hashtag, source_hashtags, lookback_hours, "
                    "minimum_view_count, require_source_kick_branding) "
                    "VALUES ('other', 'Other', 'other', ARRAY['sample'], 4, 0, false) "
                    "ON CONFLICT (creator_id) DO NOTHING"
                )
                cursor.execute(
                    "INSERT INTO clipper.account_creator_flow "
                    "(account_id, creator_id, instagram_posts_per_day, youtube_posts_per_day) "
                    "VALUES (%s, 'other', 1, 0)",
                    (self.account,),
                )
        finally:
            connection.close()
        first = clipper_state.create_ad_hoc_clip_run(
            account_id=self.account, local_date=self.now.date(), slot_at=self.now,
            creator_id="creator", creator_name="Creator", platform="instagram",
        )
        second = clipper_state.create_ad_hoc_clip_run(
            account_id=self.account, local_date=self.now.date(), slot_at=self.now,
            creator_id="other", creator_name="Other", platform="instagram",
        )
        self.assertEqual("source", staged.claim_stage_run(
            first, self.account, "instagram", "a" * 64,
        )["stage"])
        self.assertEqual("source", staged.claim_stage_run(
            second, self.account, "instagram", "b" * 64,
        )["stage"])

    def test_dispatch_returns_one_due_run_per_creator(self):
        connection = clipper_state.connect_state_db()
        try:
            with connection, connection.cursor() as cursor:
                cursor.execute(
                    "INSERT INTO clipper.creator "
                    "(creator_id, streamer_name, streamer_hashtag, source_hashtags, lookback_hours, "
                    "minimum_view_count, require_source_kick_branding) "
                    "VALUES ('other', 'Other', 'other', ARRAY['sample'], 4, 0, false) "
                    "ON CONFLICT (creator_id) DO NOTHING"
                )
                cursor.execute(
                    "INSERT INTO clipper.account_creator_flow "
                    "(account_id, creator_id, instagram_posts_per_day, youtube_posts_per_day) "
                    "VALUES (%s, 'other', 1, 0)",
                    (self.account,),
                )
        finally:
            connection.close()
        plan = self.plan("instagram", -1)
        first = plan["slots"][0]
        second = dict(
            first, run_id=f"{self.account}-{self.now:%Y%m%d}-instagram-001",
            slot_key="instagram-001", creator_id="other", creator_name="Other",
            slot_at=(self.now + timedelta(seconds=30)).isoformat(),
        )
        plan["slots"].append(second)
        planning.persist_platform_plan(plan)
        dispatched = scheduler.dispatch_one(
            self.account, "instagram", self.now + timedelta(minutes=1),
        )
        self.assertEqual({first["run_id"], second["run_id"]}, {item["run_id"] for item in dispatched})

    def register_account(self):
        config = valid_config()
        config["creators"][0]["creator_id"] = "creator"
        clipper_state.register_new_account({
            **config, "account_id": self.account,
            "instagram_account_name": f"ig_{self.account}", "youtube_account_name": f"yt_{self.account}",
        })
        connection = clipper_state.connect_state_db()
        try:
            with connection, connection.cursor() as cursor:
                cursor.execute("UPDATE clipper.account SET status = 'active' WHERE account_id = %s", (self.account,))
        finally:
            connection.close()

    def test_cutover_starts_on_next_local_day_without_touching_today(self):
        self.register_account()
        configs = {self.account: MagicMock(timezone_name="UTC")}
        with patch.object(activation, "selected_accounts", return_value=[self.account]), \
             patch.object(activation, "account_configs", return_value=configs):
            result = activation.schedule_cutover(self.account, self.now)
        tomorrow = self.now.date() + timedelta(days=1)
        self.assertEqual(tomorrow.isoformat(), result[0]["start_date"])
        self.assertFalse(clipper_state.platform_workflows_active(self.account, self.now.date()))
        self.assertTrue(clipper_state.platform_workflows_active(self.account, tomorrow))
        with patch.object(activation, "selected_accounts", return_value=[self.account]), \
             patch.object(activation, "account_configs", return_value=configs):
            self.assertEqual(result, activation.schedule_cutover(self.account, self.now))

    def test_failed_execution_only_finalizes_its_own_stopped_worker(self):
        run_id = self.queued_run()
        staged.claim_stage_run(run_id, self.account, "instagram", "a" * 64)
        with patch.object(clipper_state, "_platform_worker_units_inactive", return_value=True):
            self.assertFalse(clipper_state.finalize_failed_platform_run(run_id, "b" * 64))
        with patch.object(clipper_state, "_platform_worker_units_inactive", return_value=False):
            with self.assertRaisesRegex(RuntimeError, "still active"):
                clipper_state.finalize_failed_platform_run(run_id, "a" * 64)
        self.assertEqual("source", clipper_state.get_clip_run(run_id)["stage"])
        clipper_state.update_clip_run(run_id, stage="publishing")
        with patch.object(clipper_state, "_platform_worker_units_inactive", return_value=True):
            self.assertTrue(clipper_state.finalize_failed_platform_run(run_id, "a" * 64))
            self.assertFalse(clipper_state.finalize_failed_platform_run(run_id, "a" * 64))
        self.assertEqual("publish_uncertain", clipper_state.get_clip_run(run_id)["stage"])

    def test_failed_execution_does_not_finalize_without_worker_evidence(self):
        run_id = self.queued_run()
        owner = "a" * 64
        staged.claim_stage_run(run_id, self.account, "instagram", owner)
        with patch.object(clipper_state, "_platform_worker_units_inactive", side_effect=RuntimeError("uninspectable")):
            with self.assertRaisesRegex(RuntimeError, "uninspectable"):
                clipper_state.finalize_failed_platform_run(run_id, owner)
        self.assertEqual("source", clipper_state.get_clip_run(run_id)["stage"])
        with patch.object(clipper_state, "_platform_worker_units_inactive", return_value=True):
            self.assertTrue(clipper_state.finalize_failed_platform_run(run_id, owner))
            self.assertFalse(clipper_state.finalize_failed_platform_run(run_id, owner))
        self.assertEqual("failed", clipper_state.get_clip_run(run_id)["stage"])
        with self.assertRaisesRegex(RuntimeError, "no longer ready"):
            staged.assert_stage_owner(run_id, owner, "source")

    def test_confirmed_publish_is_final(self):
        run_id = self.queued_run()
        owner = "a" * 64
        staged.claim_stage_run(run_id, self.account, "instagram", owner)
        clipper_state.update_clip_run(run_id, stage="publisher")
        run_store.begin_publish(self.account, run_id, owner, "clip-1", "/queue/item")
        with self.assertRaisesRegex(RuntimeError, "already has active"):
            staged.claim_stage_run(self.queued_run(), self.account, "instagram", "b" * 64)
        run_store.confirm_publish(self.account, run_id, owner, "clip-1")
        run = clipper_state.get_clip_run(run_id)
        self.assertEqual(("published", "clip-1"), (run["stage"], run["source_clip_id"]))
        self.assertIsNotNone(run["published_at"])
        self.assertIn("clip-1", run_store.used_clip_ids(self.account))
        with patch.object(clipper_state, "_platform_worker_units_inactive", return_value=True):
            self.assertFalse(clipper_state.finalize_failed_platform_run(run_id, owner))
        self.assertEqual("published", clipper_state.get_clip_run(run_id)["stage"])

    def queued_run(self) -> str:
        return clipper_state.create_ad_hoc_clip_run(
            account_id=self.account, local_date=self.now.date(), slot_at=self.now,
            creator_id="creator", creator_name="Creator", platform="instagram",
        )

    def test_cutover_refuses_unreconciled_uploads(self):
        self.register_account()
        run_id = self.queued_run()
        clipper_state.update_clip_run(run_id, stage="publish_uncertain")
        with patch.object(activation, "selected_accounts", return_value=[self.account]), \
             patch.object(activation, "account_configs",
                          return_value={self.account: MagicMock(timezone_name="UTC")}):
            with self.assertRaisesRegex(RuntimeError, "unresolved publish outcome"):
                activation.schedule_cutover(self.account, self.now)
            self.assertFalse(clipper_state.platform_workflows_active(self.account, self.now.date() + timedelta(days=1)))
            result = activation.schedule_cutover(self.account, self.now, allow_uncertain=True)
        self.assertTrue(result[0]["unresolved_publish_outcomes"])
        self.assertTrue(clipper_state.platform_workflows_active(self.account, self.now.date() + timedelta(days=1)))
        self.assertEqual("publish_uncertain", clipper_state.get_clip_run(run_id)["stage"])

    def test_staged_pipeline_advances_one_owned_run(self):
        self.register_account()
        plan = self.plan("instagram", 0)
        plan["slots"][0]["slot_at"] = datetime.now(timezone.utc).isoformat()
        planning.persist_platform_plan(plan)
        run_id = plan["slots"][0]["run_id"]
        connection = clipper_state.connect_state_db()
        try:
            with connection:
                with connection.cursor() as cursor:
                    cursor.execute("UPDATE clipper.clip SET stage='queued' WHERE run_id=%s", (run_id,))
        finally:
            connection.close()

        with tempfile.TemporaryDirectory() as directory:
            queue_dir = Path(directory) / "queue"
            run_dir = queue_dir / "item"
            run_dir.mkdir(parents=True)

            def source(run, runtime):
                clipper_state.update_clip_run(run["run_id"], stage="ai", queue_run_dir=str(run_dir))
                return run_dir

            def ai(run, runtime, path):
                self.assertEqual(run_dir, path)
                clipper_state.update_clip_run(run["run_id"], stage="editor")

            def publish(run, runtime, path, owner):
                self.assertEqual(run_dir, path)
                run_store.begin_publish(self.account, run["run_id"], owner, "clip-1", str(path))
                run_store.confirm_publish(self.account, run["run_id"], owner, "clip-1")
                clipper_state.update_clip_run(run["run_id"], stage="published")

            runtime = SimpleNamespace(account_name="Sample", queue_dir=queue_dir)
            with patch.object(staged, "load_runtime", return_value=runtime), \
                 patch.object(staged, "_source_clip", side_effect=source), \
                 patch.object(staged, "_ai_clip", side_effect=ai), \
                 patch.object(staged, "_edit_clip"), \
                 patch.object(staged, "_publish_clip", side_effect=publish):
                for stage in ("source", "ai", "editor", "publisher"):
                    staged.execute_stage(run_id, self.account, "instagram", stage, "a" * 64)
        self.assertEqual("published", clipper_state.get_clip_run(run_id)["stage"])


if __name__ == "__main__":
    unittest.main()
