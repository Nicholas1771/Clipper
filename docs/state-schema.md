# PostgreSQL state schema

These are the application tables in database `clipper_state`, schema `clipper`, after the ordered migrations in `airflow/sql` have been applied. Airflow's own database is separate. `timestamptz` means timestamp with time zone. Columns marked `?` are nullable; other columns are required. Keys are listed as PK; `jsonb` values are application-defined payloads, not separate tables.

## Accounts and settings

- **account**: all per-account state, one row per account. PK: `account_id`, an internal ID that groups an Instagram and a YouTube account; it does not have to match either platform name. See [Account columns](#account-columns).
- **account_creator**: the creators each account posts and how each is sourced. PK: `account_id` (references `account`), `creator_id`. See [Creator columns](#creator-columns).
- **app_settings**: host-wide settings in a single row. See [App settings](#app-settings).
- **credential_state**: platform tokens. PK: `account_id`; `instagram_access_token?`, `instagram_token_type?`, `instagram_page_id?`, `instagram_token_expires_at timestamptz?`, `instagram_token_source?`, `instagram_updated_at?`, `youtube_refresh_token?`, `youtube_updated_at?`.

API secrets are not in the database; they are in [SSM](aws-ssm.md). Never put values from `credential_state` in logs or documentation.

## Account columns

| Column | Type | Meaning |
|---|---|---|
| `instagram_account_name` | `text?` | Instagram name, unique. Null: never publish to Instagram. |
| `youtube_account_name` | `text?` | YouTube name, unique. Null: never publish to YouTube. |
| `status` | `text` | `pending`, `deploying`, `active`, `paused` (stopped by account control), `disabled` or `failed` |
| `source_youtube_from_instagram_ranked` | `boolean` | True: YouTube reposts the most viewed Instagram clips. False, or no Instagram account: YouTube sources new clips the same way Instagram does. |
| `instagram_user_id` | `text?` | Required with `instagram_account_name` |
| `instagram_caption_file`, `instagram_cover_image` | `text?` | Repository-relative files |
| `caption_prefix` | `text?` | Text placed before captions |
| `youtube_privacy_status`, `youtube_category_id` | `text` | Default `public` and `24` |
| `timezone` | `text` | IANA timezone |
| `instagram_start_hour`, `instagram_end_hour`, `youtube_start_hour`, `youtube_end_hour` | `smallint` | Posting windows |
| `min_gap_minutes` | `integer` | Minimum spacing between posts |
| `queue_dir` | `text?` | Media queue; null means `data/queue/<account_id>` |
| `s3_key_prefix` | `text?` | S3 folder for this account's media; null uses `app_settings.s3_key_prefix` |
| `platform_start_date` | `date?` | First day of platform scheduling; null until activated |
| `create_datetime_utc` | `timestamp` | When the account was registered, in UTC |

## Creator columns

| Column | Type | Meaning |
|---|---|---|
| `streamer_name`, `streamer_hashtag` | `text` | Name and hashtag used in captions and titles |
| `instagram_posts_per_day` | `smallint` | Daily Instagram posts |
| `youtube_posts_per_day` | `double precision` | Daily YouTube posts. Fractions such as `0.5` need ranked sourcing and round up without an Instagram account. |
| `source_hashtags` | `text[]` | TikTok hashtags searched |
| `keyword_filter` | `text?` | Keyword the caption or hashtags must contain |
| `lookback_hours` | `integer` | Only clips posted within this many hours |
| `minimum_view_count` | `integer` | Only clips with at least this many views |
| `download_video_files` | `boolean` | Whether source videos may be downloaded |
| `authorized_download_profiles` | `text[]` | TikTok authors whose videos may be downloaded |
| `require_source_kick_branding` | `boolean` | Reject clips without Kick branding |
| `kick_branding_path` | `text?` | Overlay under `clipper-editor/overlays/kick`; null adds no overlay |
| `create_datetime_utc` | `timestamp` | When the row was added, in UTC |

## App settings

Change a setting with `UPDATE clipper.app_settings SET ...`. It applies to the next task. Column defaults are in [002_app_settings.sql](../airflow/sql/002_app_settings.sql).

| Area | Columns |
|---|---|
| General | `environment` (`PROD` or `LOCAL`, shown in alert subjects) |
| Sourcing | `source_attempts_per_slot`, `allow_download_bypass` |
| AI | `gemini_model`, `watermark_model`, `kick_placement_model`, `context_model`, `gemini_timeout_seconds` |
| Editing | `title_prefix`, `source_contrast`, `source_sharpness`, `watermark_top_y`, `watermark_bottom_y`, `watermark_opacity`, `watermark_size`, `watermark_font_file`, `watermark_font_name`, `kick_overlay_top_y`, `kick_overlay_bottom_y`, `trim_start_seconds`, `trim_end_seconds`, `audio_pitch_scale` |
| Scheduling | `daily_report_time` |
| Publishing | `ready_stability_seconds`, `facebook_app_id`, `youtube_client_id`, `instagram_insights_api_version`, `media_base_url`, `r2_*`, `s3_*` |
| Email alerts | `alert_email_enabled`, `alert_email_smtp_host`, `alert_email_smtp_port`, `alert_email_use_tls`, `alert_email_from`, `alert_email_to`, `alert_email_timeout_seconds` |

## Scheduling and reports

- **platform_daily_plans**: one plan per account, platform, and local day. PK: `account_id`, `platform`, `local_date`; `timezone_name`, `plan jsonb`, `created_at`.
- **platform_notifications**: sent schedule and daily-report notifications. PK: `account_id`, `platform`, `local_date`, `event`; `sent_at`.
- **clip_runs**: scheduled and ad-hoc execution and publish state. PK: `run_id`; `account_id`, `local_date`, `slot_key`, `slot_at`, `kind`, `status`, `stage`, `platforms jsonb`, `creator_id`, `creator_name`, `queue_run_dir?`, `error?`, `created_at`, `updated_at`, `execution_owner?`. `(account_id, local_date, slot_key)` is unique. An uncertain publish requires reconciliation before sourcing another clip for that account.
- **eod_reports**: end-of-day report delivery state. PK: `report_date`; `state`, `updated_at`.
- **eod_top_posts**: posts qualified for the monthly ranking and their latest view counts. PK: `report_month`, `account_id`, `platform`, `media_id`; `clip_id`, `creator_name`, `published_at`, `views bigint`, `checked_at`. Rankings query only the current report month; old rows are retained.
- **retention_policies**: retention periods read by the `clipper_cleanup` DAG. PK: `item`; `keep_days` (at least 1), `description`, `updated_at`.
- **fixed_costs**: daily costs that are not metered per call, shown on the [dashboard](dashboard.md). PK: `item`; `usd_per_day numeric`, `start_date date`.

One view serves the dashboard: `ai_costs` (cost in CAD per AI call).

## Queue and publishing

- **run_queue_state**: queue phase and creator/run metadata. PK: `account_id`, `run_dir`; `phase`, `payload jsonb`, `updated_at`.
- **run_stage_state**: stage outcome and associated metadata. PK: `account_id`, `run_id`, `stage`; `status`, `payload jsonb`, `updated_at`.
- **seen_history**: published clip IDs used for duplicate prevention. PK: `account_id`, `clip_id`; `first_seen_at`.
- **publish_intents**: a clip recorded before an external publish, and its confirmation. PK: `run_id` (references `clip_runs`); `account_id`, `clip_id`, `created_at`, `confirmed_at?`.
- **publish_reconciliations**: operator evidence for resolved uncertain publishes. PK: `run_id`; `account_id`, `clip_id`, `outcome`, `evidence`, `operator_name`, `reconciled_at`.
- **youtube_replay_state**: YouTube replay plan and history. PK: `account_id`; `plan_payload jsonb?`, `history_payload jsonb`, `updated_at`.

## Candidate selection

- **attempted_candidates**: previously attempted clip IDs. PK: `account_id`, `creator_id`, `clip_id`; `attempted_at`.
- **candidate_caches**: cached sourcing candidates. PK: `account_id`, `creator_id`; `payload jsonb`, `updated_at`.

Both reference `account_creator`, so removing a creator removes its candidate history.

## Reporting

- **reporting_apify**: search usage entries (the name predates litescrape). PK: `account_id`, `source_id`; `run_id`, `occurred_at text`, `results integer?` (successful search requests), `cad_per_1000 text`, `creator`.
- **reporting_gemini**: Gemini usage and cost entries. PK: `account_id`, `id`; `run_id`, `occurred_at text`, `stage`, `requested_model`, `actual_model`, `usage_json text?`, `cost_usd text?`, `unknown_reason`, `pricing_date`, `finish_reason`, `fx_rate text`, `fx_date`, `creator`.
- **reporting_posts**: post outcome records. PK: `account_id`, `scheduled_for`, `platform`; `status`, `detail`, `creator`.
- **reporting_tracking**: reporting start boundary. PK: `id` (always `1`); `started_at text`.

Reporting dates and monetary amounts declared as `text` above are stored as text, not PostgreSQL date or numeric types.
