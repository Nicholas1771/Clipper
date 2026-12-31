"""Daily cleanup of queue media, Airflow logs and Airflow history."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import logging
import os
from pathlib import Path
import subprocess
import sys

import pendulum
from airflow import DAG
from airflow.configuration import conf
from airflow.operators.python import PythonOperator

from airflow_alerts import capture_task_failure, send_airflow_failure_alert
from clipper_state import load_retention_days

logger = logging.getLogger(__name__)


def clean_queue_media() -> None:
    result = subprocess.run(
        ["sudo", "-n", "/usr/local/sbin/clipper-airflow-cleanup"],
        check=False, capture_output=True, text=True, timeout=930,
    )
    if result.returncode:
        raise RuntimeError(f"Queue cleanup failed: {result.stderr[-4000:].strip()}")
    logger.info("Queue cleanup output:\n%s", result.stderr[-20000:].strip())


def clean_airflow_logs() -> None:
    keep_days = load_retention_days()["airflow_task_log"]
    cutoff = (datetime.now(timezone.utc) - timedelta(days=keep_days)).timestamp()
    root = Path(conf.get("logging", "base_log_folder"))
    files = size = 0
    for directory, _folders, names in os.walk(root, topdown=False):
        folder = Path(directory)
        for name in names:
            path = folder / name
            if path.is_symlink() or path.stat().st_mtime >= cutoff:
                continue
            size += path.stat().st_size
            path.unlink()
            files += 1
        if folder != root and not any(folder.iterdir()):
            folder.rmdir()
    logger.info("Removed %d log files (%d bytes) older than %d days.", files, size, keep_days)


def clean_airflow_history() -> None:
    keep_days = load_retention_days()["airflow_history"]
    cutoff = datetime.now(timezone.utc) - timedelta(days=keep_days)
    result = subprocess.run(
        [sys.executable, "-m", "airflow", "db", "clean",
         "--clean-before-timestamp", cutoff.isoformat(), "--skip-archive", "--yes"],
        check=False, capture_output=True, text=True, timeout=1800,
    )
    if result.returncode:
        raise RuntimeError(f"Airflow history cleanup failed: {(result.stderr or result.stdout)[-4000:].strip()}")
    logger.info("Removed Airflow history older than %d days.", keep_days)


with DAG(
    dag_id="clipper_cleanup",
    description="Daily retention cleanup; periods are in clipper.retention_policies.",
    start_date=pendulum.datetime(2024, 1, 1, tz="America/New_York"),
    schedule="0 4 * * *",
    catchup=False,
    default_args={"owner": "clipper", "retries": 0, "on_failure_callback": capture_task_failure},
    max_active_runs=1,
    is_paused_upon_creation=True,
    on_failure_callback=send_airflow_failure_alert,
    tags=["clipper", "maintenance"],
) as dag:
    PythonOperator(task_id="queue_media", python_callable=clean_queue_media, pool="clipper_workers")
    PythonOperator(task_id="airflow_logs", python_callable=clean_airflow_logs)
    PythonOperator(task_id="airflow_history", python_callable=clean_airflow_history)
