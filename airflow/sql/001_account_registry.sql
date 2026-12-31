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
    source_youtube_from_instagram_ranked boolean NOT NULL DEFAULT false,
    instagram_user_id text,
    instagram_caption_file text,
    instagram_cover_image text,
    caption_prefix text,
    youtube_privacy_status text NOT NULL DEFAULT 'public'
        CHECK (youtube_privacy_status IN ('public', 'private', 'unlisted')),
    youtube_category_id text NOT NULL DEFAULT '24',
    timezone text NOT NULL,
    instagram_start_hour smallint NOT NULL,
    instagram_end_hour smallint NOT NULL,
    youtube_start_hour smallint NOT NULL,
    youtube_end_hour smallint NOT NULL,
    min_gap_minutes integer NOT NULL,
    queue_dir text,
    s3_key_prefix text,
    platform_start_date date,
    create_datetime_utc timestamp NOT NULL DEFAULT (now() AT TIME ZONE 'utc')
);
CREATE UNIQUE INDEX IF NOT EXISTS account_instagram_name_idx ON clipper.account (lower(instagram_account_name));
CREATE UNIQUE INDEX IF NOT EXISTS account_youtube_name_idx ON clipper.account (lower(youtube_account_name));

-- One row per creator an account posts, with everything that run needs.
CREATE TABLE IF NOT EXISTS clipper.account_creator (
    account_id text NOT NULL REFERENCES clipper.account (account_id) ON DELETE CASCADE,
    creator_id text NOT NULL CHECK (creator_id ~ '^[a-z0-9][a-z0-9_-]{0,47}$'),
    streamer_name text NOT NULL,
    streamer_hashtag text NOT NULL,
    instagram_posts_per_day smallint NOT NULL CHECK (instagram_posts_per_day BETWEEN 0 AND 100),
    youtube_posts_per_day double precision NOT NULL CHECK (youtube_posts_per_day BETWEEN 0 AND 100),
    source_hashtags text[] NOT NULL CHECK (cardinality(source_hashtags) > 0),
    keyword_filter text,
    lookback_hours integer NOT NULL CHECK (lookback_hours > 0),
    minimum_view_count integer NOT NULL CHECK (minimum_view_count >= 0),
    download_video_files boolean NOT NULL DEFAULT false,
    authorized_download_profiles text[] NOT NULL DEFAULT '{}',
    require_source_kick_branding boolean NOT NULL,
    kick_branding_path text,
    create_datetime_utc timestamp NOT NULL DEFAULT (now() AT TIME ZONE 'utc'),
    PRIMARY KEY (account_id, creator_id)
);

GRANT USAGE ON SCHEMA clipper TO airflow, ubuntu;
GRANT SELECT, INSERT, UPDATE ON clipper.account, clipper.account_creator TO airflow;
GRANT SELECT, UPDATE (status, platform_start_date) ON clipper.account TO ubuntu;
GRANT SELECT ON clipper.account_creator TO ubuntu;

CREATE TABLE IF NOT EXISTS clipper.clip_runs (
    run_id text PRIMARY KEY,
    account_id text NOT NULL,
    local_date date NOT NULL,
    slot_key text NOT NULL,
    slot_at timestamptz NOT NULL,
    kind text NOT NULL CHECK (kind IN ('clip', 'youtube_replay')),
    -- Where the run is; see common/run_store.py.
    stage text NOT NULL CONSTRAINT clip_runs_stage_check CHECK (stage IN (
        'pending', 'queued', 'source', 'ai', 'editor', 'publisher', 'publishing',
        'published', 'skipped', 'failed', 'publish_uncertain'
    )),
    platforms jsonb NOT NULL DEFAULT '[]'::jsonb,
    creator_id text NOT NULL DEFAULT '',
    creator_name text NOT NULL DEFAULT '',
    queue_run_dir text,
    clip_id text,
    media_id text,
    post_url text,
    published_at timestamptz,
    error text,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    execution_owner text,
    UNIQUE (account_id, local_date, slot_key)
);

CREATE INDEX IF NOT EXISTS clip_runs_stage_idx
    ON clipper.clip_runs (stage, slot_at);

GRANT SELECT, INSERT, UPDATE ON clipper.clip_runs TO airflow, ubuntu;
