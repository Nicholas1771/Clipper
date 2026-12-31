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

CREATE INDEX IF NOT EXISTS reporting_apify_time_idx
    ON clipper.reporting_apify (account_id, occurred_at);
CREATE INDEX IF NOT EXISTS reporting_gemini_time_idx
    ON clipper.reporting_gemini (account_id, occurred_at);
CREATE INDEX IF NOT EXISTS reporting_apify_run_idx
    ON clipper.reporting_apify (account_id, run_id);
CREATE INDEX IF NOT EXISTS reporting_gemini_run_idx
    ON clipper.reporting_gemini (account_id, run_id);

GRANT SELECT, INSERT, UPDATE ON clipper.reporting_apify, clipper.reporting_gemini TO airflow, ubuntu;
