from __future__ import annotations

import json
import logging
from pathlib import Path
import subprocess
import sys
from urllib.error import URLError
from urllib.request import urlopen

import boto3
import psycopg2

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "clipper-common" / "src"))

from clipper_state import connect_state_db

logger = logging.getLogger("clipper.external_monitor")
NAMESPACE = "Clipper/Production"


def scheduler_healthy() -> bool:
    try:
        result = subprocess.run(
            ["systemctl", "is-active", "--quiet", "airflow-scheduler.service"],
            timeout=10,
            check=False,
        )
        if result.returncode:
            return False
        with urlopen("http://127.0.0.1:8080/health", timeout=10) as response:
            payload = json.load(response)
        return (
            payload.get("scheduler", {}).get("status") == "healthy"
            and payload.get("metadatabase", {}).get("status") == "healthy"
        )
    except (OSError, subprocess.SubprocessError, URLError, ValueError, AttributeError):
        logger.exception("Could not verify Airflow scheduler health.")
        return False


def state_counts() -> tuple[int, int]:
    connection = connect_state_db()
    try:
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT "
                "count(*) FILTER (WHERE status='publish_uncertain'), "
                "count(*) FILTER (WHERE status='skipped' "
                "AND error IN ('Slot expired before Airflow could start it.', "
                "'Slot expired before processing began.') "
                "AND (slot_key LIKE 'instagram-%' OR slot_key LIKE 'youtube-%' "
                "OR slot_key LIKE 'platform-adhoc-%') "
                "AND updated_at >= now() - interval '15 minutes') "
                "FROM clipper.clip_runs"
            )
            row = cursor.fetchone()
            if row is None:
                raise RuntimeError("The clip-run monitoring query returned no result.")
            return int(row[0]), int(row[1])
    finally:
        connection.close()


def collect_metrics() -> dict[str, int]:
    metrics = {"Heartbeat": 1, "SchedulerHealthy": int(scheduler_healthy())}
    try:
        uncertain, missed = state_counts()
    except (psycopg2.Error, OSError, RuntimeError):
        logger.exception("Could not inspect Clipper state.")
        metrics["StateDatabaseHealthy"] = 0
    else:
        metrics.update(StateDatabaseHealthy=1, UncertainRuns=uncertain, MissedSlots=missed)
    return metrics


def publish_metrics(instance_id: str, region: str) -> None:
    if not instance_id or not region:
        raise ValueError("An instance ID and AWS region are required.")
    metrics = collect_metrics()
    boto3.client("cloudwatch", region_name=region).put_metric_data(
        Namespace=NAMESPACE,
        MetricData=[
            {
                "MetricName": name,
                "Dimensions": [{"Name": "InstanceId", "Value": instance_id}],
                "Value": value,
                "Unit": "Count",
            }
            for name, value in metrics.items()
        ],
    )
    logger.info("Published Clipper health metrics: %s", metrics)


def main() -> None:
    logging.basicConfig(level=logging.INFO)
    if len(sys.argv) != 3:
        raise SystemExit("Usage: clipper_external_monitor.py <instance-id> <aws-region>")
    publish_metrics(sys.argv[1], sys.argv[2])


if __name__ == "__main__":
    main()
