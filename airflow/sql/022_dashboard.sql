-- Read-only access for the public dashboard. Never grant secret account columns or app_settings
-- (host settings include the alert email addresses).
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'clipperweb') THEN
        CREATE ROLE clipperweb LOGIN;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'clipperadmin') THEN
        CREATE ROLE clipperadmin LOGIN;
    END IF;
END $$;
ALTER ROLE clipperweb CONNECTION LIMIT 6;
ALTER ROLE clipperweb SET default_transaction_read_only = on;
ALTER ROLE clipperweb SET statement_timeout = '5s';
ALTER ROLE clipperadmin CONNECTION LIMIT 3;
ALTER ROLE clipperadmin SET statement_timeout = '10s';

CREATE TABLE IF NOT EXISTS clipper.admin_audit (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    admin_name text NOT NULL,
    action text NOT NULL,
    account_id text,
    creator_id text,
    platform text,
    before_value jsonb,
    after_value jsonb NOT NULL,
    occurred_at timestamptz NOT NULL DEFAULT now()
);

-- Calls recorded without a cost are priced here: refused prompts at zero, the few with no usable
-- response at the average of similar calls (flagged as estimated).
DROP VIEW IF EXISTS clipper.ai_costs;
CREATE VIEW clipper.ai_costs AS
WITH priced AS (
    SELECT *, CASE
        WHEN cost_usd IS NOT NULL THEN cost_usd::numeric
        WHEN actual_model = 'gemini-3.5-flash-lite' AND unknown_reason = 'unpriced model'
             AND (usage_json::jsonb ? 'candidatesTokenCount' OR usage_json::jsonb ? 'thoughtsTokenCount') THEN (
            (COALESCE((usage_json::jsonb ->> 'promptTokenCount')::numeric, 0)
                 - COALESCE((usage_json::jsonb ->> 'cachedContentTokenCount')::numeric, 0)) * 0.30
            + COALESCE((usage_json::jsonb ->> 'cachedContentTokenCount')::numeric, 0) * 0.03
            + (COALESCE((usage_json::jsonb ->> 'candidatesTokenCount')::numeric, 0)
                 + COALESCE((usage_json::jsonb ->> 'thoughtsTokenCount')::numeric, 0)) * 2.50
        ) / 1000000
        -- Input only and nothing generated: Gemini refused the request, which it does not bill.
        WHEN usage_json::jsonb ->> 'totalTokenCount' = usage_json::jsonb ->> 'promptTokenCount'
             AND finish_reason <> 'SAFETY' THEN 0
    END AS usd
    FROM clipper.reporting_gemini
), averages AS (
    SELECT actual_model, stage, avg(usd) AS usd FROM priced WHERE usd > 0 GROUP BY 1, 2
)
SELECT p.account_id, p.id, p.run_id, p.creator, p.occurred_at::timestamptz AS occurred_at,
       p.actual_model AS model, p.stage,
       COALESCE(p.usd, a.usd) * p.fx_rate::numeric AS cost_cad,
       p.usd IS NULL AS estimated
FROM priced p LEFT JOIN averages a USING (actual_model, stage);

GRANT USAGE ON SCHEMA clipper TO clipperweb;
REVOKE SELECT ON clipper.account FROM clipperweb;
-- Listed one by one so that a new table is never published by accident.
GRANT SELECT ON
    clipper.creator, clipper.clip,
    clipper.reporting_apify, clipper.reporting_gemini,
    clipper.retention_policies,
    clipper.ai_costs, clipper.error_event
TO clipperweb;
REVOKE SELECT ON clipper.account_creator_flow FROM clipperweb;
GRANT SELECT (
    account_id, flow_name, creator_id, caption_prefix, generate_caption_ai, enabled,
    instagram_posts_per_day, instagram_min_posts_per_day,
    youtube_posts_per_day, youtube_min_posts_per_day, instagram_enabled, youtube_enabled,
    instagram_start_hour, instagram_end_hour, youtube_start_hour, youtube_end_hour,
    min_gap_minutes, lookback_hours, minimum_view_count, youtube_source_mode,
    youtube_source_days, youtube_category_id, instagram_caption_file, instagram_cover_image,
    candidate_cache, candidate_cache_updated_at, instagram_plan, youtube_plan,
    create_datetime_utc, updated_at
) ON clipper.account_creator_flow TO clipperweb;
GRANT SELECT (account_id, status, instagram_account_name, youtube_account_name)
    ON clipper.account TO clipperweb;

GRANT USAGE ON SCHEMA clipper TO clipperadmin;
GRANT SELECT ON ALL TABLES IN SCHEMA clipper TO clipperadmin;
GRANT INSERT, UPDATE, DELETE ON clipper.account, clipper.creator, clipper.account_creator_flow TO clipperadmin;
GRANT INSERT, UPDATE (
    account_id, instagram_account_name, youtube_account_name, status, enabled,
    instagram_enabled, youtube_enabled, facebook_app_id, youtube_client_id,
    instagram_user_id, owner_name, alert_email_to,
    instagram_access_token, instagram_token_type, instagram_page_id,
    instagram_token_expires_at, instagram_token_source, instagram_updated_at,
    youtube_refresh_token, youtube_updated_at
) ON clipper.account TO clipperadmin;
GRANT UPDATE (stage, error, updated_at) ON clipper.clip TO clipperadmin;
GRANT UPDATE ON clipper.app_settings TO clipperadmin;
GRANT INSERT ON clipper.admin_audit TO clipperadmin;
GRANT USAGE ON SEQUENCE clipper.admin_audit_id_seq TO clipperadmin;
