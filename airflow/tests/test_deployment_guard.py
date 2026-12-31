from __future__ import annotations

from datetime import datetime, timezone
import importlib.util
import os
from pathlib import Path
import re
import unittest
from unittest.mock import patch

AIRFLOW_AVAILABLE = (
    importlib.util.find_spec("airflow") is not None
    and importlib.util.find_spec("airflow.models") is not None
)
TEST_DATABASE = os.environ.get("CLIPPER_TEST_AIRFLOW_DATABASE")
TEST_SQLITE = os.environ.get("CLIPPER_TEST_AIRFLOW_SQLITE")
if AIRFLOW_AVAILABLE and (TEST_DATABASE or TEST_SQLITE):
    from airflow.models.dag import DagModel
    from airflow.models.dagrun import DagRun
    from airflow.models.variable import Variable
    from airflow.utils.session import create_session
    from airflow.utils.types import DagRunType

    import clipper_deployment_guard as guard


@unittest.skipUnless(
    AIRFLOW_AVAILABLE and (TEST_DATABASE or TEST_SQLITE),
    "Requires an isolated Airflow metadata database",
)
class DeploymentGuardTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if TEST_DATABASE:
            if not re.fullmatch(r"clipper_airflow_guard_test_[a-f0-9]{32}", TEST_DATABASE):
                raise RuntimeError("Tests require an isolated Airflow metadata database.")
            expected = f"postgresql+psycopg2:///{TEST_DATABASE}?host=/var/run/postgresql"
        else:
            if not TEST_SQLITE or not re.fullmatch(r"/tmp/clipper-guard\.[a-zA-Z0-9]{8}/metadata\.db", TEST_SQLITE):
                raise RuntimeError("Tests require an isolated Airflow metadata database.")
            if not Path(TEST_SQLITE).is_file():
                raise RuntimeError("The isolated Airflow metadata database is missing.")
            expected = f"sqlite:///{TEST_SQLITE}"
        if os.environ.get("AIRFLOW__DATABASE__SQL_ALCHEMY_CONN") != expected:
            raise RuntimeError("Airflow is not pointed at the isolated metadata database.")

    def setUp(self):
        with create_session() as session:
            session.query(DagRun).delete()
            session.query(DagModel).delete()
            session.query(Variable).filter(Variable.key == guard.SNAPSHOT_KEY).delete()
            session.add_all([
                DagModel(dag_id="clipper_guard_one", is_active=True, is_paused=False),
                DagModel(dag_id="_clipper_guard_two", is_active=True, is_paused=True),
                DagModel(dag_id="another_dag", is_active=True, is_paused=False),
            ])

    def states(self):
        with create_session() as session:
            return {model.dag_id: model.is_paused for model in session.query(DagModel).all()}

    def test_restores_original_pause_states_after_retry(self):
        with patch.object(guard, "_active_workers", return_value=[]), patch.object(guard.time, "sleep"):
            guard.pause()
            self.assertEqual({
                "clipper_guard_one": True, "_clipper_guard_two": True, "another_dag": False,
            }, self.states())
            guard.pause()
            guard.resume()
        self.assertEqual({
            "clipper_guard_one": False, "_clipper_guard_two": True, "another_dag": False,
        }, self.states())
        with create_session() as session:
            self.assertIsNone(guard._snapshot(session))

    def test_active_workflow_prevents_pause(self):
        with create_session() as session:
            session.add(DagRun(
                dag_id="clipper_guard_one", run_id="manual__guard",
                execution_date=datetime.now(timezone.utc), state="running", run_type=DagRunType.MANUAL,
            ))
        with patch.object(guard, "_active_workers", return_value=[]):
            with self.assertRaisesRegex(RuntimeError, "workflows are active"):
                guard.pause()
        self.assertFalse(self.states()["clipper_guard_one"])
        with create_session() as session:
            self.assertIsNone(guard._snapshot(session))

    def test_worker_started_during_pause_restores_new_snapshot(self):
        with patch.object(guard, "_active_workers", side_effect=[[], ["worker"]]), patch.object(guard.time, "sleep"):
            with self.assertRaisesRegex(RuntimeError, "started during deployment pause"):
                guard.pause()
        self.assertFalse(self.states()["clipper_guard_one"])
        with create_session() as session:
            self.assertIsNone(guard._snapshot(session))

    def test_existing_snapshot_stays_paused_after_failed_retry(self):
        with patch.object(guard, "_active_workers", return_value=[]), patch.object(guard.time, "sleep"):
            guard.pause()
        with patch.object(guard, "_active_workers", side_effect=[[], ["worker"]]), patch.object(guard.time, "sleep"):
            with self.assertRaisesRegex(RuntimeError, "started during deployment pause"):
                guard.pause()
        self.assertTrue(self.states()["clipper_guard_one"])
        with create_session() as session:
            self.assertIsNotNone(guard._snapshot(session))
        guard.resume()

    def test_restart_refuses_an_existing_deployment_snapshot(self):
        with patch.object(guard, "_active_workers", return_value=[]), patch.object(guard.time, "sleep"):
            guard.pause()
            with self.assertRaisesRegex(RuntimeError, "unfinished deployment or restart"):
                guard.pause(require_new=True)
        self.assertTrue(self.states()["clipper_guard_one"])
        with create_session() as session:
            self.assertIsNotNone(guard._snapshot(session))
        guard.resume()

    def test_retry_does_not_snapshot_a_new_deployment_dag(self):
        with patch.object(guard, "_active_workers", return_value=[]), patch.object(guard.time, "sleep"):
            guard.pause()
            with create_session() as session:
                session.add(DagModel(dag_id="clipper_guard_new", is_active=True, is_paused=True))
            guard.pause()
            with create_session() as session:
                self.assertNotIn("clipper_guard_new", guard._snapshot(session))
            with patch.object(guard, "_deployment_dags", return_value=["clipper_guard_new"]):
                guard.resume(finish=True)
        self.assertFalse(self.states()["clipper_guard_new"])

    def test_finish_leaves_workflows_paused_if_registration_is_incomplete(self):
        with patch.object(guard, "_active_workers", return_value=[]), patch.object(guard.time, "sleep"):
            guard.pause()
        with patch.object(guard, "_deployment_dags", return_value=["clipper_missing"]):
            with self.assertRaisesRegex(RuntimeError, "not registered"):
                guard.resume(finish=True)
        self.assertTrue(self.states()["clipper_guard_one"])
        with create_session() as session:
            self.assertIsNotNone(guard._snapshot(session))
        guard.resume()


if __name__ == "__main__":
    unittest.main()
