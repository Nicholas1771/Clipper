# State and data

PostgreSQL database `clipper_state` holds all state and configuration, and API secrets are in [SSM](aws-ssm.md). Nothing is read from `.env` files or application environment variables; a missing value is an error or a column default.

PostgreSQL stores:

- Accounts and their creators: names, quotas, sourcing filters, branding, schedules, and stop/start status (`account`, `account_creator`)
- Host-wide settings (`app_settings`)
- Instagram and YouTube tokens (`credential_state`)
- Run and stage status, creator snapshots, candidate caches, attempted and published clip IDs, replay plans, publish outcomes, and usage ledgers

See the [state schema](state-schema.md) for every table and column. Ordered SQL files in `airflow/sql` define the schema; deploy them before code that depends on a new migration.

## Changing configuration

Edit rows on the host; changes apply to the next task that loads them. A day's plan that already exists is not rebuilt, but its slots are not started for a platform whose account name has been removed.

```bash
sudo -u postgres psql -d clipper_state
```

```sql
UPDATE clipper.account SET youtube_account_name = NULL WHERE account_id = 'ACCOUNT_ID';
UPDATE clipper.account_creator SET lookback_hours = 48, minimum_view_count = 10000
 WHERE account_id = 'ACCOUNT_ID' AND creator_id = 'CREATOR_ID';
UPDATE clipper.app_settings SET alert_email_to = 'you@example.com';
```

An account row that fails validation stops the scheduler DAGs from loading, so check `airflow dags list-import-errors` after editing by hand. Store platform tokens with [set_credentials.py](publisher.md#platform-credentials).

## Database access

Processes connect as their OS user with peer authentication: `ubuntu` runs the workers and `airflow` the DAGs. `ubuntu` may change only an account's `status` and `platform_start_date`. The only application environment variable is `CLIPPER_STATE_DB`, which tests use to point at a disposable database instead of `clipper_state`.

Files in queue and archive directories are media and pipeline artifacts: source manifests, rendered videos, AI/editor outputs, and diagnostic images. They are not workflow state and do not replace PostgreSQL records. Prompts and code assets are versioned with the repository.
