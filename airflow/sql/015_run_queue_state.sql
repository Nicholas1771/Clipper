CREATE TABLE IF NOT EXISTS clipper.run_queue_state (
    account_id text NOT NULL,
    run_dir text NOT NULL,
    phase text NOT NULL,
    payload jsonb NOT NULL DEFAULT '{}'::jsonb,
    updated_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (account_id, run_dir)
);

CREATE TABLE IF NOT EXISTS clipper.run_stage_state (
    account_id text NOT NULL,
    run_id text NOT NULL,
    stage text NOT NULL,
    status text NOT NULL,
    payload jsonb NOT NULL DEFAULT '{}'::jsonb,
    updated_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (account_id, run_id, stage)
);

GRANT SELECT, INSERT, UPDATE ON clipper.run_queue_state, clipper.run_stage_state TO airflow, ubuntu;
