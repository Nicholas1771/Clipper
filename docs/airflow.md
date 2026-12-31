# Airflow

Airflow is the only scheduler and orchestrator. A shared minute-level scheduler dispatches account/platform runs from PostgreSQL plans; pipeline tasks execute Sourcer, AI, Editor, and Publisher as isolated short-lived workers. The `clipper_workers` pool serializes resource-intensive work.

Airflow metadata and DAG history use PostgreSQL database `airflow`; Clipper account, plan, run, stage, credential, and reporting state use PostgreSQL database `clipper_state`.

## UI

The webserver listens on `127.0.0.1:8080` by default. The Cloudflare quick tunnel can be used for temporary HTTPS access; get its current URL from:

```bash
sudo journalctl -u cloudflared-airflow.service --no-pager
```

That URL may change after the tunnel restarts. A stable bookmark requires a named Cloudflare Tunnel with a controlled hostname. See [AWS and secrets](aws-ssm.md) before changing network exposure.

The Airflow admin password is stored as a SecureString in Parameter Store. Do not put it in DAG configuration or logs.

## Daily cleanup

The `clipper_cleanup` DAG runs at 4 a.m. Eastern. Retention periods are stored in `clipper.retention_policies` and read on every run.

| `item` | Default days | Removes |
|---|---|---|
| `published_video` | 5 | Source and edited videos of published runs, after a successful YouTube replay boundary and outside the current replay plan |
| `frame_image` | 7 | Still images of published runs |
| `unfinished_run` | 7 | Never-published run folders, except those a clip run still uses or whose publish is uncertain |
| `airflow_task_log` | 7 | Airflow log files |
| `airflow_history` | 14 | Airflow metadata rows (`airflow db clean`) |

To change a period, on the host:

```bash
sudo -u postgres psql -d clipper_state -c "UPDATE clipper.retention_policies SET keep_days = 10, updated_at = now() WHERE item = 'airflow_task_log'"
```

Queue media is cleaned only for active and paused accounts. The system journal is capped at 200 MB by `install_airflow.sh`.

## Operations

Use the account provisioning DAG for new accounts, platform activation for schedule cutovers, and account control DAGs to pause or resume work. These controls do not interrupt active publishing tasks. Database migrations and DAG deployment are performed by `airflow/deploy_dags.sh`.

For a failed run, inspect its task log and the matching `clipper.clip_runs` row for `status`, `stage`, and `error`. Clip pipelines run source, AI, editor, and publisher stages; a YouTube replay executes in the source task. A `publish_uncertain` outcome must be checked against the external platform before reconciliation or retry to avoid duplicate posts.

YouTube preparation gets three attempts with backoff. If all fail, the slot is marked `failed` with the error and no further attempts are made for it. The scheduler and preparation DAGs send at most one alert per task per hour. Their alerts are task-level callbacks, because Airflow cannot run a DAG-level callback reliably on a DAG with mapped tasks.

The 11 p.m. Eastern EOD report ranks Instagram posts by their cumulative view counts. Each day it checks posts published within the preceding 72 hours and the current Eastern calendar month; posts first exceeding 1,000 views are tracked and refreshed daily through month end. The list resets at the start of the next month, and prior-month posts are not rediscovered. Failed lookups are reported, and a tracked post's last available count is marked with its check time.

Instagram view lookups require the saved account token with insights access. YouTube view rankings are not currently included. Deploy the migrations with `airflow/deploy_dags.sh` before enabling the updated report.
