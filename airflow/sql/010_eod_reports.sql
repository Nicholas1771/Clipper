CREATE TABLE IF NOT EXISTS clipper.eod_reports (
    report_date date PRIMARY KEY,
    state text NOT NULL CHECK (state IN ('sending', 'sent')),
    updated_at timestamptz NOT NULL DEFAULT now()
);

GRANT SELECT, INSERT, UPDATE ON clipper.eod_reports TO airflow;
