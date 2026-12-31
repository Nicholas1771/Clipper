from pathlib import Path
import hashlib
import sys
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import clipper_state


class PlatformWorkerRecoveryTests(unittest.TestCase):
    def test_only_unclaimed_queued_run_with_inactive_workers_is_retryable(self):
        connection = MagicMock()
        cursor = connection.cursor.return_value.__enter__.return_value
        cursor.fetchone.return_value = ("sample", ["instagram"], "instagram-000", "queued", None)
        with patch.object(clipper_state, "connect_state_db", return_value=connection), \
             patch.object(clipper_state, "_platform_worker_units_inactive", return_value=True) as inactive:
            self.assertTrue(clipper_state.source_retry_is_safe("sample-run", "sample", "instagram"))
        inactive.assert_called_once_with("sample", "sample-run")

    def test_claimed_failed_and_uncertain_runs_are_not_retryable(self):
        for status, owner in (("running", "a" * 64), ("failed", "a" * 64),
                              ("publishing", "a" * 64), ("publish_uncertain", "a" * 64),
                              ("queued", "a" * 64)):
            with self.subTest(status=status, owner=owner):
                connection = MagicMock()
                cursor = connection.cursor.return_value.__enter__.return_value
                cursor.fetchone.return_value = ("sample", ["instagram"], "instagram-000", status, owner)
                with patch.object(clipper_state, "connect_state_db", return_value=connection), \
                     patch.object(clipper_state, "_platform_worker_units_inactive") as inactive:
                    self.assertFalse(clipper_state.source_retry_is_safe("sample-run", "sample", "instagram"))
                inactive.assert_not_called()

    def test_active_worker_and_mismatched_run_are_not_retryable(self):
        connection = MagicMock()
        cursor = connection.cursor.return_value.__enter__.return_value
        cursor.fetchone.return_value = ("sample", ["instagram"], "instagram-000", "queued", None)
        with patch.object(clipper_state, "connect_state_db", return_value=connection), \
             patch.object(clipper_state, "_platform_worker_units_inactive", return_value=False):
            self.assertFalse(clipper_state.source_retry_is_safe("sample-run", "sample", "instagram"))
            self.assertFalse(clipper_state.source_retry_is_safe("sample-run", "sample", "youtube"))

    def test_failed_execution_releases_only_its_own_unclaimed_queued_run(self):
        for slot_key, dag_run_id, released in (
            ("instagram-000", "sample-run", True),
            ("platform-adhoc-123", "manual__2026", True),
            ("instagram-000", "manual__2026", False),
        ):
            with self.subTest(slot_key=slot_key, dag_run_id=dag_run_id):
                connection = MagicMock()
                cursor = connection.cursor.return_value.__enter__.return_value
                cursor.fetchone.return_value = ("sample", slot_key, "queued", None, "planned")
                cursor.rowcount = 1
                with patch.object(clipper_state, "connect_state_db", return_value=connection):
                    self.assertEqual(released, clipper_state.finalize_failed_platform_run(
                        "sample-run", "a" * 64, dag_run_id=dag_run_id,
                    ))
                updated = any(call.args[0].startswith("UPDATE") for call in cursor.execute.call_args_list)
                self.assertEqual(released, updated)

    def test_stopped_confirmed_publisher_is_finalized_as_success(self):
        connection = MagicMock()
        cursor = connection.cursor.return_value.__enter__.return_value
        cursor.fetchone.return_value = ("sample", "instagram-000", "publishing", "a" * 64, "publisher_confirmed")
        cursor.rowcount = 1
        with patch.object(clipper_state, "connect_state_db", return_value=connection), \
             patch.object(clipper_state, "_platform_worker_units_inactive", return_value=True):
            self.assertTrue(clipper_state.finalize_failed_platform_run("sample-run", "a" * 64))
        update = cursor.execute.call_args_list[-1]
        self.assertEqual("success", update.args[1][0])

    def test_inactive_and_missing_units_are_safe(self):
        response = MagicMock(returncode=0, stdout="LoadState=not-found\nActiveState=inactive\n")
        with patch.object(clipper_state.subprocess, "run", return_value=response) as run:
            self.assertTrue(clipper_state._platform_worker_units_inactive("sample", "sample-run"))
        self.assertEqual(4, run.call_count)
        digest = hashlib.sha256(b"sample-run").hexdigest()[:16]
        units = [call.args[0][2] for call in run.call_args_list]
        self.assertEqual(
            [f"clipper-airflow-stage-sample-{digest}-{stage}.service"
             for stage in ("source", "ai", "editor", "publisher")],
            units,
        )

    def test_active_unit_blocks_finalization(self):
        response = MagicMock(returncode=0, stdout="LoadState=loaded\nActiveState=active\n")
        with patch.object(clipper_state.subprocess, "run", return_value=response):
            self.assertFalse(clipper_state._platform_worker_units_inactive("sample", "sample-run"))

    def test_systemd_failure_never_treats_worker_as_stopped(self):
        response = MagicMock(returncode=1, stdout="", stderr="Could not connect")
        with patch.object(clipper_state.subprocess, "run", return_value=response):
            with self.assertRaisesRegex(RuntimeError, "Could not inspect"):
                clipper_state._platform_worker_units_inactive("sample", "sample-run")


if __name__ == "__main__":
    unittest.main()
