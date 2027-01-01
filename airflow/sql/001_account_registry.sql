CREATE SCHEMA IF NOT EXISTS clipper AUTHORIZATION airflow;

-- account_id is an internal ID grouping an Instagram and a YouTube account;
-- a platform with a null account name is never published to.
CREATE TABLE IF NOT EXISTS clipper.account (
    account_id text PRIMARY KEY
        CHECK (account_id ~ '^[a-z0-9][a-z0-9_-]{0,47}$'),
    instagram_account_name text CHECK (btrim(instagram_account_name) <> ''),
    youtube_account_name text CHECK (btrim(youtube_account_name) <> ''),
    status text NOT NULL
        CHECK (status IN ('pending', 'deploying', 'active', 'paused', 'disabled', 'failed')),
    instagram_user_id text,
    caption_prefix text,
    owner_name text NOT NULL DEFAULT '',
    alert_email_to text NOT NULL DEFAULT '',
    instagram_access_token text,
    instagram_token_type text,
    instagram_page_id text,
    instagram_token_expires_at timestamptz,
    instagram_token_source text,
    instagram_updated_at timestamptz,
    youtube_refresh_token text,
    youtube_updated_at timestamptz,
    create_datetime_utc timestamp NOT NULL DEFAULT (now() AT TIME ZONE 'utc')
);
CREATE UNIQUE INDEX IF NOT EXISTS account_instagram_name_idx ON clipper.account (lower(instagram_account_name));
CREATE UNIQUE INDEX IF NOT EXISTS account_youtube_name_idx ON clipper.account (lower(youtube_account_name));

-- One globally identified creator. Account quotas and run state live in
-- account_creator_flow so the same creator can be attached to multiple accounts.
CREATE TABLE IF NOT EXISTS clipper.creator (
    creator_id text PRIMARY KEY CHECK (creator_id ~ '^[a-z0-9][a-z0-9_-]{0,47}$'),
    streamer_name text NOT NULL,
    streamer_hashtag text NOT NULL,
    source_hashtags text[] NOT NULL CHECK (cardinality(source_hashtags) > 0),
    keyword_filter text,
    require_source_kick_branding boolean NOT NULL,
    kick_branding_path text,
    create_datetime_utc timestamp NOT NULL DEFAULT (now() AT TIME ZONE 'utc')
);

-- One pipeline per account and creator. Platform quotas are separate typed
-- settings, while the candidate cache belongs to this pipeline.
CREATE TABLE IF NOT EXISTS clipper.account_creator_flow (
    account_id text NOT NULL REFERENCES clipper.account (account_id) ON DELETE CASCADE,
    creator_id text NOT NULL REFERENCES clipper.creator (creator_id) ON DELETE CASCADE,
    instagram_posts_per_day smallint NOT NULL DEFAULT 0 CHECK (instagram_posts_per_day BETWEEN 0 AND 100),
    instagram_min_posts_per_day smallint NOT NULL DEFAULT 0 CHECK (instagram_min_posts_per_day BETWEEN 0 AND 100),
    youtube_posts_per_day double precision NOT NULL DEFAULT 0 CHECK (youtube_posts_per_day BETWEEN 0 AND 100),
    youtube_min_posts_per_day double precision NOT NULL DEFAULT 0 CHECK (youtube_min_posts_per_day BETWEEN 0 AND 100),
    instagram_enabled boolean NOT NULL DEFAULT true,
    youtube_enabled boolean NOT NULL DEFAULT true,
    instagram_start_hour smallint NOT NULL DEFAULT 10 CHECK (instagram_start_hour BETWEEN 0 AND 23),
    instagram_end_hour smallint NOT NULL DEFAULT 22 CHECK (instagram_end_hour BETWEEN 1 AND 24),
    youtube_start_hour smallint NOT NULL DEFAULT 8 CHECK (youtube_start_hour BETWEEN 0 AND 23),
    youtube_end_hour smallint NOT NULL DEFAULT 20 CHECK (youtube_end_hour BETWEEN 1 AND 24),
    min_gap_minutes integer NOT NULL DEFAULT 60 CHECK (min_gap_minutes > 0),
    lookback_hours integer NOT NULL DEFAULT 48 CHECK (lookback_hours > 0),
    minimum_view_count integer NOT NULL DEFAULT 1000 CHECK (minimum_view_count >= 0),
    youtube_source_mode text NOT NULL DEFAULT 'shared'
        CHECK (youtube_source_mode IN ('shared', 'instagram_top')),
    youtube_source_days integer NOT NULL DEFAULT 1 CHECK (youtube_source_days BETWEEN 1 AND 3650),
    youtube_category_id text NOT NULL DEFAULT '24',
    instagram_caption_file text,
    instagram_cover_image text,
    alert_cc_emails text[] NOT NULL DEFAULT '{}',
    candidate_cache jsonb,
    candidate_cache_updated_at timestamptz,
    instagram_plan jsonb,
    youtube_plan jsonb,
    create_datetime_utc timestamp NOT NULL DEFAULT (now() AT TIME ZONE 'utc'),
    updated_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (account_id, creator_id)
);

