-- Move scheduling, sourcing, and publishing choices from account/creator records
-- onto the account+creator flow. Keep this migration idempotent because every
-- deploy executes all SQL files again.
DO $$
BEGIN
    IF EXISTS (
        SELECT 1 FROM information_schema.columns
        WHERE table_schema = 'clipper' AND table_name = 'account'
          AND column_name = 'instagram_start_hour'
    ) THEN
        EXECUTE $migration$
            UPDATE clipper.account_creator_flow AS f
            SET instagram_start_hour = COALESCE(f.instagram_start_hour, a.instagram_start_hour),
                instagram_end_hour = COALESCE(f.instagram_end_hour, a.instagram_end_hour),
                youtube_start_hour = COALESCE(f.youtube_start_hour, a.youtube_start_hour),
                youtube_end_hour = COALESCE(f.youtube_end_hour, a.youtube_end_hour),
                min_gap_minutes = COALESCE(f.min_gap_minutes, a.min_gap_minutes),
                youtube_source_mode = COALESCE(
                    f.youtube_source_mode,
                    CASE WHEN a.source_youtube_from_instagram_ranked
                        THEN 'instagram_top' ELSE 'shared' END
                ),
                youtube_category_id = COALESCE(f.youtube_category_id, a.youtube_category_id),
                instagram_caption_file = COALESCE(f.instagram_caption_file, a.instagram_caption_file),
                instagram_cover_image = COALESCE(f.instagram_cover_image, a.instagram_cover_image)
            FROM clipper.account AS a
            WHERE a.account_id = f.account_id
        $migration$;
    END IF;

    IF EXISTS (
        SELECT 1 FROM information_schema.columns
        WHERE table_schema = 'clipper' AND table_name = 'creator'
          AND column_name = 'lookback_hours'
    ) THEN
        EXECUTE $migration$
            UPDATE clipper.account_creator_flow AS f
            SET lookback_hours = COALESCE(f.lookback_hours, c.lookback_hours),
                minimum_view_count = COALESCE(f.minimum_view_count, c.minimum_view_count)
            FROM clipper.creator AS c
            WHERE c.creator_id = f.creator_id
        $migration$;
    END IF;
END
$$;

UPDATE clipper.account_creator_flow
SET instagram_min_posts_per_day = COALESCE(instagram_min_posts_per_day, 0),
    youtube_min_posts_per_day = COALESCE(youtube_min_posts_per_day, 0),
    instagram_start_hour = COALESCE(instagram_start_hour, 10),
    instagram_end_hour = COALESCE(instagram_end_hour, 22),
    youtube_start_hour = COALESCE(youtube_start_hour, 8),
    youtube_end_hour = COALESCE(youtube_end_hour, 20),
    min_gap_minutes = COALESCE(min_gap_minutes, 60),
    lookback_hours = COALESCE(lookback_hours, 48),
    minimum_view_count = COALESCE(minimum_view_count, 1000),
    youtube_source_mode = COALESCE(youtube_source_mode, 'shared'),
    youtube_source_days = COALESCE(youtube_source_days, 7),
    youtube_category_id = COALESCE(youtube_category_id, '24'),
    alert_cc_emails = COALESCE(alert_cc_emails, '{}');

ALTER TABLE clipper.account_creator_flow
    ALTER COLUMN instagram_min_posts_per_day SET DEFAULT 0,
    ALTER COLUMN instagram_min_posts_per_day SET NOT NULL,
    ALTER COLUMN youtube_min_posts_per_day SET DEFAULT 0,
    ALTER COLUMN youtube_min_posts_per_day SET NOT NULL,
    ALTER COLUMN instagram_start_hour SET DEFAULT 10,
    ALTER COLUMN instagram_start_hour SET NOT NULL,
    ALTER COLUMN instagram_end_hour SET DEFAULT 22,
    ALTER COLUMN instagram_end_hour SET NOT NULL,
    ALTER COLUMN youtube_start_hour SET DEFAULT 8,
    ALTER COLUMN youtube_start_hour SET NOT NULL,
    ALTER COLUMN youtube_end_hour SET DEFAULT 20,
    ALTER COLUMN youtube_end_hour SET NOT NULL,
    ALTER COLUMN min_gap_minutes SET DEFAULT 60,
    ALTER COLUMN min_gap_minutes SET NOT NULL,
    ALTER COLUMN lookback_hours SET DEFAULT 48,
    ALTER COLUMN lookback_hours SET NOT NULL,
    ALTER COLUMN minimum_view_count SET DEFAULT 1000,
    ALTER COLUMN minimum_view_count SET NOT NULL,
    ALTER COLUMN youtube_source_mode SET DEFAULT 'shared',
    ALTER COLUMN youtube_source_mode SET NOT NULL,
    ALTER COLUMN youtube_source_days SET DEFAULT 7,
    ALTER COLUMN youtube_source_days SET NOT NULL,
    ALTER COLUMN youtube_category_id SET DEFAULT '24',
    ALTER COLUMN youtube_category_id SET NOT NULL,
    ALTER COLUMN alert_cc_emails SET DEFAULT '{}',
    ALTER COLUMN alert_cc_emails SET NOT NULL;

ALTER TABLE clipper.account
    DROP COLUMN IF EXISTS source_youtube_from_instagram_ranked,
    DROP COLUMN IF EXISTS instagram_caption_file,
    DROP COLUMN IF EXISTS instagram_cover_image,
    DROP COLUMN IF EXISTS youtube_privacy_status,
    DROP COLUMN IF EXISTS youtube_category_id,
    DROP COLUMN IF EXISTS timezone,
    DROP COLUMN IF EXISTS instagram_start_hour,
    DROP COLUMN IF EXISTS instagram_end_hour,
    DROP COLUMN IF EXISTS youtube_start_hour,
    DROP COLUMN IF EXISTS youtube_end_hour,
    DROP COLUMN IF EXISTS min_gap_minutes,
    DROP COLUMN IF EXISTS queue_dir,
    DROP COLUMN IF EXISTS s3_key_prefix,
    DROP COLUMN IF EXISTS platform_start_date;

ALTER TABLE clipper.creator
    DROP COLUMN IF EXISTS lookback_hours,
    DROP COLUMN IF EXISTS minimum_view_count,
    DROP COLUMN IF EXISTS download_video_files,
    DROP COLUMN IF EXISTS authorized_download_profiles;

ALTER TABLE clipper.account_creator_flow
    DROP COLUMN IF EXISTS instagram_start_date,
    DROP COLUMN IF EXISTS youtube_start_date;

ALTER TABLE clipper.app_settings DROP COLUMN IF EXISTS environment;

CREATE TABLE IF NOT EXISTS clipper.error_event (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    category text NOT NULL CHECK (category IN ('runs', 'airflow', 'schedule', 'ai', 'search', 'config')),
    dag_id text,
    task_id text,
    dag_run_id text,
    run_id text,
    account_id text,
    creator_id text,
    platform text,
    stage text,
    error text NOT NULL,
    log_url text,
    error_date date NOT NULL DEFAULT ((now() AT TIME ZONE 'UTC')::date),
    occurred_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (dag_id, task_id, error_date)
);
CREATE INDEX IF NOT EXISTS error_event_time_idx ON clipper.error_event (occurred_at DESC);
CREATE INDEX IF NOT EXISTS error_event_filter_idx
    ON clipper.error_event (category, account_id, creator_id, occurred_at DESC);

GRANT SELECT, INSERT, UPDATE ON clipper.error_event TO airflow;
GRANT USAGE ON SEQUENCE clipper.error_event_id_seq TO airflow;
