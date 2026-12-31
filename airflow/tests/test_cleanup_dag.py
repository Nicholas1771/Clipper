from __future__ import annotations

import importlib.util
import os
from pathlib import Path
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "airflow"))
try:
    from airflow import DAG
except ImportError:
    DAG = None


@unittest.skipIf(DAG is None, "Apache Airflow is not installed")
class CleanupDagTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        spec = importlib.util.spec_from_file_location("test_cleanup_dag_module", ROOT / "airflow" / "dags" / "clipper_cleanup.py")
        cls.module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.module)

    def test_runs_daily_at_4am_new_york(self):
        self.assertEqual("0 4 * * *", str(self.module.dag.schedule_interval))
        self.assertEqual("America/New_York", self.module.dag.timezone.name)

    def test_removes_only_expired_logs_and_their_empty_folders(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            old, recent = root / "dag_id=a" / "run" / "old.log", root / "dag_id=b" / "recent.log"
            for path in (old, recent):
                path.parent.mkdir(parents=True)
                path.write_text("log")
            expired = time.time() - 8 * 86400
            os.utime(old, (expired, expired))
            with patch.object(self.module, "load_retention_days", return_value={"airflow_task_log": 7}), \
                 patch.object(self.module.conf, "get", return_value=directory):
                self.module.clean_airflow_logs()
            self.assertFalse((root / "dag_id=a").exists())
            self.assertTrue(recent.exists())

    def test_history_cleanup_uses_the_stored_period(self):
        with patch.object(self.module, "load_retention_days", return_value={"airflow_history": 14}), \
             patch.object(self.module.subprocess, "run",
                          return_value=SimpleNamespace(returncode=0, stdout="", stderr="")) as run:
            self.module.clean_airflow_history()
        command = run.call_args.args[0]
        cutoff = self.module.datetime.fromisoformat(command[command.index("--clean-before-timestamp") + 1])
        age = self.module.datetime.now(self.module.timezone.utc) - cutoff
        self.assertAlmostEqual(14, age.total_seconds() / 86400, places=2)
        self.assertIn("--skip-archive", command)


if __name__ == "__main__":
    unittest.main()
