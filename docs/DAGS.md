# DAGs

Airflow 2.11 is the only scheduler. DAG files are in `airflow/dags`; [deploy_dags.sh](../airflow/deploy_dags.sh) installs them.

## How DAGs run work

- DAG code runs as user `airflow` and imports the modules in `/opt/clipper/airflow`.
- Work runs as `ubuntu` from `/home/ubuntu/Clipper`, through root-owned wrappers in `airflow/bin` that `airflow` may call with `sudo` ([sudoers-airflow](../airflow/sudoers-airflow)). Each wrapper starts a transient `systemd-run` unit.
- `LocalExecutor`, parallelism 2, one active task per DAG. The one-slot pool `clipper_workers` serializes heavy work.
- Secrets never pass through DAG parameters or XCom.

| Wrapper (`/usr/local/sbin/`) | Runs |
|---|---|
| `clipper-airflow-platform-scheduler` | Plan generation and dispatch |
| `clipper-airflow-stage` | One pipeline stage (`clipper-airflow-stage-<account>-<hash>-<stage>`, 2-hour limit) |
| `clipper-airflow-adhoc` | Creates a manual run |
| `clipper-airflow-platform-regenerate`, `-activate` | Move pending slots; validate immediate flow activation |
| `clipper-airflow-account-control` | Stop, start, restart |
| `clipper-airflow-eod-report`, `-cleanup`, `-email` | Report, queue cleanup, alert email |
| `clipper-apply-account-configs` | Account provisioning (as root) |

## Overview

