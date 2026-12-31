from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import subprocess
from urllib.request import urlopen

from airflow import DAG
from airflow.operators.python import PythonOperator

from clipper_state import active_accounts
from airflow_alerts import capture_task_failure, send_airflow_failure_alert


def check_runtime() -> None:
    services = ("airflow-scheduler.service", "airflow-webserver.service", "postgresql.service")
    for service in sorted(services):
        subprocess.run(
            ["systemctl", "is-active", "--quiet", service],
            check=True,
            timeout=10,
        )
    active_accounts()
    with urlopen("http://127.0.0.1:8080/health", timeout=10) as response:
        if response.status != 200:
            raise RuntimeError(f"Airflow health endpoint returned HTTP {response.status}.")
        health = json.load(response)
    for component in ("metadatabase", "scheduler"):
        if health.get(component, {}).get("status") != "healthy":
            raise RuntimeError(f"Airflow {component} health check is not healthy.")


with DAG(
    dag_id="clipper_production_health",
    description="Check Airflow, PostgreSQL, the Airflow health endpoint, and the account registry.",
    start_date=datetime(2024, 1, 1, tzinfo=timezone.utc),
    schedule=timedelta(minutes=10),
    catchup=False,
    default_args={"owner": "clipper", "retries": 1, "retry_delay": timedelta(minutes=2),
                  "on_failure_callback": capture_task_failure},
    max_active_runs=1,
    on_failure_callback=send_airflow_failure_alert,
    tags=["clipper", "operations"],
) as dag:
    PythonOperator(task_id="check_airflow_and_postgresql", python_callable=check_runtime)
