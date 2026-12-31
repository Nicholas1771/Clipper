CREATE TABLE IF NOT EXISTS clipper.platform_daily_plans (
    account_id text NOT NULL CHECK (account_id ~ '^[a-z0-9][a-z0-9_-]{0,47}$'),
    platform text NOT NULL CHECK (platform IN ('instagram', 'youtube')),
    local_date date NOT NULL,
    timezone_name text NOT NULL,
    plan jsonb NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (account_id, platform, local_date)
);

GRANT SELECT, INSERT, UPDATE ON clipper.platform_daily_plans TO ubuntu, airflow;
