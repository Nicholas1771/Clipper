from __future__ import annotations

import logging
import json
import subprocess
import time
from typing import Any


logger = logging.getLogger(__name__)

# DAGs started every minute would otherwise email every minute while one fault persists.
ALERT_REPEAT_SECONDS = 3600


def _is_throttled(dag_id: str) -> bool:
    return dag_id == "clipper_scheduler" or dag_id.startswith("clipper_prepare_youtube_")


def _alerted_recently(dag_id: str, task_id: str) -> bool:
    try:
        from airflow.models.variable import Variable

        key = f"clipper_alert_sent__{dag_id}__{task_id}"
        now = time.time()
        if now - float(Variable.get(key, default_var=0)) < ALERT_REPEAT_SECONDS:
            return True
        Variable.set(key, str(now))
    except Exception:
        logger.exception("Could not check whether this alert was recently sent; sending it.")
    return False


def send_airflow_email(
    *,
    subject: str,
    body: str,
    include_platform: bool = False,
    include_account: bool = False,
) -> bool:
    payload = json.dumps({
        "subject": subject,
        "body": body,
        "include_platform": include_platform,
        "include_account": include_account,
    })
    try:
        result = subprocess.run(
            ["sudo", "-n", "/usr/local/sbin/clipper-airflow-email"],
            input=payload, text=True, capture_output=True, timeout=90, check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        logger.exception("Could not run the Airflow email helper.")
        return False
    if result.returncode:
        logger.error("Airflow email helper failed: %s", result.stderr[-2000:].strip())
        return False
    return True


def capture_task_failure(context: dict[str, Any]) -> None:
    task = context.get("task_instance")
    error = context.get("exception")
    if task is None or error is None:
        return
    try:
        from airflow.utils.log.secrets_masker import redact

        chain = []
        current: BaseException | None = error if isinstance(error, BaseException) else None
        while current is not None and len(chain) < 4:
            chain.append(str(current))
            current = current.__cause__
        detail = "\nCaused by: ".join(chain) if chain else str(error)
        task.xcom_push(key="clipper_failure_detail", value={
            "task_id": task.task_id,
            "error": redact(detail[-8000:]),
            "log_url": task.log_url,
        })
    except Exception:
        logger.exception("Could not save redacted task failure details for the DAG alert.")


def send_airflow_failure_alert(context: dict[str, Any]) -> None:
    dag_run = context.get("dag_run")
    task_instance = context.get("task_instance")
    dag = context.get("dag")
    dag_id = getattr(dag_run, "dag_id", None) or getattr(dag, "dag_id", None) or getattr(task_instance, "dag_id", "unknown")
    run_id = getattr(dag_run, "run_id", None) or getattr(task_instance, "run_id", "unknown")
    task_id = getattr(task_instance, "task_id", "unknown")
    log_url = getattr(task_instance, "log_url", "unavailable")
    error = context.get("exception")
    if error is None and dag_run is not None and task_instance is not None:
        try:
            for failed in dag_run.get_task_instances():
                if failed.state != "failed":
                    continue
                details = task_instance.xcom_pull(
                    task_ids=failed.task_id, key="clipper_failure_detail", map_indexes=failed.map_index,
                )
                if isinstance(details, dict) and details.get("error"):
                    error = details["error"]
                    task_id = details.get("task_id") or failed.task_id
                    log_url = details.get("log_url") or log_url
                    break
        except Exception:
            logger.exception("Could not retrieve task failure details for the DAG alert.")
    if error is None and dag_run is not None:
        clip_run_id = (getattr(dag_run, "conf", None) or {}).get("clip_run_id")
        try:
            if not clip_run_id and task_instance is not None:
                clip_run_id = task_instance.xcom_pull(task_ids="resolve_run")
            if clip_run_id:
                from clipper_state import get_clip_run

                run = get_clip_run(clip_run_id)
                if run:
                    error = run.get("error")
        except Exception:
            logger.exception("Could not retrieve the failed clip's stored error.")
    error_text = str(error).strip() if error is not None else ""
    if _is_throttled(dag_id) and _alerted_recently(dag_id, task_id):
        logger.warning("Suppressing a repeat alert for %s.%s.", dag_id, task_id)
        return
    body = "\n".join(
        (
            "Info",
            f"DAG: {dag_id}",
            f"Run: {run_id}",
            f"Task: {task_id}",
            "",
            "Error",
            f"Details: {error_text or 'Unavailable in the DAG failure context; inspect task logs.'}",
            f"Task log: {log_url}",
        )
    )
    send_airflow_email(
        subject=f"Airflow failure - {dag_id}",
        body=body,
        include_platform=False,
        include_account=False,
    )
