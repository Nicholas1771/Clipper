#!/usr/bin/env bash
set -euo pipefail

repo_root="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
exec 9>/run/lock/clipper-airflow-deploy.lock
flock -n 9 || { echo "Another Clipper deployment or restart is running." >&2; exit 1; }

deployment_guard() {
  sudo -u airflow env AIRFLOW_HOME=/var/lib/airflow \
    AIRFLOW__DATABASE__SQL_ALCHEMY_CONN='postgresql+psycopg2:///airflow?host=/var/run/postgresql' \
    PYTHONPATH=/opt/clipper/airflow \
    /var/lib/airflow/venv/bin/python - "$1" < "$repo_root/airflow/clipper_deployment_guard.py"
}

deployment_guard pause-restart
sudo systemctl restart airflow-scheduler.service airflow-webserver.service
sudo systemctl is-active --quiet airflow-scheduler.service
sudo systemctl is-active --quiet airflow-webserver.service
deployment_guard resume
