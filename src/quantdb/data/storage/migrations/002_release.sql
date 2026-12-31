CREATE TABLE raw_capture (
    capture_id text PRIMARY KEY,
    source text NOT NULL,
    collected_at timestamptz NOT NULL,
    object_hash text NOT NULL,
    UNIQUE(source, collected_at, object_hash)
);
CREATE TABLE fact_version (
    digest text PRIMARY KEY,
    security_id text NOT NULL REFERENCES security,
    field text NOT NULL, period_end timestamptz NOT NULL,
    statement_basis text NOT NULL, unit text NOT NULL,
    available_at timestamptz NOT NULL, recorded_at timestamptz NOT NULL,
    source_revision integer NOT NULL, quality text NOT NULL CHECK (quality IN ('A','B','C')),
    source_document text NOT NULL, value double precision NOT NULL
);
CREATE TABLE dataset_release (
    release_id text PRIMARY KEY,
    parent_id text REFERENCES dataset_release,
    prices_hash text NOT NULL,
    listing_cutoff bigint NOT NULL,
    identifier_cutoff bigint NOT NULL,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp()
);
CREATE TABLE release_fact (
    release_id text REFERENCES dataset_release,
    digest text REFERENCES fact_version,
    PRIMARY KEY (release_id, digest)
);
CREATE TABLE release_raw (
    release_id text REFERENCES dataset_release,
    capture_id text REFERENCES raw_capture,
    PRIMARY KEY (release_id, capture_id)
);
CREATE TABLE active_dataset (
    singleton boolean PRIMARY KEY CHECK (singleton),
    release_id text NOT NULL REFERENCES dataset_release
);
