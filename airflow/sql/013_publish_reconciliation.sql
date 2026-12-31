CREATE TABLE IF NOT EXISTS clipper.publish_reconciliations (
    run_id text PRIMARY KEY,
    account_id text NOT NULL,
    clip_id text NOT NULL CHECK (clip_id <> ''),
    outcome text NOT NULL CHECK (outcome IN ('published', 'not_published')),
    evidence text NOT NULL CHECK (evidence <> ''),
    operator_name text NOT NULL CHECK (operator_name <> ''),
    reconciled_at timestamptz NOT NULL DEFAULT now()
);

GRANT SELECT, INSERT ON clipper.publish_reconciliations TO airflow, ubuntu;
