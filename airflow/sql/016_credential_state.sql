-- Platform tokens. Never grant this table to the public dashboard role.
CREATE TABLE IF NOT EXISTS clipper.credential_state (
    account_id text PRIMARY KEY,
    instagram_access_token text,
    instagram_token_type text,
    instagram_page_id text,
    instagram_token_expires_at timestamptz,
    instagram_token_source text,
    instagram_updated_at timestamptz,
    youtube_refresh_token text,
    youtube_updated_at timestamptz
);

GRANT SELECT, INSERT, UPDATE ON clipper.credential_state TO airflow, ubuntu;
