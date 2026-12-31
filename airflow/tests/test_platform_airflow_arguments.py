from __future__ import annotations

import importlib.util
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import MagicMock, patch

AIRFLOW_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(AIRFLOW_ROOT))
sys.path.insert(0, str(AIRFLOW_ROOT / "dags"))

AIRFLOW_AVAILABLE = (
    importlib.util.find_spec("airflow") is not None
    and importlib.util.find_spec("airflow.operators") is not None
)
if AIRFLOW_AVAILABLE:
    from airflow.exceptions import AirflowFailException
    from airflow.operators.python import PythonOperator
    from airflow.utils.operator_helpers import KeywordParameters
    import clipper_state
    import platform_workflows


@unittest.skipUnless(AIRFLOW_AVAILABLE, "Airflow is required to validate operator argument binding.")
class PlatformAirflowArgumentTests(unittest.TestCase):
    def test_pipeline_and_schedule_operator_arguments_do_not_collide_with_context(self) -> None:
        context = {"run_id": "airflow-run-id", "dag_run": object(), "params": {}}
        dags = [
            platform_workflows.make_pipeline("sample", "instagram"),
            platform_workflows.make_schedule("sample", "instagram"),
            platform_workflows.make_regeneration(),
            platform_workflows.make_activation(),
        ]
        for dag in dags:
            for task in dag.tasks:
                if isinstance(task, PythonOperator):
                    with self.subTest(dag_id=dag.dag_id, task_id=task.task_id):
                        KeywordParameters.determine(task.python_callable, task.op_args, context).unpacking()

    def test_stage_uses_clip_run_id_not_airflow_run_id(self) -> None:
        dag_run = type("DagRun", (), {"dag_id": "test-dag", "run_id": "airflow-run-id"})()
        with patch.object(platform_workflows, "_run", return_value="done") as run:
            result = platform_workflows.run_stage(
                "sample", "instagram", "source", "clip-run-id",
                dag_run=dag_run, run_id="airflow-run-id",
            )
        self.assertEqual("done", result)
        self.assertEqual("clip-run-id", run.call_args.args[0][4])

    def test_short_circuit_uses_clip_run_id(self) -> None:
        with patch.object(platform_workflows, "get_clip_run", return_value={"status": "running", "stage": "ai"}) as get_run:
            self.assertTrue(platform_workflows.needs_remaining_stages("clip-run-id"))
        get_run.assert_called_once_with("clip-run-id")

    def test_source_retries_only_verified_preclaim_failures(self) -> None:
        dag_run = type("DagRun", (), {"dag_id": "test-dag", "run_id": "airflow-run-id"})()
        error = platform_workflows.WorkerCommandFailed("worker failed")
        for safe in (True, False):
            with self.subTest(safe=safe), \
                 patch.object(platform_workflows, "_run", side_effect=error), \
                 patch.object(platform_workflows, "source_retry_is_safe", return_value=safe):
                expected = platform_workflows.WorkerCommandFailed if safe else AirflowFailException
                with self.assertRaises(expected):
                    platform_workflows.run_stage("sample", "instagram", "source", "clip-run-id", dag_run=dag_run)

    def test_timeout_and_retry_verification_error_do_not_retry(self) -> None:
        dag_run = type("DagRun", (), {"dag_id": "test-dag", "run_id": "airflow-run-id"})()
        with patch.object(platform_workflows, "_run", side_effect=subprocess.TimeoutExpired("worker", 1)), \
             patch.object(platform_workflows, "source_retry_is_safe") as check:
            with self.assertRaises(AirflowFailException):
                platform_workflows.run_stage("sample", "instagram", "source", "clip-run-id", dag_run=dag_run)
            check.assert_not_called()
        with patch.object(platform_workflows, "_run", side_effect=platform_workflows.WorkerCommandFailed("failed")), \
             patch.object(platform_workflows, "source_retry_is_safe", side_effect=RuntimeError("database down")), \
             self.assertLogs(platform_workflows.logger, level="ERROR"):
            with self.assertRaises(AirflowFailException):
                platform_workflows.run_stage("sample", "instagram", "source", "clip-run-id", dag_run=dag_run)

    def test_operator_and_state_check_classify_preclaim_and_postclaim_failures(self) -> None:
        dag_run = type("DagRun", (), {"dag_id": "test-dag", "run_id": "airflow-run-id"})()
        task = platform_workflows.make_pipeline("sample", "instagram").get_task("source")
        task.op_args = ["sample", "instagram", "source", "clip-run-id"]
        connection = MagicMock()
        cursor = connection.cursor.return_value.__enter__.return_value
        context = {"dag_run": dag_run, "run_id": "airflow-run-id"}
        with patch.object(platform_workflows, "_run", side_effect=platform_workflows.WorkerCommandFailed("failed")), \
             patch.object(clipper_state, "connect_state_db", return_value=connection), \
             patch.object(clipper_state, "_platform_worker_units_inactive", return_value=True):
            cursor.fetchone.return_value = ("sample", ["instagram"], "instagram-000", "queued", None)
            with self.assertRaises(platform_workflows.WorkerCommandFailed):
                task.execute(context)
            cursor.fetchone.return_value = ("sample", ["instagram"], "instagram-000", "failed", "a" * 64)
            with self.assertRaises(AirflowFailException):
                task.execute(context)


if __name__ == "__main__":
    unittest.main()
