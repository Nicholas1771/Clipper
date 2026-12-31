-- Host-wide settings: one row. Change values with UPDATE; nothing is read from .env files.
CREATE TABLE IF NOT EXISTS clipper.app_settings (
    id boolean PRIMARY KEY DEFAULT true CHECK (id),
    environment text NOT NULL DEFAULT 'PROD' CHECK (environment IN ('PROD', 'LOCAL')),
    -- Sourcing
    source_attempts_per_slot integer NOT NULL DEFAULT 3 CHECK (source_attempts_per_slot > 0),
    allow_download_bypass boolean NOT NULL DEFAULT false,
    -- AI
    gemini_model text NOT NULL DEFAULT 'gemini-2.5-flash-lite',
    watermark_model text NOT NULL DEFAULT 'gemini-2.5-flash',
    kick_placement_model text NOT NULL DEFAULT 'gemini-2.5-flash',
    context_model text NOT NULL DEFAULT 'gemini-2.5-flash',
    gemini_timeout_seconds integer NOT NULL DEFAULT 180 CHECK (gemini_timeout_seconds > 0),
    -- Editing
    title_prefix text NOT NULL DEFAULT 'Clip',
    source_contrast double precision NOT NULL DEFAULT 1.0 CHECK (source_contrast BETWEEN 0 AND 3),
    source_sharpness double precision NOT NULL DEFAULT 0 CHECK (source_sharpness BETWEEN 0 AND 5),
    watermark_top_y double precision NOT NULL DEFAULT 0.5 CHECK (watermark_top_y BETWEEN 0 AND 1),
    watermark_bottom_y double precision NOT NULL DEFAULT 0.5 CHECK (watermark_bottom_y BETWEEN 0 AND 1),
    watermark_opacity double precision NOT NULL DEFAULT 0.42 CHECK (watermark_opacity BETWEEN 0 AND 1),
    watermark_size double precision NOT NULL DEFAULT 0.02 CHECK (watermark_size BETWEEN 0 AND 1),
    watermark_font_file text,
    watermark_font_name text,
    kick_overlay_top_y double precision NOT NULL DEFAULT 0.1 CHECK (kick_overlay_top_y BETWEEN 0 AND 1),
    kick_overlay_bottom_y double precision NOT NULL DEFAULT 0.8 CHECK (kick_overlay_bottom_y BETWEEN 0 AND 1),
    trim_start_seconds double precision NOT NULL DEFAULT 0 CHECK (trim_start_seconds BETWEEN 0 AND 3600),
    trim_end_seconds double precision NOT NULL DEFAULT 0 CHECK (trim_end_seconds BETWEEN 0 AND 3600),
    audio_pitch_scale double precision NOT NULL DEFAULT 1.0 CHECK (audio_pitch_scale BETWEEN 0.5 AND 2),
    ready_stability_seconds integer NOT NULL DEFAULT 5 CHECK (ready_stability_seconds >= 0),
    -- Publishing and media storage
    facebook_app_id text NOT NULL DEFAULT '',
    youtube_client_id text NOT NULL DEFAULT '',
    instagram_insights_api_version text NOT NULL DEFAULT 'v24.0',
    -- Posts with more views than this are tracked in clip.post_view_count.
    post_view_threshold integer NOT NULL DEFAULT 1000 CHECK (post_view_threshold >= 0),
    media_base_url text NOT NULL DEFAULT '',
    r2_account_id text NOT NULL DEFAULT '',
    r2_bucket_name text NOT NULL DEFAULT '',
    r2_public_base_url text NOT NULL DEFAULT '',
    r2_key_prefix text NOT NULL DEFAULT 'processing',
    s3_bucket_name text NOT NULL DEFAULT '',
    s3_region text NOT NULL DEFAULT '',
    s3_public_base_url text NOT NULL DEFAULT '',
    s3_key_prefix text NOT NULL DEFAULT 'processing',
    -- Email alerts
    alert_email_enabled boolean NOT NULL DEFAULT true,
    alert_email_smtp_host text NOT NULL DEFAULT '',
    alert_email_smtp_port integer NOT NULL DEFAULT 587,
    alert_email_use_tls boolean NOT NULL DEFAULT true,
    alert_email_from text NOT NULL DEFAULT '',
    alert_email_to text NOT NULL DEFAULT '',
    alert_email_timeout_seconds integer NOT NULL DEFAULT 20
);
ALTER TABLE clipper.app_settings
    ADD COLUMN IF NOT EXISTS post_view_threshold integer NOT NULL DEFAULT 1000 CHECK (post_view_threshold >= 0);
INSERT INTO clipper.app_settings (id) VALUES (true) ON CONFLICT DO NOTHING;

GRANT SELECT ON clipper.app_settings TO ubuntu, airflow;
