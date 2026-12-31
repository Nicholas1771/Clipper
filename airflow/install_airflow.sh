#!/usr/bin/env bash
set -euo pipefail

repo_root=/home/ubuntu/Clipper
airflow_home=/var/lib/airflow
airflow_venv=/var/lib/airflow/venv
airflow_dags=/opt/clipper/airflow/dags
airflow_root=/opt/clipper/airflow
airflow_version=2.11.2
python_version=3.12
database_url='postgresql+psycopg2:///airflow?host=/var/run/postgresql'
airflow_ui_host=${AIRFLOW_UI_HOST:-127.0.0.1}

if [[ "$airflow_ui_host" != 127.0.0.1 && "$airflow_ui_host" != 0.0.0.0 ]]; then
  echo "AIRFLOW_UI_HOST must be 127.0.0.1 or 0.0.0.0." >&2
  exit 1
fi

sudo apt-get update
sudo DEBIAN_FRONTEND=noninteractive apt-get install -y \
  postgresql postgresql-contrib python3-venv python3-dev build-essential libpq-dev ffmpeg
sudo systemctl enable --now postgresql

if ! getent group airflow >/dev/null; then
  sudo groupadd --system airflow
fi
if ! id airflow >/dev/null 2>&1; then
  sudo useradd --system --create-home --home-dir "$airflow_home" \
    --shell /usr/sbin/nologin --gid airflow airflow
fi

if ! sudo -u postgres psql -tAc "SELECT 1 FROM pg_roles WHERE rolname='airflow'" | grep -q 1; then
  sudo -u postgres createuser --no-createdb --no-superuser --no-createrole --login airflow
fi
if ! sudo -u postgres psql -tAc "SELECT 1 FROM pg_database WHERE datname='airflow'" | grep -q 1; then
  sudo -u postgres createdb --owner=airflow airflow
fi
sudo -u postgres psql -v ON_ERROR_STOP=1 -c "ALTER ROLE airflow SET statement_timeout = '60s';"
sudo -u postgres psql -v ON_ERROR_STOP=1 -c "ALTER SYSTEM SET shared_buffers = '128MB';"
sudo -u postgres psql -v ON_ERROR_STOP=1 -c "ALTER SYSTEM SET max_connections = '30';"
sudo systemctl restart postgresql

if ! sudo -u postgres psql -tAc "SELECT 1 FROM pg_database WHERE datname='clipper_state'" | grep -q 1; then
  sudo -u postgres createdb --owner=airflow clipper_state
fi
if ! sudo -u postgres psql -tAc "SELECT 1 FROM pg_roles WHERE rolname='ubuntu'" | grep -q 1; then
  sudo -u postgres createuser --no-createdb --no-superuser --no-createrole --login ubuntu
fi

sudo -u airflow python3 -m venv "$airflow_venv"
sudo -u airflow "$airflow_venv/bin/pip" install --upgrade pip
sudo -u airflow "$airflow_venv/bin/pip" install \
  "apache-airflow[postgres,fab]==${airflow_version}" \
  --constraint "https://raw.githubusercontent.com/apache/airflow/constraints-${airflow_version}/constraints-${python_version}.txt"
sudo -u airflow "$airflow_venv/bin/pip" install boto3 \
  --constraint "https://raw.githubusercontent.com/apache/airflow/constraints-${airflow_version}/constraints-${python_version}.txt"
if [[ ! -x /home/ubuntu/venv/bin/pip ]]; then
  sudo -u ubuntu python3 -m venv /home/ubuntu/venv
fi
requirement_args=()
for requirements in "$repo_root"/clipper-*/requirements.txt; do
  requirement_args+=(-r "$requirements")
done
sudo -u ubuntu /home/ubuntu/venv/bin/pip install "${requirement_args[@]}" boto3

sudo install -d -o root -g airflow -m 750 "$airflow_dags"
sudo install -d -o root -g airflow -m 750 "$airflow_root/sql"
for migration in "$repo_root"/airflow/sql/*.sql; do
  migration_name=$(basename "$migration")
  sudo install -o root -g airflow -m 640 \
    "$migration" "$airflow_root/sql/$migration_name"
  sudo cat "$airflow_root/sql/$migration_name" | sudo -u postgres psql -v ON_ERROR_STOP=1 -d clipper_state
done
sudo install -o root -g airflow -m 640 \
  "$repo_root/airflow/bootstrap_admin.py" /opt/clipper/airflow/bootstrap_admin.py
cat <<EOF | sudo tee /etc/default/airflow >/dev/null
AIRFLOW_HOME=$airflow_home
AIRFLOW__CORE__EXECUTOR=LocalExecutor
AIRFLOW__CORE__DAGS_FOLDER=$airflow_dags
AIRFLOW__CORE__LOAD_EXAMPLES=False
AIRFLOW__CORE__DAGS_ARE_PAUSED_AT_CREATION=True
AIRFLOW__CORE__PARALLELISM=2
AIRFLOW__CORE__MAX_ACTIVE_TASKS_PER_DAG=1
AIRFLOW__DATABASE__SQL_ALCHEMY_CONN=$database_url
AIRFLOW__SCHEDULER__PARSING_PROCESSES=1
AIRFLOW__SCHEDULER__MIN_FILE_PROCESS_INTERVAL=60
AIRFLOW__WEBSERVER__WEB_SERVER_HOST=$airflow_ui_host
AIRFLOW__WEBSERVER__WEB_SERVER_PORT=8080
AIRFLOW__WEBSERVER__WORKERS=1
AIRFLOW__WEBSERVER__EXPOSE_CONFIG=False
PYTHONPATH=$airflow_root
EOF
sudo chmod 644 /etc/default/airflow

sudo install -D -o root -g root -m 644 \
  "$repo_root/airflow/systemd/airflow-scheduler.service" \
  /etc/systemd/system/airflow-scheduler.service
sudo install -D -o root -g root -m 644 \
  "$repo_root/airflow/systemd/airflow-webserver.service" \
  /etc/systemd/system/airflow-webserver.service
sudo install -D -o root -g root -m 644 \
  "$repo_root/airflow/systemd/journald-clipper.conf" \
  /etc/systemd/journald.conf.d/clipper.conf
sudo systemctl restart systemd-journald
sudo systemctl daemon-reload

sudo install -o root -g root -m 440 \
  "$repo_root/airflow/sudoers-airflow" /etc/sudoers.d/airflow-clipper-restart
sudo visudo -cf /etc/sudoers.d/airflow-clipper-restart

sudo systemctl enable postgresql
sudo -u airflow env AIRFLOW_HOME="$airflow_home" \
  AIRFLOW__CORE__EXECUTOR=LocalExecutor \
  AIRFLOW__DATABASE__SQL_ALCHEMY_CONN="$database_url" \
  "$airflow_venv/bin/airflow" db migrate
# The deploy script waits for the scheduler to register DAGs, so it must already be running.
sudo systemctl enable --now airflow-scheduler.service
sudo bash "$repo_root/airflow/deploy_dags.sh"
sudo -u airflow env AIRFLOW_HOME="$airflow_home" \
  AIRFLOW__CORE__EXECUTOR=LocalExecutor \
  AIRFLOW__DATABASE__SQL_ALCHEMY_CONN="$database_url" \
  "$airflow_venv/bin/python" /opt/clipper/airflow/bootstrap_admin.py

sudo systemctl enable --now airflow-scheduler.service airflow-webserver.service
sudo systemctl is-active airflow-scheduler.service airflow-webserver.service
