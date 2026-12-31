# Production deployment

Production runs on a Linux EC2 host. Airflow executes pipeline tasks; PostgreSQL in `clipper_state` stores state and configuration, and API secrets are in SSM.

## Host paths

| Path | Contents |
|---|---|
| `/home/ubuntu/Clipper` | Repository copy (not a git checkout); workers run from here |
| `/home/ubuntu/venv` | Worker Python environment |
| `/home/ubuntu/queue/<account>/` | Media queues (`account.queue_dir`) |
| `/opt/clipper/airflow/` | DAGs and the modules DAG code imports |
| `/opt/clipper-dashboard/` | Dashboard copy |
| `/var/lib/airflow/` | `AIRFLOW_HOME`, its environment and logs |
| `/etc/default/airflow` | Airflow settings |
| `/usr/local/sbin/clipper-*` | Sudo wrappers |
| `/etc/sudoers.d/airflow-clipper-restart` | What `airflow` may run |

Services: `airflow-scheduler`, `airflow-webserver`, `clipper-dashboard`, `caddy`, `cloudflared-airflow`, `postgresql`.

## Initial host setup

On a new host, configure the instance role, then run:

```bash
sudo bash airflow/install_airflow.sh
```

The installer provisions PostgreSQL, the Airflow virtual environment and services, applies every SQL migration, and deploys DAGs. Then create the [SSM parameters](AWS_SSM.md), set `clipper.app_settings` (see [STATE.md](STATE.md#changing-configuration)), store each account's [platform credentials](PIPELINE.md#platform-credentials), and add accounts with the [`_clipper_deploy_new_pipeline`](DAGS.md#_clipper_deploy_new_pipeline) DAG.

## Deploying changes

Workers run straight from `/home/ubuntu/Clipper`, so copied code takes effect at once. **Pause first:**

```bash
cd /home/ubuntu/Clipper
sudo -u airflow env AIRFLOW_HOME=/var/lib/airflow \
  AIRFLOW__DATABASE__SQL_ALCHEMY_CONN='postgresql+psycopg2:///airflow?host=/var/run/postgresql' \
  /var/lib/airflow/venv/bin/python - pause < airflow/clipper_deployment_guard.py
```

The guard refuses while Clipper work is queued or running; wait and retry. Then, from the workstation, send the committed files (keeping Linux line endings):

```powershell
git -c core.autocrlf=false archive --format=tar.gz -o release.tar.gz HEAD
scp release.tar.gz ubuntu@HOST:/tmp/
```

On the host, extract them, delete files removed from the repository, install changed requirements, and deploy:

```bash
tar -xzf /tmp/release.tar.gz -C /home/ubuntu/Clipper && rm /tmp/release.tar.gz
cd /home/ubuntu/Clipper && sudo bash airflow/deploy_dags.sh
```

The deploy script applies SQL migrations, validates and installs DAGs, then restores the previous pause states. If it fails, workflows stay paused; fix the error and rerun it.

- A new `common` module that DAG code imports must be added to `common_modules` in `deploy_dags.sh`.
- Dashboard changes also need `sudo bash clipper-dashboard/install.sh <host>`.
- To restart Airflow (after `/etc/default/airflow` or service changes), use `sudo bash airflow/restart_airflow.sh`. It refuses active work and restores pause states once both services are up.

Never copy queue media, archives, or generated state from a workstation.

## Verify

Confirm the services are active, `airflow dags list-import-errors` is empty, and the expected DAGs are unpaused. Check the next non-rejected rows in `clipper.clip`. To check an account's publishing configuration without posting:

```bash
/home/ubuntu/venv/bin/python airflow/clipper_preflight.py ACCOUNT_ID
```

## External monitor (optional)

`airflow/clipper_external_monitor.py` publishes CloudWatch metrics (`Clipper/Production`) independently of Airflow. Install it with `sudo bash airflow/install_external_monitor.sh <instance-id> <region>`, create alarms from a workstation with `airflow/provision_external_alarms.ps1`, and allow the role the policy in `airflow/external_monitor_iam_policy.json`.
