from __future__ import annotations

from datetime import datetime, timezone
import json
import subprocess

from airflow import DAG
from airflow.models.param import Param
from airflow.operators.python import PythonOperator

from airflow_alerts import capture_task_failure, send_airflow_email, send_airflow_failure_alert


def control_account(**context: object) -> dict:
    params = context["params"]
    selector = params["account_id"].strip().lower()
    action = params["action"].strip().lower()
    result = subprocess.run(
        ["sudo", "-n", "/usr/local/sbin/clipper-airflow-account-control", selector, action],
        capture_output=True, text=True, timeout=200, check=False,
    )
    if result.returncode:
        raise RuntimeError(f"Account control failed: {result.stderr[-4000:].strip()}")
    payload = json.loads(result.stdout)
    if not isinstance(payload, dict) or not isinstance(payload.get("events"), list):
        raise RuntimeError("Account control returned an invalid result.")
    return payload


def notify_account_control(payload: dict) -> None:
    failures = []
    for event in payload["events"]:
        account = event["account_id"]
        operation = event["event"]
        if not send_airflow_email(
            subject=f"Account {operation} - {account}",
            body=(
                f"Info\nAccount: {account}\nAction: {operation}\n"
            ),
        ):
            failures.append(f"{account} {operation}")
    if failures:
        raise RuntimeError("Account control succeeded, but notification failed for: " + ", ".join(failures))


with DAG(
    dag_id="_clipper_restart_pipeline",
    description="Safely stop, start, or logically restart Airflow scheduling for one account or all.",
    start_date=datetime(2024, 1, 1, tzinfo=timezone.utc),
    schedule=None,
    catchup=False,
    params={
        "account_id": Param("all", type="string", description="Account ID, or all."),
        "action": Param("restart", type="string", enum=["restart", "stop", "start"]),
    },
    default_args={"owner": "clipper", "retries": 0, "on_failure_callback": capture_task_failure},
    max_active_runs=1,
    on_failure_callback=send_airflow_failure_alert,
    tags=["clipper", "operations"],
) as dag:
    control = PythonOperator(task_id="control_selected_accounts", python_callable=control_account)
    notify = PythonOperator(
        task_id="notify_account_control",
        python_callable=notify_account_control,
        op_args=[control.output],
        retries=2,
    )
    control >> notify
