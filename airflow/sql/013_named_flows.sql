-- A named flow is the stable pipeline identity. Existing account/creator pairs are
-- retained as one flow named <account>-<creator>; additional rows may reuse the
-- same creator with a different name.
ALTER TABLE clipper.account_creator_flow
    ADD COLUMN IF NOT EXISTS flow_name text;
UPDATE clipper.account_creator_flow
SET flow_name = CASE
    WHEN char_length(account_id || '-' || creator_id) <= 48
        THEN account_id || '-' || creator_id
    ELSE left(account_id, 20) || '-' || left(creator_id, 18) || '-'
        || substr(md5(account_id || ':' || creator_id), 1, 8)
END
WHERE flow_name IS NULL OR btrim(flow_name) = '';
ALTER TABLE clipper.account_creator_flow
    ALTER COLUMN flow_name SET NOT NULL,
    ADD COLUMN IF NOT EXISTS caption_prefix text,
    ADD COLUMN IF NOT EXISTS generate_caption_ai boolean NOT NULL DEFAULT true,
    ADD COLUMN IF NOT EXISTS enabled boolean NOT NULL DEFAULT true;
UPDATE clipper.account_creator_flow
SET generate_caption_ai = instagram_caption_file IS NULL
WHERE generate_caption_ai;

DO $$
DECLARE
    current_pk text;
    current_definition text;
BEGIN
    SELECT conname, pg_get_constraintdef(oid)
    INTO current_pk, current_definition
    FROM pg_constraint
    WHERE conrelid = 'clipper.account_creator_flow'::regclass
      AND contype = 'p';
    IF current_pk IS NOT NULL AND current_definition <> 'PRIMARY KEY (account_id, flow_name)' THEN
        EXECUTE format(
            'ALTER TABLE clipper.account_creator_flow DROP CONSTRAINT %I',
            current_pk
        );
    END IF;
END
$$;
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conrelid = 'clipper.account_creator_flow'::regclass
          AND contype = 'p'
    ) THEN
        ALTER TABLE clipper.account_creator_flow
            ADD CONSTRAINT account_creator_flow_pkey PRIMARY KEY (account_id, flow_name);
    END IF;
END
$$;
CREATE UNIQUE INDEX IF NOT EXISTS account_creator_flow_name_idx
    ON clipper.account_creator_flow (account_id, flow_name);
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conrelid = 'clipper.account_creator_flow'::regclass
          AND conname = 'account_creator_flow_name_check'
    ) THEN
        ALTER TABLE clipper.account_creator_flow
            ADD CONSTRAINT account_creator_flow_name_check
                CHECK (flow_name ~ '^[a-z0-9][a-z0-9_-]{0,47}$');
    END IF;
END
$$;

ALTER TABLE clipper.clip ADD COLUMN IF NOT EXISTS flow_name text;
UPDATE clipper.clip c
SET flow_name = f.flow_name
FROM clipper.account_creator_flow f
WHERE c.flow_name IS NULL
  AND c.account_id = f.account_id
  AND c.creator_id = f.creator_id;
UPDATE clipper.clip SET flow_name='legacy' WHERE flow_name IS NULL;
ALTER TABLE clipper.clip
    ALTER COLUMN flow_name SET DEFAULT 'legacy',
    ALTER COLUMN flow_name SET NOT NULL;

UPDATE clipper.account_creator_flow f
SET instagram_plan = jsonb_set(
        f.instagram_plan, '{slots}',
        COALESCE((
            SELECT jsonb_agg(slot || jsonb_build_object('flow_name', f.flow_name))
            FROM jsonb_array_elements(f.instagram_plan->'slots') slot
        ), '[]'::jsonb)
    ) || jsonb_build_object('flow_name', f.flow_name)
WHERE f.instagram_plan IS NOT NULL
  AND f.instagram_plan ? 'slots'
  AND (f.instagram_plan->>'flow_name') IS DISTINCT FROM f.flow_name;

UPDATE clipper.account_creator_flow f
SET youtube_plan = jsonb_set(
        f.youtube_plan, '{slots}',
        COALESCE((
            SELECT jsonb_agg(slot || jsonb_build_object('flow_name', f.flow_name))
            FROM jsonb_array_elements(f.youtube_plan->'slots') slot
        ), '[]'::jsonb)
    ) || jsonb_build_object('flow_name', f.flow_name)
WHERE f.youtube_plan IS NOT NULL
  AND f.youtube_plan ? 'slots'
  AND (f.youtube_plan->>'flow_name') IS DISTINCT FROM f.flow_name;

CREATE INDEX IF NOT EXISTS clip_flow_idx
    ON clipper.clip (account_id, flow_name, slot_at);

DO $$
DECLARE
    enabled_was_missing boolean;
BEGIN
    SELECT count(*) = 0 INTO enabled_was_missing
    FROM information_schema.columns
    WHERE table_schema='clipper' AND table_name='account' AND column_name='enabled';

    ALTER TABLE clipper.account
        ADD COLUMN IF NOT EXISTS enabled boolean NOT NULL DEFAULT false,
        ADD COLUMN IF NOT EXISTS instagram_enabled boolean NOT NULL DEFAULT false,
        ADD COLUMN IF NOT EXISTS youtube_enabled boolean NOT NULL DEFAULT false,
        ADD COLUMN IF NOT EXISTS facebook_app_id text NOT NULL DEFAULT '',
        ADD COLUMN IF NOT EXISTS youtube_client_id text NOT NULL DEFAULT '';

    IF enabled_was_missing THEN
        UPDATE clipper.account
        SET enabled = status IN ('active', 'paused'),
            instagram_enabled = instagram_account_name IS NOT NULL,
            youtube_enabled = youtube_account_name IS NOT NULL;
    END IF;

    IF EXISTS (
        SELECT 1 FROM information_schema.columns
        WHERE table_schema='clipper' AND table_name='account' AND column_name='caption_prefix'
    ) THEN
        EXECUTE $sql$
            UPDATE clipper.account_creator_flow f
            SET caption_prefix = a.caption_prefix
            FROM clipper.account a
            WHERE f.caption_prefix IS NULL AND a.account_id = f.account_id
        $sql$;
    END IF;

    IF EXISTS (
        SELECT 1 FROM information_schema.columns
        WHERE table_schema='clipper' AND table_name='app_settings'
          AND column_name='facebook_app_id'
    ) THEN
        EXECUTE $sql$
            UPDATE clipper.account a
            SET facebook_app_id = COALESCE(s.facebook_app_id, ''),
                youtube_client_id = COALESCE(s.youtube_client_id, '')
            FROM clipper.app_settings s
            WHERE s.id AND (a.facebook_app_id = '' OR a.youtube_client_id = '')
        $sql$;
    END IF;
END
$$;

ALTER TABLE clipper.account DROP COLUMN IF EXISTS caption_prefix;
ALTER TABLE clipper.app_settings
    DROP COLUMN IF EXISTS facebook_app_id,
    DROP COLUMN IF EXISTS youtube_client_id,
    DROP COLUMN IF EXISTS media_base_url,
    DROP COLUMN IF EXISTS r2_account_id,
    DROP COLUMN IF EXISTS r2_bucket_name,
    DROP COLUMN IF EXISTS r2_public_base_url,
    DROP COLUMN IF EXISTS r2_key_prefix,
    DROP COLUMN IF EXISTS s3_key_prefix;

GRANT SELECT, UPDATE (enabled, instagram_enabled, youtube_enabled, facebook_app_id, youtube_client_id)
    ON clipper.account TO airflow, ubuntu;
