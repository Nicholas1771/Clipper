from __future__ import annotations

from datetime import datetime, timezone
import json
import shutil
import subprocess
import time
from typing import Any

from airflow import DAG
from airflow.models.dag import DagModel
from airflow.models.param import Param
from airflow.operators.python import PythonOperator
from airflow.utils.session import create_session

from airflow_alerts import capture_task_failure, send_airflow_failure_alert
from clipper_state import PROVISIONED_STATUSES, get_account, register_new_account
from clipper_pipeline_setup import (
    OVERLAY_UPLOAD_DIR,
    SHARED_SCHEDULER_DAG_ID,
    account_config_for_run,
    account_platform_dag_ids,
    prepare_overlay_upload,
)


def register_account(**context: Any) -> dict[str, Any]:
    dag_run = context["dag_run"]
    config = account_config_for_run(dag_run.conf, context["params"], get_account)
    config, overlay_upload_id = prepare_overlay_upload(config)
    try:
        if overlay_upload_id:
            existing = get_account(config["account_id"])
            if existing and existing["status"] not in {"pending", "failed"}:
                raise ValueError(
                    "Uploaded overlays are only accepted for new or failed account provisioning; "
                    "updating an existing account is not available."
                )
        register_new_account(config)
    except Exception:
        if overlay_upload_id:
            shutil.rmtree(OVERLAY_UPLOAD_DIR / overlay_upload_id)
        raise
    return {
        "account_id": config["account_id"].strip().lower(),
        "overlay_upload_id": overlay_upload_id,
    }


def apply_account_config(ti: Any) -> dict[str, Any]:
    registered = ti.xcom_pull(task_ids="register_account")
    account_id = registered["account_id"]
    command = ["sudo", "-n", "/usr/local/sbin/clipper-apply-account-configs", account_id]
    if registered["overlay_upload_id"]:
        command.append(registered["overlay_upload_id"])
    try:
        result = subprocess.run(command, check=False, capture_output=True, text=True, timeout=600)
    finally:
        if registered["overlay_upload_id"]:
            shutil.rmtree(OVERLAY_UPLOAD_DIR / registered["overlay_upload_id"], ignore_errors=True)
    if result.returncode:
        raise RuntimeError(f"Account provisioning failed: {result.stderr[-4000:].strip()}")
    account = get_account(account_id)
    if account is None or account["status"] not in PROVISIONED_STATUSES:
        raise RuntimeError(f"Account {account_id} was not provisioned successfully.")
    return {"account_id": account_id}


def enable_platform_dags(ti: Any) -> list[str]:
    deployed = ti.xcom_pull(task_ids="apply_account_config")
    account_id = deployed["account_id"]
    dag_ids = account_platform_dag_ids(account_id)
    deadline = time.monotonic() + 600

    while True:
        with create_session() as session:
            models = [DagModel.get_dagmodel(dag_id, session=session) for dag_id in dag_ids]
            scheduler = DagModel.get_dagmodel(SHARED_SCHEDULER_DAG_ID, session=session)
            if all(model is not None and model.is_active for model in models) and scheduler is not None and scheduler.is_active:
                if scheduler.is_paused:
                    raise RuntimeError("The shared scheduler is paused; unpause it before deploying a pipeline.")
                for model in models:
                    if model.is_paused:
                        model.set_is_paused(is_paused=False, session=session)
                return list(dag_ids)
        if time.monotonic() >= deadline:
            missing = [
                dag_id for dag_id, model in zip(dag_ids, models, strict=True)
                if model is None or not model.is_active
            ]
            if scheduler is None or not scheduler.is_active:
                missing.append(SHARED_SCHEDULER_DAG_ID)
            raise TimeoutError(
                "Airflow did not parse the new account's platform DAGs within 10 minutes: "
                + ", ".join(missing)
            )
        time.sleep(5)


def activate_platform_schedules(ti: Any) -> list[dict[str, Any]]:
    deployed = ti.xcom_pull(task_ids="apply_account_config")
    result = subprocess.run(
        ["sudo", "-n", "/usr/local/sbin/clipper-airflow-platform-activate", deployed["account_id"]],
        check=False,
        capture_output=True,
        text=True,
        timeout=200,
    )
    if result.returncode:
        raise RuntimeError(f"Platform activation failed: {result.stderr[-4000:].strip()}")
    activation = json.loads(result.stdout)
    if (
        not isinstance(activation, list)
        or len(activation) != 1
        or activation[0].get("account_id") != deployed["account_id"]
    ):
        raise RuntimeError("Platform activation returned an invalid result.")
    return activation


with DAG(
    dag_id="_clipper_deploy_new_pipeline",
    description="Provision an account and activate its scheduled platform pipeline.",
    start_date=datetime(2024, 1, 1, tzinfo=timezone.utc),
    schedule=None,
    catchup=False,
    params={
        "account_config": Param(
            {},
            type="object",
            description=(
                "Columns of clipper.account plus a creators list with creator and account_creator_flow settings. "
                "Optional overlay_images maps creator_id to base64 PNG/JPEG data. "
                "Alternatively provide account_id to deploy its existing PostgreSQL configuration."
            ),
        ),
        "account_id": Param(
            "",
            type="string",
            description="Optional PostgreSQL account ID to deploy when account_config is empty.",
        ),
    },
    default_args={"owner": "clipper", "retries": 0, "on_failure_callback": capture_task_failure},
    max_active_runs=1,
    on_failure_callback=send_airflow_failure_alert,
    tags=["clipper", "deployment"],
) as dag:
    register = PythonOperator(
        task_id="register_account",
        python_callable=register_account,
    )
    deploy = PythonOperator(
        task_id="apply_account_config",
        python_callable=apply_account_config,
    )
    enable = PythonOperator(
        task_id="enable_platform_dags",
        python_callable=enable_platform_dags,
    )
    activate = PythonOperator(
        task_id="activate_platform_schedules",
        python_callable=activate_platform_schedules,
    )
    register >> deploy >> enable >> activate
