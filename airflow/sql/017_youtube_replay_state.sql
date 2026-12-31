CREATE TABLE IF NOT EXISTS clipper.youtube_replay_state (
    account_id text PRIMARY KEY,
    plan_payload jsonb,
    history_payload jsonb NOT NULL DEFAULT '{"version":1,"entries":[]}'::jsonb,
    updated_at timestamptz NOT NULL DEFAULT now()
);

GRANT SELECT, INSERT, UPDATE ON clipper.youtube_replay_state TO airflow, ubuntu;
