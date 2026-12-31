CREATE TABLE file_import (
    import_id text PRIMARY KEY,
    provider text NOT NULL,
    batch_id text NOT NULL,
    base_release_id text NOT NULL REFERENCES dataset_release,
    capture_id text NOT NULL REFERENCES raw_capture,
    metadata jsonb NOT NULL,
    status text NOT NULL CHECK (status IN ('ready', 'unchanged', 'quarantined')),
    report jsonb NOT NULL,
    facts_hash text
);