ALTER TABLE clipper.account
    ADD COLUMN IF NOT EXISTS owner_name text NOT NULL DEFAULT '',
    ADD COLUMN IF NOT EXISTS alert_email_to text NOT NULL DEFAULT '',
    ADD COLUMN IF NOT EXISTS instagram_access_token text,
    ADD COLUMN IF NOT EXISTS instagram_token_type text,
    ADD COLUMN IF NOT EXISTS instagram_page_id text,
    ADD COLUMN IF NOT EXISTS instagram_token_expires_at timestamptz,
    ADD COLUMN IF NOT EXISTS instagram_token_source text,
    ADD COLUMN IF NOT EXISTS instagram_updated_at timestamptz,
    ADD COLUMN IF NOT EXISTS youtube_refresh_token text,
    ADD COLUMN IF NOT EXISTS youtube_updated_at timestamptz;
ALTER TABLE clipper.account_creator_flow
    ADD COLUMN IF NOT EXISTS instagram_min_posts_per_day smallint,
    ADD COLUMN IF NOT EXISTS youtube_min_posts_per_day double precision,
    ADD COLUMN IF NOT EXISTS instagram_start_hour smallint,
    ADD COLUMN IF NOT EXISTS instagram_end_hour smallint,
    ADD COLUMN IF NOT EXISTS youtube_start_hour smallint,
    ADD COLUMN IF NOT EXISTS youtube_end_hour smallint,
    ADD COLUMN IF NOT EXISTS min_gap_minutes integer,
    ADD COLUMN IF NOT EXISTS lookback_hours integer,
    ADD COLUMN IF NOT EXISTS minimum_view_count integer,
    ADD COLUMN IF NOT EXISTS youtube_source_mode text,
    ADD COLUMN IF NOT EXISTS youtube_source_days integer,
    ADD COLUMN IF NOT EXISTS youtube_category_id text,
    ADD COLUMN IF NOT EXISTS instagram_caption_file text,
    ADD COLUMN IF NOT EXISTS instagram_cover_image text,
    ADD COLUMN IF NOT EXISTS alert_cc_emails text[],
    ADD COLUMN IF NOT EXISTS instagram_plan jsonb,
    ADD COLUMN IF NOT EXISTS youtube_plan jsonb;

DO $$
DECLARE
    platform_name text;
    plan_column text;
BEGIN
    IF to_regclass('clipper.platform_daily_plans') IS NOT NULL THEN
        FOREACH platform_name IN ARRAY ARRAY['instagram', 'youtube'] LOOP
            plan_column := platform_name || '_plan';
            EXECUTE format($migration$
                WITH legacy AS (
                    SELECT DISTINCT ON (account_id, platform)
                        account_id, platform, local_date, timezone_name, plan
                    FROM clipper.platform_daily_plans
                    WHERE platform = %L
                    ORDER BY account_id, platform, local_date DESC
                )
                UPDATE clipper.account_creator_flow AS flow
                SET %I = jsonb_build_object(
                        'account_id', legacy.account_id,
                        'platform', legacy.platform,
                        'day', legacy.local_date::text,
                        'timezone', COALESCE(legacy.plan ->> 'timezone', legacy.timezone_name),
                        'slots', COALESCE(
                            (
                                SELECT jsonb_agg(slot)
                                FROM jsonb_array_elements(legacy.plan -> 'slots') AS slot
                                WHERE slot ->> 'creator_id' = flow.creator_id
                            ),
                            '[]'::jsonb
                        )
                    ),
                    updated_at = now()
                FROM legacy
                WHERE flow.account_id = legacy.account_id
                    AND flow.%I IS NULL
            $migration$, platform_name, plan_column, plan_column);
        END LOOP;
    END IF;
