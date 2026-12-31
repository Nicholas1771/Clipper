from __future__ import annotations

from datetime import datetime
import json
import subprocess
from typing import Any
from zoneinfo import ZoneInfo

import pendulum
from airflow import DAG
from airflow.operators.python import PythonOperator

from airflow_alerts import capture_task_failure, send_airflow_email, send_airflow_failure_alert
from clipper_state import connect_state_db

REPORT_TZ = ZoneInfo("America/New_York")


def send_eod_report(**context: Any) -> None:
    cutoff: datetime = context["data_interval_end"]
    if cutoff.tzinfo is None or cutoff.utcoffset() is None:
        raise ValueError("Report cutoff must have a timezone.")
    report_date = cutoff.astimezone(REPORT_TZ).date()
    result = subprocess.run(
        ["sudo", "-n", "/usr/local/sbin/clipper-airflow-eod-report", cutoff.isoformat()],
        check=False, capture_output=True, text=True, timeout=330,
    )
    if result.returncode:
        raise RuntimeError(f"EOD report generation failed: {result.stderr[-4000:].strip()}")
    report = json.loads(result.stdout)
    if not isinstance(report, dict) or not isinstance(report.get("body"), str) or not report["body"]:
        raise RuntimeError("EOD report generation returned an invalid report.")

    connection = connect_state_db()
    try:
        with connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    "INSERT INTO clipper.eod_reports (report_date, state) VALUES (%s, 'sending') "
                    "ON CONFLICT DO NOTHING RETURNING state",
                    (report_date,),
                )
                claimed = cursor.fetchone()
        if claimed is None:
            with connection.cursor() as cursor:
                cursor.execute("SELECT state FROM clipper.eod_reports WHERE report_date=%s", (report_date,))
                row = cursor.fetchone()
            if row and row[0] == "sent":
                return
            raise RuntimeError(
                f"EOD report for {report_date} has an uncertain delivery; reconcile before resending."
            )
        if not send_airflow_email(subject="EOD Report", body=report["body"]):
            raise RuntimeError(
                f"EOD email delivery for {report_date} is uncertain; reconcile before resending."
            )
        with connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    "UPDATE clipper.eod_reports SET state='sent', updated_at=now() "
                    "WHERE report_date=%s AND state='sending'",
                    (report_date,),
                )
                if cursor.rowcount != 1:
                    raise RuntimeError("EOD report delivery state changed; reconcile manually.")
    finally:
        connection.close()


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
