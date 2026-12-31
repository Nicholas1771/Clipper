from __future__ import annotations

from datetime import datetime
import importlib.util
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, Mock, patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "airflow"))
try:
    from airflow import DAG
except ImportError:
    DAG = None


@unittest.skipIf(DAG is None, "Apache Airflow is not installed")
class SharedSchedulerDagTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.registry = patch("clipper_platform_accounts.active_accounts", return_value=["sample", "second"])
        cls.registry.start()
        cls.workflows = cls.load_module("test_platform_workflows_dag", ROOT / "airflow" / "dags" / "platform_workflows.py")
        cls.eod = cls.load_module("test_clip_eod_dag", ROOT / "airflow" / "dags" / "clipper_eod.py")

    @classmethod
    def tearDownClass(cls):
        cls.registry.stop()

    @staticmethod
    def load_module(name, path):
        spec = importlib.util.spec_from_file_location(name, path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    def test_shared_schedule_leaves_youtube_pool_wait_in_separate_dag(self):
        dag = self.workflows.platform_schedule
        self.assertEqual(16, len(dag.tasks))
        for account in ("sample", "second"):
            instagram = f"__{account}__instagram"
            youtube = f"__{account}__youtube"
            self.assertEqual("default_pool", dag.get_task("find_due" + instagram).pool)
            self.assertEqual(
                f"clipper_prepare_youtube_{account}",
                dag.get_task("trigger_youtube_preparation" + youtube).partial_kwargs["trigger_dag_id"],
            )
            prep = getattr(self.workflows, f"{account}_youtube_preparation")
            self.assertEqual("clipper_workers", prep.get_task("find_due").pool)
            self.assertEqual(
                f"clipper_publish_clip_{account}_youtube",
                prep.get_task("trigger_clip").partial_kwargs["trigger_dag_id"],
            )

    def test_due_youtube_preparation_does_not_duplicate_active_run(self):
        sessions = MagicMock()
        session = sessions.__enter__.return_value
        session.query.return_value.filter.return_value.first.return_value = None
        connection = MagicMock()
        cursor = connection.cursor.return_value.__enter__.return_value
        cursor.fetchone.side_effect = [None, (1,)]
        context = {"dag_run": SimpleNamespace(run_id="tick")}
        with patch.object(self.workflows, "create_session", return_value=sessions), \
             patch.object(self.workflows, "connect_state_db", return_value=connection), \
             patch.object(self.workflows, "platform_is_stopped", return_value=False):
            self.assertEqual(1, len(self.workflows.youtube_preparation_due("sample", **context)))
            session.query.return_value.filter.return_value.first.return_value = object()
            self.assertEqual([], self.workflows.youtube_preparation_due("sample", **context))

    def test_shared_schedule_preserves_individual_pause(self):
        with patch.object(self.workflows.Variable, "get", return_value={
            "clipper_scheduler_sample_instagram": False,
        }):
            self.assertFalse(self.workflows.schedule_enabled("sample", "instagram"))
            self.assertTrue(self.workflows.schedule_enabled("sample", "youtube"))

    def test_mapped_dags_alert_from_tasks(self):
        # A DAG-level callback crashes while building its context for a mapped task.
        dags = [self.workflows.platform_schedule, self.workflows.sample_youtube_preparation]
        for dag in dags:
            self.assertIsNone(dag.on_failure_callback)
            for task in dag.tasks:
                callbacks = task.on_failure_callback
                callbacks = callbacks if isinstance(callbacks, list) else [callbacks]
                self.assertIn(self.workflows.send_airflow_failure_alert, callbacks, task.task_id)

    def test_failed_youtube_preparation_retries_then_closes_the_slot(self):
        due = self.workflows.sample_youtube_preparation.get_task("find_due")
        self.assertEqual(2, due.retries)
        with patch.object(self.workflows, "fail_unprepared_youtube_slots") as close:
            due.on_failure_callback[0]({"exception": RuntimeError("Command failed\nRuntimeError: bad row")})
        close.assert_called_once_with("sample", "YouTube preparation failed: RuntimeError: bad row")

    def test_mapped_trigger_failure_resets_only_its_pipeline(self):
        task = Mock(task_id="trigger_clip__sample__instagram", map_index=0)
        task.xcom_pull.return_value = [{"trigger_run_id": "clip-run"}]
        with patch.object(self.workflows, "reset_queued_clip_run", return_value=True) as reset, \
             patch.object(self.workflows, "capture_task_failure"):
            self.workflows.reset_untriggered({"task_instance": task})
        task.xcom_pull.assert_called_once_with(task_ids="find_due__sample__instagram")
        reset.assert_called_once_with("clip-run")

    def test_schedule_regeneration_uses_readable_block_sections(self):
        plans = [
            {"account_id": "sample", "platform": "instagram", "date": "2026-12-28",
             "slots": ["2026-12-28T15:05:00-05:00"]},
            {"account_id": "second", "platform": "instagram", "date": "2026-12-28", "slots": []},
        ]
        with patch.object(self.workflows, "send_airflow_email", return_value=True) as send:
            self.workflows.notify_platform_regeneration(plans)
        body = send.call_args.kwargs["body"]
        self.assertTrue(body.startswith("Summary\nPipelines updated: 2"))
        self.assertEqual(2, body.count("\nSchedule\n"))
        self.assertIn("Post 1: 3:05 PM -0500", body)
        self.assertNotIn("2026-12-28T15:05:00", body)
        self.assertIn("No pending posts needed rescheduling.", body)

    def test_report_delivery_is_deduplicated_and_uncertainty_is_not_retried(self):
        cutoff = datetime.fromisoformat("2026-12-28T23:00:00-05:00")
        for existing in (None, "sent", "sending"):
            with self.subTest(existing=existing):
                connection = MagicMock()
                cursor = connection.cursor.return_value.__enter__.return_value
                cursor.fetchone.side_effect = [("sending",)] if existing is None else [None, (existing,)]
                cursor.rowcount = 1
                sender = Mock(return_value=True)
                process = SimpleNamespace(returncode=0, stdout='{"body":"Summary"}', stderr="")
                with patch.object(self.eod, "connect_state_db", return_value=connection), \
                     patch.object(self.eod, "send_airflow_email", sender), \
                     patch.object(self.eod.subprocess, "run", return_value=process):
                    if existing == "sending":
                        with self.assertRaisesRegex(RuntimeError, "uncertain"):
                            self.eod.send_eod_report(data_interval_end=cutoff)
                    else:
                        self.eod.send_eod_report(data_interval_end=cutoff)
                self.assertEqual(1 if existing is None else 0, sender.call_count)

    def test_report_schedule_uses_new_york_time(self):
        self.assertEqual("America/New_York", self.eod.dag.timezone.name)
        self.assertEqual("0 23 * * *", str(self.eod.dag.schedule_interval))
