from __future__ import annotations

from datetime import datetime
import json
import subprocess
from typing import Any

import pendulum
from airflow import DAG
from airflow.operators.python import PythonOperator

from airflow_alerts import capture_task_failure, send_airflow_email, send_airflow_failure_alert


def send_eod_report(**context: Any) -> None:
    cutoff: datetime = context["data_interval_end"]
    if cutoff.tzinfo is None or cutoff.utcoffset() is None:
        raise ValueError("Report cutoff must have a timezone.")
    result = subprocess.run(
        ["sudo", "-n", "/usr/local/sbin/clipper-airflow-eod-report", cutoff.isoformat()],
        check=False, capture_output=True, text=True, timeout=330,
    )
    if result.returncode:
        raise RuntimeError(f"EOD report generation failed: {result.stderr[-4000:].strip()}")
    report = json.loads(result.stdout)
    if not isinstance(report, dict) or not isinstance(report.get("body"), str) or not report["body"]:
        raise RuntimeError("EOD report generation returned an invalid report.")
    if not send_airflow_email(subject="EOD Report", body=report["body"]):
        raise RuntimeError("The EOD report email could not be sent.")


with DAG(
    dag_id="clipper_eod_report",
    description="Send one consolidated EOD report at 11 p.m. America/New_York.",
    start_date=pendulum.datetime(2024, 1, 1, tz="America/New_York"),
    schedule="0 23 * * *",
    catchup=False,
    default_args={"owner": "clipper", "retries": 0, "on_failure_callback": capture_task_failure},
    max_active_runs=1,
    is_paused_upon_creation=True,
    on_failure_callback=send_airflow_failure_alert,
    tags=["clipper", "reporting"],
) as dag:
    PythonOperator(task_id="send_eod_report", python_callable=send_eod_report)
