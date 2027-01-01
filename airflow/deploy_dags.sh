#!/usr/bin/env bash
set -euo pipefail

repo_root="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
source_dir="$repo_root/airflow/dags"
target_dir=/opt/clipper/airflow/dags
airflow_root=/opt/clipper/airflow
airflow_home=/var/lib/airflow
airflow_bin=/var/lib/airflow/venv/bin/airflow
database_url='postgresql+psycopg2:///airflow?host=/var/run/postgresql'

exec 9>/run/lock/clipper-airflow-deploy.lock
flock -n 9 || { echo "Another Clipper deployment is running." >&2; exit 1; }

deployment_guard() {
  sudo -u airflow env AIRFLOW_HOME="$airflow_home" \
    AIRFLOW__DATABASE__SQL_ALCHEMY_CONN="$database_url" \
    PYTHONPATH="$airflow_root" \
    /var/lib/airflow/venv/bin/python - "$1" < "$repo_root/airflow/clipper_deployment_guard.py"
}

deployment_guard pause

/var/lib/airflow/venv/bin/python "$repo_root/airflow/bootstrap_credential_key.py"

for schema_file in "$repo_root"/airflow/sql/*.sql; do
  sudo cat "$schema_file" | sudo -u postgres psql -v ON_ERROR_STOP=1 -d clipper_state
done

migration_dir="$(mktemp -d /tmp/clipper-airflow-migration.XXXXXX)"
trap 'rm -rf -- "$migration_dir"' EXIT
chmod 0755 "$migration_dir"
install -d -m 0755 "$migration_dir/common"
install -m 0644 "$repo_root/clipper-common/src/common/__init__.py" "$migration_dir/common/__init__.py"
install -m 0644 "$repo_root/clipper-common/src/common/credential_crypto.py" \
  "$migration_dir/common/credential_crypto.py"
sudo -u airflow env PYTHONPATH="$migration_dir" \
  /var/lib/airflow/venv/bin/python - < "$repo_root/airflow/migrate_state_storage.py"
sudo -u postgres psql -v ON_ERROR_STOP=1 -d clipper_state <<'SQL'
DROP TABLE IF EXISTS clipper.credential_state;
DROP TABLE IF EXISTS clipper.platform_daily_plans;
SQL
sudo -u airflow env PYTHONPATH="$migration_dir" \
  /var/lib/airflow/venv/bin/python - < "$repo_root/airflow/sync_airflow_errors.py"
rm -rf -- "$migration_dir"
trap - EXIT

sudo install -d -o root -g airflow -m 0750 "$airflow_root"
sudo install -d -o airflow -g airflow -m 0700 "$airflow_home/overlay-uploads"

shopt -s nullglob
dag_files=("$source_dir"/*.py)
if ((${#dag_files[@]} == 0)); then
  echo "No DAG Python files found in $source_dir." >&2
  exit 1
fi

python3 - "${dag_files[@]}" <<'PY'
import ast
from pathlib import Path
import sys

for filename in sys.argv[1:]:
    path = Path(filename)
    ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
PY

staging_dir="$(mktemp -d /tmp/clipper-airflow-dags.XXXXXX)"
trap 'rm -rf -- "$staging_dir"' EXIT
chmod 0755 "$staging_dir"

install -m 0644 "$repo_root/airflow/clipper_state.py" "$staging_dir/clipper_state.py"
install -m 0644 "$repo_root/airflow/airflow_alerts.py" "$staging_dir/airflow_alerts.py"
install -m 0644 "$repo_root/airflow/clipper_pipeline_setup.py" "$staging_dir/clipper_pipeline_setup.py"
install -m 0644 "$repo_root/airflow/clipper_platform_accounts.py" "$staging_dir/clipper_platform_accounts.py"
common_modules=(__init__.py alerts.py alert_subjects.py db.py job.py settings.py
  reporting_store.py candidate_store.py run_store.py
  credential_store.py credential_crypto.py reporting.py gemini_usage.py platforms.py
  creators.py cost_reports.py)
install -d -m 0755 "$staging_dir/common"
for common_module in "${common_modules[@]}"; do
  install -m 0644 "$repo_root/clipper-common/src/common/$common_module" "$staging_dir/common/$common_module"
done
for dag_file in "${dag_files[@]}"; do
  install -m 0644 "$dag_file" "$staging_dir/$(basename "$dag_file")"
done

import_errors="$(
  sudo -u airflow env \
    AIRFLOW_HOME="$airflow_home" \
    AIRFLOW__CORE__EXECUTOR=LocalExecutor \
    AIRFLOW__CORE__LOAD_EXAMPLES=False \
    AIRFLOW__CORE__DAGS_FOLDER="$staging_dir" \
    AIRFLOW__DATABASE__SQL_ALCHEMY_CONN="$database_url" \
    PYTHONPATH="$staging_dir" \
    "$airflow_bin" dags list-import-errors --output json
)"
python3 -c '
import json
import sys

text = sys.stdin.read()
decoder = json.JSONDecoder()
errors = None
for index, character in enumerate(text):
    if character != "[":
        continue
    try:
        candidate, _ = decoder.raw_decode(text[index:])
    except json.JSONDecodeError:
        continue
    if isinstance(candidate, list):
        errors = candidate
if errors is None:
    raise RuntimeError("Airflow returned no JSON import-error list.")
if errors:
    for error in errors:
        filepath = error.get("filepath", "<unknown>")
        detail = error.get("error", error)
        print(f"{filepath}: {detail}", file=sys.stderr)
    raise SystemExit(1)
' <<<"$import_errors"

# Preserve per-platform scheduler settings using the pre-deployment pause states.
sudo -u airflow env \
  AIRFLOW_HOME="$airflow_home" \
  AIRFLOW__DATABASE__SQL_ALCHEMY_CONN="$database_url" \
  /var/lib/airflow/venv/bin/python - <<'PY'
from airflow.models.dag import DagModel
from airflow.models.variable import Variable
from airflow.utils.session import create_session

with create_session() as session:
    models = session.query(DagModel).filter(DagModel.dag_id.like("clipper\\_scheduler\\_%", escape="\\")).all()
    enabled = Variable.get("clipper_scheduler_enabled", default_var={}, deserialize_json=True)
    if not isinstance(enabled, dict) or any(not isinstance(value, bool) for value in enabled.values()):
        raise RuntimeError("Invalid clipper_scheduler_enabled variable; refusing scheduler migration.")
    paused_before_deploy = Variable.get("clipper_deployment_pause_states", deserialize_json=True)
    if not isinstance(paused_before_deploy, dict):
        raise RuntimeError("Invalid deployment pause snapshot.")
    for model in models:
        enabled.setdefault(model.dag_id, not paused_before_deploy.get(model.dag_id, model.is_paused))
    Variable.set("clipper_scheduler_enabled", enabled, serialize_json=True, session=session)
PY

sudo install -o root -g airflow -m 0640 \
  "$repo_root/airflow/clipper_state.py" "$airflow_root/clipper_state.py"
sudo install -o root -g airflow -m 0640 \
  "$repo_root/airflow/airflow_alerts.py" "$airflow_root/airflow_alerts.py"
sudo install -o root -g airflow -m 0640 \
  "$repo_root/airflow/clipper_pipeline_setup.py" "$airflow_root/clipper_pipeline_setup.py"
sudo install -o root -g airflow -m 0640 \
  "$repo_root/airflow/clipper_platform_accounts.py" "$airflow_root/clipper_platform_accounts.py"
sudo install -d -o root -g airflow -m 0750 "$airflow_root/common"
for common_module in "${common_modules[@]}"; do
  sudo install -o root -g airflow -m 0640 \
    "$repo_root/clipper-common/src/common/$common_module" "$airflow_root/common/$common_module"
done
sudo install -o root -g root -m 0750 \
  "$repo_root/airflow/apply_account_configs.py" "$airflow_root/apply_account_configs.py"
sudo install -o root -g root -m 0755 \
  "$repo_root/airflow/bin/clipper-apply-account-configs" \
  /usr/local/sbin/clipper-apply-account-configs
for wrapper in clipper-airflow-platform-regenerate clipper-airflow-platform-activate clipper-airflow-platform-scheduler clipper-airflow-stage clipper-airflow-eod-report clipper-airflow-cleanup; do
  sudo install -o root -g root -m 0755 "$repo_root/airflow/bin/$wrapper" "/usr/local/sbin/$wrapper"
done
sudo install -o root -g root -m 0755 \
  "$repo_root/airflow/bin/clipper-airflow-email" \
  /usr/local/sbin/clipper-airflow-email
sudo install -o root -g root -m 0755 \
  "$repo_root/airflow/bin/clipper-airflow-account-control" \
  /usr/local/sbin/clipper-airflow-account-control
sudo install -o root -g root -m 0755 \
  "$repo_root/airflow/bin/clipper-airflow-adhoc" \
  /usr/local/sbin/clipper-airflow-adhoc
sudo install -o root -g root -m 0440 \
  "$repo_root/airflow/sudoers-airflow" /etc/sudoers.d/airflow-clipper-restart
sudo visudo -cf /etc/sudoers.d/airflow-clipper-restart

sudo -u airflow env \
  AIRFLOW_HOME="$airflow_home" \
  AIRFLOW__CORE__EXECUTOR=LocalExecutor \
  AIRFLOW__DATABASE__SQL_ALCHEMY_CONN="$database_url" \
  "$airflow_bin" pools set clipper_workers 1 "Serialize resource-intensive Clipper pipeline stages"

sudo install -d -o root -g airflow -m 0750 "$target_dir"
for dag_file in "${dag_files[@]}"; do
  name="$(basename "$dag_file")"
  sudo install -o root -g airflow -m 0640 "$staging_dir/$name" "$target_dir/.$name.deploy"
  sudo mv -f -- "$target_dir/.$name.deploy" "$target_dir/$name"
done

sudo -u airflow env \
  AIRFLOW_HOME="$airflow_home" \
  AIRFLOW__CORE__EXECUTOR=LocalExecutor \
  AIRFLOW__CORE__DAGS_FOLDER="$target_dir" \
  AIRFLOW__DATABASE__SQL_ALCHEMY_CONN="$database_url" \
  PYTHONPATH="$airflow_root" \
  /var/lib/airflow/venv/bin/python - <<'PY'
import time

from airflow.models.dag import DagModel
from airflow.utils.session import create_session
from clipper_platform_accounts import load_platform_accounts

dag_ids = [
    "_clipper_deploy_new_pipeline",
    "_clipper_create_pipeline_schedule",
    "_clipper_restart_pipeline",
    "_clipper_activate_platform_workflows",
    "clipper_scheduler",
    "clipper_eod_report",
    "clipper_cleanup",
]
accounts = load_platform_accounts()
dag_ids.extend(f"clipper_prepare_youtube_{account}" for account in accounts)
deadline = time.monotonic() + 600
while True:
    with create_session() as session:
        models = [DagModel.get_dagmodel(dag_id, session=session) for dag_id in dag_ids]
        if all(model is not None and model.is_active for model in models):
            break
    if time.monotonic() >= deadline:
        missing = [
            dag_id for dag_id, model in zip(dag_ids, models, strict=True)
            if model is None or not model.is_active
        ]
        raise SystemExit("Airflow did not register management DAGs: " + ", ".join(missing))
    time.sleep(3)
PY

for deployed_file in "$target_dir"/*.py; do
  [[ -f "$deployed_file" ]] || continue
  if [[ ! -f "$source_dir/$(basename "$deployed_file")" ]]; then
    sudo rm -- "$deployed_file"
  fi
done

deployment_guard finish
echo "Deployed ${#dag_files[@]} DAG file(s) and restored workflow pause states."
