-- Retention periods read by the clipper_cleanup DAG. Existing values are never overwritten.
CREATE TABLE IF NOT EXISTS clipper.retention_policies (
    item text PRIMARY KEY,
    keep_days integer NOT NULL CHECK (keep_days >= 1),
    description text NOT NULL,
    updated_at timestamptz NOT NULL DEFAULT now()
);

INSERT INTO clipper.retention_policies (item, keep_days, description) VALUES
    ('published_video', 5, 'Videos of published runs, once YouTube replay no longer needs them'),
    ('frame_image', 7, 'Still images of published runs'),
    ('unfinished_run', 7, 'Run folders that were never published'),
    ('airflow_task_log', 7, 'Airflow log files'),
    ('airflow_history', 14, 'Airflow metadata database rows')
ON CONFLICT (item) DO NOTHING;

GRANT SELECT, UPDATE ON clipper.retention_policies TO airflow, ubuntu;
