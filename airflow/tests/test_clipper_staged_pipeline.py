from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parents[2]
for name in ("clipper-common", "clipper-sourcer", "clipper-ai", "clipper-editor", "clipper-publisher"):
    sys.path.insert(0, str(ROOT / name / "src"))
sys.path.insert(0, str(ROOT / "airflow"))

import clipper_staged_pipeline as staged

OWNER = "a" * 64
RUNTIME = SimpleNamespace(account_name="Sample", queue_dir=Path("queue"))


def clip_run(stage="source", status="running"):
    return {
        "run_id": "sample-clip", "account_id": "sample", "platforms": ["instagram"],
        "slot_key": "instagram-000",
        "status": status, "stage": stage, "kind": "clip",
        "slot_at": datetime.now(timezone.utc), "queue_run_dir": str(Path("queue") / "item"),
    }


class StagedPipelineTests(unittest.TestCase):
    def test_refuses_to_repeat_a_completed_publish(self):
        run = clip_run("complete", "success")
        with patch.object(staged, "get_clip_run", return_value=run), \
             patch.object(staged, "_publish_clip") as publish:
            with self.assertRaisesRegex(RuntimeError, "Cannot execute publisher"):
                staged.execute_stage(run["run_id"], "sample", "instagram", "publisher", OWNER)
        publish.assert_not_called()

    def test_skipped_run_does_not_execute_downstream_stages(self):
        run = clip_run("complete", "skipped")
        with patch.object(staged, "get_clip_run", return_value=run), \
             patch.object(staged, "load_runtime") as load:
            self.assertEqual("skipped", staged.execute_stage(run["run_id"], "sample", "instagram", "ai", OWNER))
        load.assert_not_called()

    def test_platform_mismatch_is_rejected_before_claim(self):
        run = clip_run()
        with patch.object(staged, "get_clip_run", return_value=run), \
             patch.object(staged, "claim_stage_run") as claim:
            with self.assertRaisesRegex(ValueError, "requested account and platform"):
                staged.execute_stage(run["run_id"], "sample", "youtube", "source", OWNER)
        claim.assert_not_called()

    def test_legacy_run_is_rejected_before_claim(self):
        run = clip_run()
        run["slot_key"] = "adhoc-123"
        with patch.object(staged, "get_clip_run", return_value=run), \
             patch.object(staged, "claim_stage_run") as claim:
            with self.assertRaisesRegex(ValueError, "Legacy runs"):
                staged.execute_stage(run["run_id"], "sample", "instagram", "source", OWNER)
        claim.assert_not_called()

    def test_source_failure_marks_run_failed(self):
        run = clip_run()
        with patch.object(staged, "get_clip_run", return_value=run), \
             patch.object(staged, "claim_stage_run", return_value=run), \
             patch.object(staged, "load_runtime", return_value=RUNTIME), \
             patch.object(staged, "_source_clip", side_effect=RuntimeError("source failed")), \
             patch.object(staged, "update_clip_run") as update, \
             self.assertLogs(staged.logger, level="ERROR"):
            with self.assertRaisesRegex(RuntimeError, "source failed"):
                staged.execute_stage(run["run_id"], "sample", "instagram", "source", OWNER)
        self.assertEqual("failed", update.call_args.kwargs["status"])

    def test_expired_sourced_run_can_resume_processing(self):
        run = clip_run()
        run["slot_at"] = datetime.now(timezone.utc) - timedelta(minutes=60)
        with patch.object(staged, "get_clip_run", return_value=run), \
             patch.object(staged, "claim_stage_run", return_value=run), \
             patch.object(staged, "load_runtime", return_value=RUNTIME), \
             patch.object(staged, "_source_clip", return_value=Path("queue/item")) as source, \
             patch.object(staged, "update_clip_run") as update:
            self.assertEqual("running", staged.execute_stage(run["run_id"], "sample", "instagram", "source", OWNER))
        source.assert_called_once_with(run, RUNTIME)
        update.assert_not_called()

    def test_interrupted_publish_is_uncertain(self):
        run = clip_run("publisher")
        current = clip_run("publisher", "publishing")
        with patch.object(staged, "get_clip_run", side_effect=[run, current]), \
             patch.object(staged, "assert_stage_owner"), \
             patch.object(staged, "load_runtime", return_value=RUNTIME), \
             patch.object(staged, "_publish_clip", side_effect=RuntimeError("upload error")), \
             patch.object(staged, "update_clip_run") as update, \
             self.assertLogs(staged.logger, level="ERROR"):
            with self.assertRaisesRegex(RuntimeError, "upload error"):
                staged.execute_stage(run["run_id"], "sample", "instagram", "publisher", OWNER)
        self.assertEqual("publish_uncertain", update.call_args.kwargs["status"])

    def test_publisher_error_before_external_attempt_is_failed(self):
        self._assert_publisher_error_status("publisher", "running", "failed")

    def test_post_publish_error_preserves_confirmed_success(self):
        self._assert_publisher_error_status("publisher_confirmed", "publishing", "success")

    def _assert_publisher_error_status(self, stage, status, expected):
        run = clip_run("publisher")
        current = clip_run(stage, status)
        with patch.object(staged, "get_clip_run", side_effect=[run, current]), \
             patch.object(staged, "assert_stage_owner"), \
             patch.object(staged, "load_runtime", return_value=RUNTIME), \
             patch.object(staged, "_publish_clip", side_effect=RuntimeError("publisher error")), \
             patch.object(staged, "update_clip_run") as update, \
             self.assertLogs(staged.logger, level="ERROR"):
            with self.assertRaisesRegex(RuntimeError, "publisher error"):
                staged.execute_stage(run["run_id"], "sample", "instagram", "publisher", OWNER)
        self.assertEqual(expected, update.call_args.kwargs["status"])

    def test_claim_blocks_overlapping_account_work(self):
        connection = MagicMock()
        cursor = connection.cursor.return_value.__enter__.return_value
        cursor.fetchone.side_effect = [
            ("sample", ["instagram"], "clip", "queued", "instagram-000"),
            None,
            ("another-run",),
        ]
        with patch.object(staged, "connect_state_db", return_value=connection):
            with self.assertRaisesRegex(RuntimeError, "already has active"):
                staged.claim_stage_run("sample-clip", "sample", "instagram", OWNER)
        self.assertFalse(any(call.args[0].startswith("UPDATE") for call in cursor.execute.call_args_list))

    def test_other_execution_cannot_continue_running_clip(self):
        run = clip_run("ai")
        connection = MagicMock()
        cursor = connection.cursor.return_value.__enter__.return_value
        cursor.fetchone.return_value = ("b" * 64,)
        with patch.object(staged, "get_clip_run", return_value=run), \
             patch.object(staged, "connect_state_db", return_value=connection), \
             patch.object(staged, "_ai_clip") as ai:
            with self.assertRaisesRegex(RuntimeError, "different Airflow execution"):
                staged.execute_stage(run["run_id"], "sample", "instagram", "ai", OWNER)
        ai.assert_not_called()

    def test_invalid_owner_cannot_claim_run(self):
        with patch.object(staged, "connect_state_db") as connect:
            with self.assertRaisesRegex(ValueError, "execution owner"):
                staged.claim_stage_run("sample-clip", "sample", "instagram", "not-valid")
        connect.assert_not_called()


if __name__ == "__main__":
    unittest.main()
