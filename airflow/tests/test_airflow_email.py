from __future__ import annotations

import io
import json
from pathlib import Path
import sys
import types
import unittest
from unittest.mock import MagicMock, Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import airflow_alerts
import clipper_send_email
import clipper_state


class AirflowEmailTests(unittest.TestCase):
    def test_failure_alert_includes_exception_and_task_log(self):
        task = Mock(dag_id="clipper_publish_clip_test_instagram", task_id="publish",
                    run_id="scheduled__123", log_url="https://airflow.example/log")
        with patch.object(airflow_alerts, "send_airflow_email") as send:
            airflow_alerts.send_airflow_failure_alert({
                "task_instance": task, "exception": RuntimeError("Publishing failed"),
            })
        self.assertIn("Details: Publishing failed", send.call_args.kwargs["body"])
        self.assertIn("Task log: https://airflow.example/log", send.call_args.kwargs["body"])

    def test_failure_alert_explicitly_reports_missing_error(self):
        task = Mock(dag_id="test", task_id="publish", run_id="run",
                    log_url="https://airflow.example/log")
        with patch.object(airflow_alerts, "send_airflow_email") as send:
            airflow_alerts.send_airflow_failure_alert({"task_instance": task})
        self.assertIn("Unavailable in the DAG failure context", send.call_args.kwargs["body"])

    def test_dag_failure_uses_captured_failed_task_error(self):
        task = Mock(dag_id="clip", task_id="other", run_id="run", log_url="old")
        task.xcom_pull.return_value = {"task_id": "publisher", "error": "API rejected the upload", "log_url": "log"}
        failed = Mock(state="failed", task_id="publisher", map_index=-1)
        dag_run = Mock(dag_id="clip", run_id="run", conf={})
        dag_run.get_task_instances.return_value = [failed]
        with patch.object(airflow_alerts, "send_airflow_email") as send:
            airflow_alerts.send_airflow_failure_alert({"task_instance": task, "dag_run": dag_run})
        self.assertIn("Details: API rejected the upload", send.call_args.kwargs["body"])
        self.assertIn("Task: publisher", send.call_args.kwargs["body"])

    def test_task_failure_is_redacted_before_persisting(self):
        task = Mock(task_id="publisher", log_url="log")
        masker = types.ModuleType("airflow.utils.log.secrets_masker")
        masker.redact = lambda value: value.replace("secret", "***")
        with patch.dict(sys.modules, {"airflow.utils.log.secrets_masker": masker}):
            airflow_alerts.capture_task_failure({"task_instance": task, "exception": RuntimeError("secret")})
        self.assertEqual("***", task.xcom_push.call_args.kwargs["value"]["error"])

    def test_minute_dags_send_one_alert_per_hour(self):
        task = Mock(dag_id="clipper_prepare_youtube_test", task_id="find_due", run_id="run", log_url="log")
        context = {"task_instance": task, "exception": RuntimeError("Preparation failed")}
        with patch.object(airflow_alerts, "_alerted_recently", side_effect=[False, True]), \
             patch.object(airflow_alerts, "send_airflow_email") as send, \
             self.assertLogs(airflow_alerts.logger, level="WARNING"):
            airflow_alerts.send_airflow_failure_alert(context)
            airflow_alerts.send_airflow_failure_alert(context)
        send.assert_called_once()

    def test_scheduler_failure_is_persisted_for_dashboard_errors(self):
        connection = MagicMock()
        cursor = connection.cursor.return_value.__enter__.return_value
        with patch.object(clipper_state, "connect_state_db", return_value=connection):
            airflow_alerts._record_error_event(
                "clipper_scheduler",
                "scheduled__123",
                "generate_plan__sample__instagram",
                "permission denied for table account_creator_flow",
                "https://airflow.example/log",
                Mock(conf={}),
            )
        parameters = cursor.execute.call_args.args[1]
        self.assertEqual("schedule", parameters[0])
        self.assertEqual("sample", parameters[5])
        self.assertEqual("instagram", parameters[7])

    def test_sender_passes_payload_to_isolated_helper(self):
        with patch.object(airflow_alerts.subprocess, "run") as run:
            run.return_value.returncode = 0
            self.assertTrue(airflow_alerts.send_airflow_email(subject="Test", body="body"))
        args, kwargs = run.call_args
        self.assertEqual(["sudo", "-n", "/usr/local/sbin/clipper-airflow-email"], args[0])
        self.assertEqual("body", json.loads(kwargs["input"])["body"])

    def test_sender_reports_helper_failure(self):
        with patch.object(airflow_alerts.subprocess, "run") as run:
            run.return_value.returncode = 1
            run.return_value.stderr = "delivery failed"
            with self.assertLogs(airflow_alerts.logger, level="ERROR"):
                self.assertFalse(airflow_alerts.send_airflow_email(subject="Test", body="body"))

    def test_helper_sends_the_payload(self):
        payload = {"subject": "Test", "body": "body", "include_account": False, "include_platform": False}
        with patch("sys.stdin", io.StringIO(json.dumps(payload))), \
             patch.object(clipper_send_email, "send_email_alert", return_value=True) as send:
            self.assertEqual(0, clipper_send_email.main())
        self.assertEqual("Test", send.call_args.kwargs["subject"])

    def test_helper_rejects_invalid_input(self):
        with patch("sys.stdin", io.StringIO('{"subject":"Test"}')):
            with self.assertRaisesRegex(ValueError, "Invalid email payload"):
                clipper_send_email.main()


if __name__ == "__main__":
    unittest.main()