| DAG | Schedule | Purpose |
|---|---|---|
| [`clipper_scheduler`](#clipper_scheduler) | every minute | Plan and dispatch slots |
| [`clipper_prepare_youtube_<account>`](#clipper_prepare_youtube_account) | triggered | Prepare a due YouTube slot |
| [`clipper_publish_clip_<account>_<platform>`](#clipper_publish_clip_account_platform) | triggered | Run one clip |
| [`clipper_eod_report`](#clipper_eod_report) | 23:00 Eastern | Daily email report |
| [`clipper_cleanup`](#clipper_cleanup) | 04:00 Eastern | Retention |
| [`clipper_production_health`](#clipper_production_health) | every 10 minutes | Health checks |
| [`_clipper_deploy_new_pipeline`](#_clipper_deploy_new_pipeline) | manual | Add an account |
| [`_clipper_create_pipeline_schedule`](#_clipper_create_pipeline_schedule) | manual | Regenerate pending slots |
| [`_clipper_activate_platform_workflows`](#_clipper_activate_platform_workflows) | manual | Start scheduling an account |
| [`_clipper_restart_pipeline`](#_clipper_restart_pipeline) | manual | Stop, start or restart accounts |

Per-account DAGs are created for every `active` or `paused` account.

## clipper_scheduler

For each account and platform:

```text
enabled -> generate_plan -> find_due -> trigger_clip                         (Instagram)
enabled -> generate_plan -> find_youtube_preparation -> trigger_preparation  (YouTube)
```

- `enabled` reads the Airflow variable `clipper_scheduler_enabled`, keyed `clipper_scheduler_<account>_<platform>` (default on).
- `generate_plan` builds today's plan if missing, and emails the schedule when it does. A failed email is not retried.
- `find_due` returns at most one due run for each creator; pipeline DAG runs use their run IDs, so different creators no longer block each other. A failed trigger puts that run back to `pending`.
- YouTube is prepared in its own DAG so a busy worker pool never blocks Instagram.

See [scheduling rules](PIPELINE.md#scheduling).

## clipper_prepare_youtube_&lt;account&gt;

`find_due -> trigger_clip`. Dispatches a due YouTube slot; for ranked accounts it first ranks Instagram clips. Runs in `clipper_workers`. It is tried three times with exponential backoff; if all fail, the due YouTube slots are marked `failed`.

## clipper_publish_clip_&lt;account&gt;_&lt;platform&gt;

```text
resolve_run -> source -> clip_has_remaining_stages -> ai -> editor -> publisher
```

- Parameter `creator_id`: trigger by hand to make a one-off clip for that creator.
- A ranked YouTube replay does everything in `source`; the later tasks are skipped.
- `source` retries up to 10 times, one minute apart, only while the run is still unclaimed. Nothing else retries: check the platform before repeating a failed publish.
- One run at a time, with a 2 h 10 min timeout. On failure the run is finalized (`failed` or `publish_uncertain`) once its worker has stopped.

See [pipeline stages](PIPELINE.md).

## clipper_eod_report

One task, `send_eod_report`: per-creator scheduled and posted counts, search and AI cost, and the month's Instagram posts above `app_settings.post_view_threshold` views (posts from the last 72 hours are checked daily; counts are kept in `clip.post_view_count` and rechecked through month end). Running it again sends the report again.

## clipper_cleanup

Three independent tasks: `queue_media`, `airflow_logs`, `airflow_history`. Periods are in `clipper.retention_policies`.

| `item` | Default days | Removes |
|---|---|---|
| `published_video` | 5 | Videos of published runs, after a later successful YouTube replay and not used by the latest replay day |
| `frame_image` | 7 | Still images of published runs |
| `unfinished_run` | 7 | Never-published run folders, except those in use or with an uncertain publish |
| `airflow_task_log` | 7 | Airflow log files |
| `airflow_history` | 14 | Airflow metadata rows (`airflow db clean`) |

```sql
UPDATE clipper.retention_policies SET keep_days = 10, updated_at = now() WHERE item = 'airflow_task_log';
```

Only `active` and `paused` accounts are cleaned. The system journal is capped at 200 MB.

## clipper_production_health

Checks that the Airflow services and PostgreSQL are active, the account registry is valid, and `http://127.0.0.1:8080/health` is healthy. One retry.

## _clipper_deploy_new_pipeline

`register_account -> apply_account_config -> enable_platform_dags -> activate_platform_schedules`

Parameters: `account_config` (the `clipper.account` columns plus a `creators` list containing creator and flow columns; optional `overlay_images` maps creator ID to base64 PNG or JPEG, max 4 MiB), or `account_id` to deploy an account already in the database.

The account is checked (configuration, asset files, credentials) before it becomes `active`, and the next scheduler tick creates its enabled flow schedules. Store credentials first with [set_credentials.py](PIPELINE.md#platform-credentials). Overlay uploads apply only to new or failed accounts; they are installed under `clipper-editor/overlays/kick/accounts/<account>/`. To add an overlay by hand, use `airflow/upload_overlay_asset.py`.

## _clipper_create_pipeline_schedule

Parameters: `account_id` (or `all`), `platform`. Re-times today's **pending** slots for one platform and emails the new times. It refuses while the account has active work, and never moves ranked replay slots.

## _clipper_activate_platform_workflows

Parameters: `account_id` (or `all`), `allow_uncertain`. Validates that the account and workflows are ready for the next scheduler tick. It refuses unresolved publishes unless `allow_uncertain` accepts the risk of a duplicate post.

## _clipper_restart_pipeline

Parameters: `account_id` (or `all`), `action`:

- `stop`: set the account `paused` (refused while it has active work).
- `start`: set it `active`.
- `restart`: both; refused if already stopped.

Each change is emailed. It does not interrupt running publishes.

## Alerts

Failed DAGs email the run, task, error and log link. `clipper_scheduler` and the YouTube preparation DAGs alert at most once per task per hour, from task-level callbacks because Airflow cannot run a DAG-level callback reliably with mapped tasks. Variables used: `clipper_alert_sent__<dag>__<task>`, `clipper_scheduler_enabled`, `clipper_deployment_pause_states` (deploys) and `clipper_scheduler_cutover_complete`.

## Airflow UI

The webserver listens only on `127.0.0.1:8080`. The `cloudflared-airflow` service gives a temporary HTTPS address:

```bash
sudo journalctl -u cloudflared-airflow.service --no-pager
```

The address changes when the tunnel restarts. The admin password is in SSM (`airflow-admin-password`). See [AWS_SSM.md](AWS_SSM.md) before changing network exposure.

## Debugging a run

1. Find it in `clipper.clip` (`stage <> 'rejected'`): [`stage`](PIPELINE.md#runs), `error`, `queue_run_dir`. Rejected clips are separate `stage = 'rejected'` rows.
2. Read the task log in the Airflow UI, or the worker unit's journal: `sudo journalctl -u 'clipper-airflow-stage-<account>-*'`.
3. For `publish_uncertain`, check the platform and [reconcile](PIPELINE.md#uncertain-publishes) before anything else.
