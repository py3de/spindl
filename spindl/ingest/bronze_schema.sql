-- Raw / bronze layer catalog (data/bronze/catalog.duckdb).
-- Unlike the knowledge base, this file is never rebuilt: it is the history of what arrived, when, from where.

CREATE TABLE IF NOT EXISTS sources (          -- copy of knowledge/sources.yaml as of the last run
    source_id    VARCHAR PRIMARY KEY,
    name         VARCHAR,
    kind         VARCHAR,                     -- documents | api | database
    formats      VARCHAR,
    connector    VARCHAR,
    owner        VARCHAR,
    licence      VARCHAR,
    synthetic    BOOLEAN,
    refresh      VARCHAR,
    storage      VARCHAR,                     -- copy | reference
    catalogued_at TIMESTAMP
);

CREATE TABLE IF NOT EXISTS raw_objects (      -- one row per unique content, whoever delivered it
    sha256       VARCHAR PRIMARY KEY,
    bytes        BIGINT,
    media_type   VARCHAR,                     -- detected from the bytes, not the file name
    storage      VARCHAR,                     -- copy: objects/<aa>/<sha256>; reference: pinned upstream
    location     VARCHAR,
    first_seen   TIMESTAMP
);

CREATE TABLE IF NOT EXISTS source_items (     -- current state of every item in every source
    source_id    VARCHAR,
    item_key     VARCHAR,                     -- stable ID inside the source: path, URL, record ID
    origin       VARCHAR,
    media_type   VARCHAR,
    sha256       VARCHAR,                     -- current content (NULL if rejected before storing)
    version_hint VARCHAR,
    status       VARCHAR,                     -- active | deleted | rejected
    detail       VARCHAR,
    first_seen   TIMESTAMP,
    last_seen    TIMESTAMP,
    last_changed TIMESTAMP,
    PRIMARY KEY (source_id, item_key)
);

CREATE TABLE IF NOT EXISTS item_events (      -- append-only audit trail of every change
    run_id       VARCHAR,
    source_id    VARCHAR,
    item_key     VARCHAR,
    event        VARCHAR,                     -- new | changed | deleted | rejected | failed
    sha256       VARCHAR,
    previous_sha256 VARCHAR,
    detail       VARCHAR,
    event_at     TIMESTAMP
);

CREATE TABLE IF NOT EXISTS ingest_runs (
    run_id       VARCHAR PRIMARY KEY,
    source_id    VARCHAR,
    mode         VARCHAR,                     -- full | incremental
    started_at   TIMESTAMP,
    finished_at  TIMESTAMP,
    status       VARCHAR,                     -- ok | partial | unavailable | error
    seen INTEGER, new INTEGER, changed INTEGER, unchanged INTEGER,
    deleted INTEGER, rejected INTEGER, failed INTEGER,
    cursor       VARCHAR,                     -- where the next incremental run continues
    message      VARCHAR
);

CREATE TABLE IF NOT EXISTS fingerprints (     -- text fingerprint per object, for near-duplicate detection
    sha256       VARCHAR PRIMARY KEY,
    media_type   VARCHAR,
    text_chars   INTEGER,
    shingles     INTEGER,
    minhash      UBIGINT[]
);

CREATE TABLE IF NOT EXISTS near_duplicates (
    sha256_a     VARCHAR,
    sha256_b     VARCHAR,
    similarity   DOUBLE,                      -- estimated Jaccard similarity of word 5-grams
    detected_at  TIMESTAMP,
    PRIMARY KEY (sha256_a, sha256_b)
);

-- Exact duplicates: the same bytes delivered as more than one item (stored only once).
CREATE OR REPLACE VIEW exact_duplicates AS
SELECT sha256, count(*) AS copies,
       list(source_id || ':' || item_key ORDER BY source_id, item_key) AS items
FROM source_items WHERE status = 'active' AND sha256 IS NOT NULL
GROUP BY sha256 HAVING count(*) > 1;
