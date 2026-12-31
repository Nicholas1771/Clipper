CREATE TABLE IF NOT EXISTS clipper.reporting_apify (
    account_id text NOT NULL,
    source_id text NOT NULL,
    run_id text NOT NULL,
    occurred_at text NOT NULL,
    results integer,
    cad_per_1000 text NOT NULL,
    creator text NOT NULL,
    PRIMARY KEY (account_id, source_id)
);

CREATE TABLE IF NOT EXISTS clipper.reporting_gemini (
    account_id text NOT NULL,
    id text NOT NULL,
    run_id text NOT NULL,
    occurred_at text NOT NULL,
    stage text NOT NULL,
    requested_model text NOT NULL,
    actual_model text NOT NULL,
    usage_json text,
    cost_usd text,
    unknown_reason text NOT NULL,
    pricing_date text NOT NULL,
    finish_reason text NOT NULL,
    fx_rate text NOT NULL,
    fx_date text NOT NULL,
    creator text NOT NULL,
    PRIMARY KEY (account_id, id)
);

CREATE TABLE IF NOT EXISTS clipper.reporting_posts (
    account_id text NOT NULL,
    scheduled_for text NOT NULL,
    platform text NOT NULL,
    status text NOT NULL,
    detail text NOT NULL,
    creator text NOT NULL,
    PRIMARY KEY (account_id, scheduled_for, platform)
);

CREATE TABLE IF NOT EXISTS clipper.reporting_tracking (
    id integer PRIMARY KEY CHECK (id = 1),
    started_at text NOT NULL
);
INSERT INTO clipper.reporting_tracking (id, started_at)
VALUES (1, to_char(now() AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS+00:00'))
ON CONFLICT DO NOTHING;

CREATE INDEX IF NOT EXISTS reporting_apify_time_idx
    ON clipper.reporting_apify (account_id, occurred_at);
CREATE INDEX IF NOT EXISTS reporting_gemini_time_idx
    ON clipper.reporting_gemini (account_id, occurred_at);
CREATE INDEX IF NOT EXISTS reporting_apify_run_idx
    ON clipper.reporting_apify (account_id, run_id);
CREATE INDEX IF NOT EXISTS reporting_gemini_run_idx
    ON clipper.reporting_gemini (account_id, run_id);

GRANT SELECT, INSERT, UPDATE ON clipper.reporting_apify, clipper.reporting_gemini,
    clipper.reporting_posts, clipper.reporting_tracking TO airflow, ubuntu;
