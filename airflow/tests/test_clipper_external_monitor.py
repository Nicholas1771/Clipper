from pathlib import Path
import sys
import unittest
from unittest.mock import MagicMock, patch

import psycopg2

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import clipper_external_monitor as monitor


class ExternalMonitorTests(unittest.TestCase):
    def test_publishes_all_metrics_with_instance_dimension(self):
        client = MagicMock()
        with patch.object(monitor, "scheduler_healthy", return_value=True), \
             patch.object(monitor, "state_counts", return_value=(2, 3)), \
             patch.object(monitor.boto3, "client", return_value=client):
            monitor.publish_metrics("i-0123456789abcdef0", "us-east-2")
        payload = client.put_metric_data.call_args.kwargs
        self.assertEqual("Clipper/Production", payload["Namespace"])
        self.assertEqual(
            {"Heartbeat": 1, "SchedulerHealthy": 1, "StateDatabaseHealthy": 1,
             "UncertainRuns": 2, "MissedSlots": 3},
            {item["MetricName"]: item["Value"] for item in payload["MetricData"]},
        )
        for item in payload["MetricData"]:
            self.assertEqual([{"Name": "InstanceId", "Value": "i-0123456789abcdef0"}], item["Dimensions"])

    def test_state_database_failure_does_not_report_zero_uncertain_runs(self):
        with patch.object(monitor, "scheduler_healthy", return_value=False), \
             patch.object(monitor, "state_counts", side_effect=psycopg2.OperationalError("down")), \
             self.assertLogs(monitor.logger, level="ERROR"):
            self.assertEqual(
                {"Heartbeat": 1, "SchedulerHealthy": 0, "StateDatabaseHealthy": 0},
                monitor.collect_metrics(),
            )

    def test_worker_service_or_health_failure_is_unhealthy(self):
        with patch.object(monitor.subprocess, "run", return_value=MagicMock(returncode=1)), \
             patch.object(monitor, "urlopen") as urlopen:
            self.assertFalse(monitor.scheduler_healthy())
            urlopen.assert_not_called()
        with patch.object(monitor.subprocess, "run", return_value=MagicMock(returncode=0)), \
             patch.object(monitor, "urlopen", side_effect=OSError("down")), \
             self.assertLogs(monitor.logger, level="ERROR"):
            self.assertFalse(monitor.scheduler_healthy())

    def test_counts_expired_and_uncertain_runs(self):
        connection = MagicMock()
        cursor = connection.cursor.return_value.__enter__.return_value
        cursor.fetchone.return_value = (2, 3)
        with patch.object(monitor, "connect_state_db", return_value=connection):
            self.assertEqual((2, 3), monitor.state_counts())
        query = cursor.execute.call_args.args[0]
        self.assertIn("publish_uncertain", query)
        self.assertIn("interval '15 minutes'", query)
        connection.close.assert_called_once()


if __name__ == "__main__":
    unittest.main()
