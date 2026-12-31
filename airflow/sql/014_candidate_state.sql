CREATE TABLE IF NOT EXISTS clipper.attempted_candidates (
    account_id text NOT NULL,
    creator_id text NOT NULL,
    clip_id text NOT NULL CHECK (clip_id <> ''),
    attempted_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (account_id, creator_id, clip_id),
    CONSTRAINT attempted_candidates_creator_fkey FOREIGN KEY (account_id, creator_id)
        REFERENCES clipper.account_creator (account_id, creator_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS clipper.candidate_caches (
    account_id text NOT NULL,
    creator_id text NOT NULL,
    payload jsonb NOT NULL,
    updated_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (account_id, creator_id),
    CONSTRAINT candidate_caches_creator_fkey FOREIGN KEY (account_id, creator_id)
        REFERENCES clipper.account_creator (account_id, creator_id) ON DELETE CASCADE
);

GRANT SELECT, INSERT ON clipper.attempted_candidates TO airflow, ubuntu;
GRANT SELECT, INSERT, UPDATE ON clipper.candidate_caches TO airflow, ubuntu;
