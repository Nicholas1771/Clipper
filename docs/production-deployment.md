# Production deployment

Production runs on the Linux EC2 host. Airflow executes pipeline tasks; PostgreSQL in `clipper_state` stores all state and configuration.

## Initial host setup

On a new host, configure the instance role, then run:

```bash
sudo bash airflow/install_airflow.sh
```

The installer provisions PostgreSQL, the Airflow virtual environment and services, applies every ordered SQL migration, and deploys DAGs. Then create the [SSM parameters](aws-ssm.md), set `clipper.app_settings` (see [State and data](state.md#changing-configuration)), store each account's [platform credentials](publisher.md#platform-credentials), and provision accounts with the `_clipper_deploy_new_pipeline` DAG.

## Deploying changes

`/home/ubuntu/Clipper` is a copy of the repository, not a git checkout. Before replacing it, pause Clipper workflows:

```bash
cd /home/ubuntu/Clipper
sudo -u airflow env AIRFLOW_HOME=/var/lib/airflow \
  AIRFLOW__DATABASE__SQL_ALCHEMY_CONN='postgresql+psycopg2:///airflow?host=/var/run/postgresql' \
  /var/lib/airflow/venv/bin/python - pause < airflow/clipper_deployment_guard.py
```

The guard refuses to pause while Clipper work is queued or running; wait and retry. Copy the committed files to the host (`git archive --format=tar HEAD` on the workstation, then extract over `/home/ubuntu/Clipper`), remove files that were deleted from the repository, install changed application dependencies, then deploy:

```bash
sudo bash airflow/deploy_dags.sh
```

The deploy script applies SQL migrations, validates and installs DAGs, then restores the previous pause states. If deployment fails, workflows stay paused; resolve the error and rerun it. DAG changes are discovered without a scheduler restart.

When configuration or dependency changes require an Airflow restart, use `sudo bash airflow/restart_airflow.sh`. It refuses active work or an unfinished deployment, pauses workflows, restarts both Airflow services, and restores their prior pause states only after both services are active. If it fails after pausing, repair the services and restore the snapshot with the deployment guard's `resume` command.

Never copy queue media, archives, or generated state from a workstation.

## Verify

Confirm `airflow-scheduler.service` and `airflow-webserver.service` are active, inspect `airflow dags list-import-errors`, and verify expected account/platform DAGs are enabled. Monitor the DAG run and `clipper.clip_runs` in PostgreSQL after the first scheduled run.
