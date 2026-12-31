CREATE TABLE entity (
    entity_id text PRIMARY KEY, name text NOT NULL
);
CREATE TABLE security (
    security_id text PRIMARY KEY,
    entity_id text NOT NULL REFERENCES entity,
    asset_class text NOT NULL, currency text NOT NULL
);
CREATE TABLE listing (
    listing_id text PRIMARY KEY,
    security_id text NOT NULL REFERENCES security,
    exchange text NOT NULL
);
CREATE TABLE listing_event (
    event_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    listing_id text NOT NULL REFERENCES listing,
    effective_at timestamptz NOT NULL, recorded_at timestamptz NOT NULL,
    active boolean NOT NULL,
    UNIQUE(listing_id, effective_at, recorded_at)
);
CREATE TABLE identifier_event (
    event_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    provider text NOT NULL CHECK (provider IN ('KRX', 'DATAGUIDE', 'OPENDART', 'ISIN')),
    code text NOT NULL,
    kind text NOT NULL CHECK (kind IN ('entity', 'security', 'listing')),
    effective_at timestamptz NOT NULL, recorded_at timestamptz NOT NULL,
    entity_id text REFERENCES entity,
    security_id text REFERENCES security,
    listing_id text REFERENCES listing,
    CHECK ((entity_id IS NULL OR kind = 'entity') AND
           (security_id IS NULL OR kind = 'security') AND
           (listing_id IS NULL OR kind = 'listing')),
    UNIQUE(provider, code, kind, effective_at, recorded_at)
);
