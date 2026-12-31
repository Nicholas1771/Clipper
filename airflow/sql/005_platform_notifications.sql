CREATE TABLE IF NOT EXISTS clipper.platform_notifications (
    account_id text NOT NULL,
    platform text NOT NULL CHECK (platform IN ('instagram', 'youtube')),
    local_date date NOT NULL,
    event text NOT NULL CHECK (event IN ('schedule', 'daily_report')),
    sent_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (account_id, platform, local_date, event)
);

GRANT SELECT, INSERT ON clipper.platform_notifications TO ubuntu, airflow;
