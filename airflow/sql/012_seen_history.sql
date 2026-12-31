CREATE TABLE IF NOT EXISTS clipper.seen_history (
    account_id text NOT NULL,
    clip_id text NOT NULL CHECK (clip_id <> ''),
    first_seen_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (account_id, clip_id)
);

GRANT SELECT, INSERT ON clipper.seen_history TO airflow, ubuntu;
