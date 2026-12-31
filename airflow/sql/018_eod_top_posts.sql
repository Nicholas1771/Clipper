CREATE TABLE IF NOT EXISTS clipper.eod_top_posts (
    report_month date NOT NULL,
    account_id text NOT NULL,
    platform text NOT NULL CHECK (platform IN ('instagram', 'youtube')),
    media_id text NOT NULL,
    clip_id text NOT NULL,
    creator_name text NOT NULL DEFAULT '',
    published_at timestamptz NOT NULL,
    views bigint NOT NULL CHECK (views >= 0),
    checked_at timestamptz NOT NULL,
    PRIMARY KEY (report_month, account_id, platform, media_id)
);

GRANT SELECT, INSERT, UPDATE ON clipper.eod_top_posts TO ubuntu;