END
$$;

GRANT USAGE ON SCHEMA clipper TO airflow, ubuntu;
GRANT SELECT, INSERT, UPDATE ON
    clipper.account, clipper.creator, clipper.account_creator_flow TO airflow;
GRANT SELECT, UPDATE (status) ON clipper.account TO ubuntu;
GRANT SELECT, UPDATE (
    instagram_access_token, instagram_token_type, instagram_page_id,
    instagram_token_expires_at, instagram_token_source, instagram_updated_at,
    youtube_refresh_token, youtube_updated_at
) ON clipper.account TO ubuntu;
GRANT SELECT ON clipper.creator TO ubuntu;
GRANT SELECT, UPDATE (
    candidate_cache, candidate_cache_updated_at,
    instagram_plan, youtube_plan, updated_at
)
    ON clipper.account_creator_flow TO ubuntu;

-- One row per run (a planned or manual post), plus one 'rejected' row for every
-- source clip that a run turned down. A clip is never picked twice.
CREATE TABLE IF NOT EXISTS clipper.clip (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    run_id text NOT NULL,
    account_id text NOT NULL,
    local_date date NOT NULL,
    slot_key text NOT NULL,
    slot_at timestamptz NOT NULL,
    kind text NOT NULL CHECK (kind IN ('clip', 'youtube_replay')),
    platform text NOT NULL CHECK (platform IN ('instagram', 'youtube')),
    -- Where the run is; see common/run_store.py.
    stage text NOT NULL CONSTRAINT clip_stage_check CHECK (stage IN (
        'pending', 'queued', 'source', 'ai', 'editor', 'publisher', 'publishing',
        'published', 'skipped', 'failed', 'publish_uncertain', 'rejected'
    )),
    rejection_reason text,
    creator_id text NOT NULL DEFAULT '',
    creator_name text NOT NULL DEFAULT '',
    queue_run_dir text,
    -- The source (TikTok) clip, as it was when it was picked.
    source_clip_id text,
    source_url text,
    source_account_name text,
    source_clip_view_count bigint,
    source_likes bigint,
    source_shares bigint,
    source_comments bigint,
    source_saves bigint,
    source_clip_age_hours double precision,
    viral_score double precision,
    -- The post: Instagram media ID or YouTube video ID.
    post_id text,
    post_url text,
    published_at timestamptz,
    post_view_count bigint,
    post_views_checked_at timestamptz,
    error text,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    execution_owner text,
    CONSTRAINT clip_rejection_check CHECK ((stage = 'rejected') = (rejection_reason IS NOT NULL)),
    CONSTRAINT clip_rejected_source_check CHECK (stage <> 'rejected' OR source_clip_id IS NOT NULL)
);

CREATE UNIQUE INDEX IF NOT EXISTS clip_run_idx ON clipper.clip (run_id) WHERE stage <> 'rejected';
CREATE UNIQUE INDEX IF NOT EXISTS clip_slot_idx
    ON clipper.clip (account_id, local_date, slot_key) WHERE stage <> 'rejected';
CREATE UNIQUE INDEX IF NOT EXISTS clip_source_idx
    ON clipper.clip (account_id, source_clip_id) WHERE kind = 'clip' AND stage <> 'rejected';
CREATE INDEX IF NOT EXISTS clip_source_lookup_idx ON clipper.clip (account_id, source_clip_id);
CREATE INDEX IF NOT EXISTS clip_stage_idx ON clipper.clip (stage, slot_at);

GRANT SELECT, INSERT, UPDATE ON clipper.clip TO airflow, ubuntu;
