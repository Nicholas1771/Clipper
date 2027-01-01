# State and data

PostgreSQL database `clipper_state` (schema `clipper`) holds all state and configuration. API secrets are in [SSM](AWS_SSM.md). Nothing is read from `.env` files; a missing value is an error or a column default. Airflow's metadata is a separate database, `airflow`.

Files in queue folders are media and pipeline artifacts (see [PIPELINE.md](PIPELINE.md#run-folder)), not workflow state.

## Access

Processes connect with peer authentication as their OS user: `ubuntu` runs the workers and `airflow` the DAGs. The dashboard uses the read-only role `clipperweb`. `ubuntu` may change an account's operational `status`.

`common.db.connect()` uses database `clipper_state`, or `CLIPPER_STATE_DB` if set (tests only); the standard `PG*` variables also apply.

On the host:

```bash
sudo -u postgres psql -d clipper_state
```

## Code map

| Module | Role |
|---|---|
| `common/runtime.py` | `load_runtime(account)`: account, creators, settings and secrets for one run |
| `common/settings.py` | `load_settings()` (database) and `load_secrets()` (SSM) |
| `airflow/clipper_state.py` | Account registry and validation, run claims and status changes |
| `common/job.py` | Current account and run ID, used by stores and alerts |
| `common/run_store.py` | Run rows: stages and shared reads and updates |
| `common/*_store.py` | One store per other state area: candidates, credentials, reporting |

## Changing configuration

Changes apply to the next task that loads them. An existing day plan is not rebuilt, but slots are not started for a platform whose account name has been removed.

```sql
UPDATE clipper.account SET youtube_account_name = NULL WHERE account_id = 'ACCOUNT_ID';
UPDATE clipper.account_creator_flow
SET lookback_hours = 48, minimum_view_count = 10000
WHERE account_id = 'ACCOUNT_ID' AND creator_id = 'CREATOR_ID';
UPDATE clipper.app_settings SET alert_email_to = 'you@example.com';
```

An account row that fails validation stops the scheduler DAGs from loading, so check `airflow dags list-import-errors` after editing by hand. Store platform tokens with [set_credentials.py](PIPELINE.md#platform-credentials).

## Changing the schema

Ordered SQL files in `airflow/sql` define the schema. **Every file runs again on each deploy**, so they must be idempotent. `CREATE TABLE IF NOT EXISTS` does not change an existing table: add a column with `ALTER TABLE ... ADD COLUMN IF NOT EXISTS`.

- A new account column also goes in `ACCOUNT_COLUMNS` (and a creator column in `CREATOR_COLUMNS`) in `airflow/clipper_state.py`.
- A new setting is read automatically by `load_settings()`; use it in the app's `AppConfig.from_runtime`.
- A new table is hidden from the dashboard until it is granted in `022_dashboard.sql`.

## Accounts

**`account`**: one row per account. `account_id` is an internal ID that groups an Instagram and a YouTube account; it need not match either platform name.

| Column | Type | Meaning |
|---|---|---|
| `instagram_account_name`, `youtube_account_name` | `text?` | Platform names, unique. Null: never publish there. |
| `status` | `text` | `pending`, `deploying`, `active`, `paused` (account control), `disabled`, `failed` |
| `instagram_user_id` | `text?` | Required with `instagram_account_name` |
| `owner_name` | `text` | Account owner, displayed in admin |
| `alert_email_to` | `text` | Account-specific alert recipient |
| `enabled`, `instagram_enabled`, `youtube_enabled` | `boolean` | Account and per-platform operational enablement |
| `facebook_app_id`, `youtube_client_id` | `text` | Account-specific platform client identifiers; matching client secrets are account-specific SSM SecureStrings |
| `caption_prefix` | `text?` | Text placed before captions |
| `create_datetime_utc` | `timestamp` | Registration time, UTC |

**`creator`**: creator-level state shared by every account attached to that creator. Key: `creator_id`.

| Column | Type | Meaning |
|---|---|---|
| `streamer_name`, `streamer_hashtag` | `text` | Used in captions and titles |
| `source_hashtags` | `text[]` | TikTok hashtags searched |
| `keyword_filter` | `text?` | Required keyword |
| `require_source_kick_branding` | `boolean` | Reject clips without Kick branding |
| `kick_branding_path` | `text?` | Uploaded overlay in the dashboard asset store or a repository overlay |
| `create_datetime_utc` | `timestamp` | Added time, UTC |

**`account_creator_flow`**: one named pipeline per account. Key: `account_id`, `flow_name`; multiple named flows may use the same creator. It owns each platform's minimum and target quota, posting window, minimum gap, source lookback/minimum views, YouTube source mode/category, AI/custom caption mode, caption prefix, Instagram caption/cover assets, alert CC addresses, enablement, candidate cache and current plan. There are no start-date fields: the next scheduler tick uses an enabled flow automatically. `clip.flow_name` records the flow on every run. Plan fields contain only the current flow slot slice; `clip` retains history. Queue folders are derived as `data/queue/<account>/<flow>`, and media object prefixes include both IDs. Disabling one platform skips its future unclaimed runs; a working run cannot be disabled.

## Host settings

**`app_settings`** has a single row. Defaults are in [002_app_settings.sql](../airflow/sql/002_app_settings.sql).

| Area | Columns |
|---|---|
| Sourcing | `source_attempts_per_slot`, `allow_download_bypass` |
| AI | `gemini_model`, `watermark_model`, `kick_placement_model`, `context_model`, `gemini_timeout_seconds` |
| Editing | `title_prefix`, `source_contrast`, `source_sharpness`, `watermark_top_y`, `watermark_bottom_y`, `watermark_opacity`, `watermark_size`, `watermark_font_file`, `watermark_font_name`, `kick_overlay_top_y`, `kick_overlay_bottom_y`, `trim_start_seconds`, `trim_end_seconds`, `audio_pitch_scale` |
| Publishing | `ready_stability_seconds`, `instagram_insights_api_version`, `post_view_threshold`, shared `s3_*` settings |
| Email | `alert_email_enabled`, `alert_email_smtp_host`, `alert_email_smtp_port`, `alert_email_use_tls`, `alert_email_from`, `alert_email_to`, `alert_email_timeout_seconds` |

**Account credentials** are typed columns on `account`: `instagram_access_token`, `instagram_token_type`, `instagram_page_id`, `instagram_token_expires_at`, `instagram_token_source`, `instagram_updated_at`, `youtube_refresh_token`, `youtube_updated_at`. Token values are AES-GCM ciphertext with a `v1:` prefix; the 32-byte key is in SSM. Facebook and YouTube client IDs are account columns; their client secrets are account-specific SecureStrings under `/clipper/prod/accounts/<account>/` with shared-parameter fallback. Metadata remains typed and public dashboard access to the account table is limited to safe display/status columns.

## Runs and publishing

| Table | Key | Contents |
|---|---|---|
| `clip` | `id`; one non-rejected row per `run_id` and per `(account_id, local_date, slot_key)` | Every [run](PIPELINE.md#runs) and every rejected source clip: `slot_at`, `kind`, `platform`, `stage`, `rejection_reason`, `creator_id`, `creator_name`, `queue_run_dir`, `source_clip_id`, `source_url`, `source_account_name`, `source_clip_view_count`, `source_likes`, `source_shares`, `source_comments`, `source_saves`, `source_clip_age_hours`, `viral_score`, `post_id`, `post_url`, `published_at`, `post_view_count`, `post_views_checked_at`, `error`, `execution_owner` |
| `account_creator_flow` | `account_id`, `creator_id` | Account/creator pipeline quotas, enablement, start dates, candidate cache and current per-platform plan slices |
| `admin_audit` | `id` | Admin-only before/after record for account, creator and flow changes |
| `error_event` | `id` | Dashboard-visible Airflow operational failures, categorized as schedule, airflow, AI or search |

Run queries use `clip WHERE stage <> 'rejected'`; there is no duplicate `run` view. A source clip is on at most one sourced run per account. Removing a creator flow removes its candidate cache, not clip history.

## Reports and upkeep

| Table | Contents |
|---|---|
| `reporting_apify` | Search usage (`results` is successful pages; the name predates Litescrape) |
| `reporting_gemini` | Gemini calls, tokens and cost |
| `retention_policies` | Cleanup periods, see [DAGS.md](DAGS.md#clipper_cleanup) |

The view `ai_costs` gives CAD cost per AI call. Times and amounts stored as `text` in the reporting tables are not PostgreSQL date or numeric types.

`source_attempts_per_slot` is the number of complete sourcing cycles attempted for one scheduled slot. A cycle first considers the persistent candidate cache; if it has no eligible item, that cycle makes a fresh provider request, whose page count is determined by the provider client. It is not a fixed number of pages.
