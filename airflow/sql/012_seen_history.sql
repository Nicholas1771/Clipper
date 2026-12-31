CREATE TABLE IF NOT EXISTS clipper.seen_history (
    account_id text NOT NULL,
    clip_id text NOT NULL CHECK (clip_id <> ''),
    first_seen_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (account_id, clip_id)
);

CREATE TABLE IF NOT EXISTS clipper.publish_intents (
    run_id text PRIMARY KEY REFERENCES clipper.clip_runs(run_id) ON DELETE CASCADE,
    account_id text NOT NULL,
    clip_id text NOT NULL CHECK (clip_id <> ''),
    created_at timestamptz NOT NULL DEFAULT now(),
    confirmed_at timestamptz
);

CREATE INDEX IF NOT EXISTS publish_intents_account_idx
    ON clipper.publish_intents (account_id);

GRANT SELECT, INSERT ON clipper.seen_history TO airflow, ubuntu;
GRANT SELECT, INSERT, UPDATE ON clipper.publish_intents TO airflow, ubuntu;
