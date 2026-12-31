from __future__ import annotations

from datetime import datetime, timezone
import importlib.util
import os
from pathlib import Path
import re
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import uuid

AIRFLOW_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(AIRFLOW_ROOT))
sys.path.insert(0, str(AIRFLOW_ROOT / "dags"))
AIRFLOW_AVAILABLE = (
    importlib.util.find_spec("airflow") is not None
    and importlib.util.find_spec("airflow.operators") is not None
)
if AIRFLOW_AVAILABLE and os.environ.get("CLIPPER_TEST_DATABASE"):
    from airflow.exceptions import AirflowFailException
    import clipper_staged_pipeline as staged
    import clipper_state
    import platform_workflows


@unittest.skipUnless(AIRFLOW_AVAILABLE and os.environ.get("CLIPPER_TEST_DATABASE"), "Requires Airflow and a disposable PostgreSQL database")
class AirflowRetryPostgresIntegrationTests(unittest.TestCase):
    def test_operator_retries_only_before_the_worker_claim(self) -> None:
        database = os.environ["CLIPPER_TEST_DATABASE"]
        if not re.fullmatch(r"clipper_platform_test_[a-f0-9]{32}", database):
            raise RuntimeError("Integration tests require a uniquely named disposable database.")
        if os.environ.get("CLIPPER_STATE_DB") != database:
            raise RuntimeError("The state connection is not pointed at the disposable test database.")
        account = "test" + uuid.uuid4().hex[:12]
        now = datetime.now(timezone.utc)
        run_id = clipper_state.create_ad_hoc_clip_run(
            account_id=account, local_date=now.date(), slot_at=now,
            creator_id="creator", creator_name="Creator", platforms=["instagram"],
        )
        task = platform_workflows.make_pipeline(account, "instagram").get_task("source")
        task.op_args = [account, "instagram", "source", run_id]
        dag_run = type("DagRun", (), {"dag_id": task.dag_id, "run_id": "integration-test"})()
        context = {"dag_run": dag_run, "run_id": dag_run.run_id}
        attempts = 0

        def worker(command: list[str], timeout: int) -> str:
            nonlocal attempts
            attempts += 1
            if attempts == 2:
                try:
                    staged.execute_stage(run_id, account, "instagram", "source", command[-1])
                except RuntimeError as error:
                    raise platform_workflows.WorkerCommandFailed("source worker failed") from error
            raise platform_workflows.WorkerCommandFailed("worker did not start")

        with patch.object(platform_workflows, "_run", side_effect=worker), \
             patch.object(clipper_state, "_platform_worker_units_inactive", return_value=True), \
             patch.object(staged, "load_runtime", return_value=SimpleNamespace(account_name="Sample")), \
             patch.object(staged, "_source_clip", side_effect=RuntimeError("source failed")), \
             self.assertLogs(staged.logger, level="ERROR"):
            with self.assertRaises(platform_workflows.WorkerCommandFailed):
                task.execute(context)
            self.assertEqual("queued", clipper_state.get_clip_run(run_id)["status"])
            with self.assertRaises(AirflowFailException):
                task.execute(context)
            self.assertEqual("failed", clipper_state.get_clip_run(run_id)["status"])
            clipper_state.update_clip_run(run_id, status="publish_uncertain", stage="publisher")
            with self.assertRaises(AirflowFailException):
                task.execute(context)
            self.assertEqual("publish_uncertain", clipper_state.get_clip_run(run_id)["status"])


if __name__ == "__main__":
    unittest.main()
