-- Quality gate and metadata (Phase 0.8 and 0.10), in the metadata catalog (data/bronze/catalog.duckdb).

CREATE TABLE IF NOT EXISTS item_metadata (      -- the metadata record every chunk will inherit in Phase 1
    source_id    VARCHAR,
    item_key     VARCHAR,
    doc_id       VARCHAR,
    title        VARCHAR,
    doc_type     VARCHAR,
    products     VARCHAR[],
    product_families VARCHAR[],
    assets       VARCHAR[],
    machines     VARCHAR[],
    plants       VARCHAR[],
    language     VARCHAR,
    level        VARCHAR,
    personal_data BOOLEAN,
    version_label VARCHAR,
    version_state VARCHAR,
    valid_from   TIMESTAMP,
    source_kind  VARCHAR,
    owner        VARCHAR,
    synthetic    BOOLEAN,
    media_type   VARCHAR,
    pages        INTEGER,
    completeness DOUBLE,             -- filled required fields / required fields
    missing      VARCHAR[],
    invalid      VARCHAR[],          -- values outside their vocabulary
    PRIMARY KEY (source_id, item_key)
);

CREATE TABLE IF NOT EXISTS contract_checks (    -- cached per object and contract version
    sha256       VARCHAR,
    contract_fp  VARCHAR,
    readable     BOOLEAN,
    violations   INTEGER,
    details      VARCHAR,            -- JSON: the first violations, and facts such as the data type found
    checked_at   TIMESTAMP,
    PRIMARY KEY (sha256, contract_fp)
);

CREATE TABLE IF NOT EXISTS quality_results (    -- one row per item and check, rebuilt each run
    source_id    VARCHAR,
    item_key     VARCHAR,
    check_name   VARCHAR,
    value        DOUBLE,
    status       VARCHAR,            -- pass | warn | fail
    detail       VARCHAR
);

CREATE TABLE IF NOT EXISTS quality_gate (       -- the decision per item
    source_id    VARCHAR,
    item_key     VARCHAR,
    status       VARCHAR,            -- pass | warn | fail
    route        VARCHAR,            -- rag | sql | archive (superseded) | quarantine
    reasons      VARCHAR[],
    activity_id  VARCHAR,
    PRIMARY KEY (source_id, item_key)
);

CREATE TABLE IF NOT EXISTS quality_sources (    -- the eight rates per source and run (kept as history)
    activity_id  VARCHAR,
    source_id    VARCHAR,
    metric       VARCHAR,
    value        DOUBLE,
    status       VARCHAR,
    measured_at  TIMESTAMP
);
