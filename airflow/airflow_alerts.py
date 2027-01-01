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


def _record_error_event(
    dag_id: str, dag_run_id: str, task_id: str, error: str, log_url: str, dag_run: Any,
) -> None:
    if not error:
        return
    category = "airflow"
    if dag_id == "clipper_scheduler" or dag_id.startswith("clipper_prepare_youtube_"):
        category = "schedule"
    elif "ai" in task_id.lower():
        category = "ai"
    elif "source" in task_id.lower():
        category = "search"
    elif "publish" in task_id.lower():
        category = "runs"

    conf = getattr(dag_run, "conf", None) or {}
    run_id = conf.get("clip_run_id")
    account_id = None
    creator_id = None
    platform = None
    if isinstance(run_id, str):
        try:
            from clipper_state import get_clip_run

            item = get_clip_run(run_id)
            if item:
                account_id = item.get("account_id")
                creator_id = item.get("creator_id")
                platform = item.get("platform")
        except Exception:
            logger.exception("Could not enrich the stored Airflow error with clip state.")
    if account_id is None and "__" in task_id:
        parts = task_id.split("__")
        if len(parts) >= 3:
            account_id, platform = parts[-2:]
    try:
        from clipper_state import connect_state_db

        connection = connect_state_db()
        try:
            with connection:
                with connection.cursor() as cursor:
                    cursor.execute(
                        "INSERT INTO clipper.error_event "
                        "(category, dag_id, task_id, dag_run_id, run_id, account_id, creator_id, "
                        "platform, stage, error, log_url) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) "
                        "ON CONFLICT (dag_id, task_id, error_date) DO UPDATE SET "
                        "dag_run_id=EXCLUDED.dag_run_id, run_id=EXCLUDED.run_id, "
                        "error=EXCLUDED.error, log_url=EXCLUDED.log_url, occurred_at=now()",
                        (
                            category, dag_id, task_id, dag_run_id, run_id, account_id, creator_id,
                            platform, task_id, error[:8000], log_url,
                        ),
                    )
        finally:
            connection.close()
    except Exception:
        logger.exception("Could not store the Airflow error in clipper.error_event.")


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
    _record_error_event(dag_id, run_id, task_id, error_text, log_url, dag_run)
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
