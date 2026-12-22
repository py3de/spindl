-- Governance tables (Phase 0.5 - 0.7), in the same metadata catalog as the raw store (data/bronze/catalog.duckdb).
-- The provenance tables (0.4) are in spindl/ingest/bronze_schema.sql, because ingestion writes them too.

-- 0.5 Document identity and versioning: a document is a logical thing ("WI-003"), a version is content.
CREATE TABLE IF NOT EXISTS documents (
    doc_id       VARCHAR PRIMARY KEY,
    title        VARCHAR,
    work_id      VARCHAR,          -- groups language versions of the same document (DE/EN twins)
    language     VARCHAR,
    source_id    VARCHAR,          -- authoritative source (where it was first identified)
    resolved_by  VARCHAR,          -- manifest | document_property | file_name | record_id | url | content
    current_sha256 VARCHAR
);

CREATE TABLE IF NOT EXISTS document_versions (
    doc_id       VARCHAR,
    sha256       VARCHAR,
    version_label VARCHAR,
    state        VARCHAR,          -- current | superseded | withdrawn
    valid_from   TIMESTAMP,
    valid_to     TIMESTAMP,
    PRIMARY KEY (doc_id, sha256)
);

CREATE TABLE IF NOT EXISTS document_locations (   -- where each version lives; copies share a version
    doc_id       VARCHAR,
    sha256       VARCHAR,
    source_id    VARCHAR,
    item_key     VARCHAR,
    status       VARCHAR,          -- the item's status: active | deleted
    is_copy      BOOLEAN,          -- found again outside the authoritative source
    PRIMARY KEY (source_id, item_key)
);

-- 0.7 Personal data. Values are never stored: only a keyed hash (to count repeats) and a masked preview.
CREATE TABLE IF NOT EXISTS content_scans (   -- everything learned from reading one object, cached per configuration
    sha256       VARCHAR,
    scan_key     VARCHAR,          -- fingerprint of detector, markers and declared columns; new config = rescan
    scanned_at   TIMESTAMP,
    language     VARCHAR,
    pages        INTEGER,
    text_chars   BIGINT,
    findings     INTEGER,          -- personal-data findings (organisation contacts not counted)
    marker_level VARCHAR,          -- highest classification stamp found, if any
    marker_text  VARCHAR,
    machines     VARCHAR[],        -- machine and asset IDs mentioned in the content
    assets       VARCHAR[],
    PRIMARY KEY (sha256, scan_key)
);

CREATE TABLE IF NOT EXISTS pii_findings (
    sha256       VARCHAR,
    scan_key     VARCHAR,
    entity       VARCHAR,
    category     VARCHAR,          -- personal | organisation
    sensitive    BOOLEAN,
    page         INTEGER,
    start_pos    INTEGER,          -- character offsets in the page text; row number for table findings
    end_pos      INTEGER,
    score        DOUBLE,
    recognizer   VARCHAR,
    value_hash   VARCHAR,
    preview      VARCHAR
);

-- 0.6 Classification and scope per item, with the reasons that led to it.
CREATE TABLE IF NOT EXISTS item_governance (
    source_id    VARCHAR,
    item_key     VARCHAR,
    sha256       VARCHAR,
    doc_id       VARCHAR,
    version_label VARCHAR,
    version_state VARCHAR,
    level        VARCHAR,
    personal_data BOOLEAN,
    sensitive_personal_data BOOLEAN,
    pii_entities VARCHAR[],
    machines     VARCHAR[],
    assets       VARCHAR[],
    plants       VARCHAR[],
    synthetic    BOOLEAN,
    reasons      VARCHAR[],
    retention_until DATE,
    retention_action VARCHAR,      -- delete | remove personal data | keep while in use
    policy_version VARCHAR,
    activity_id  VARCHAR,
    classified_at TIMESTAMP,
    PRIMARY KEY (source_id, item_key)
);

-- Governed text (silver): extracted text with personal data redacted; what Phase 1 will chunk and embed.
CREATE TABLE IF NOT EXISTS silver_texts (
    raw_sha256   VARCHAR,
    scan_key     VARCHAR,
    silver_sha256 VARCHAR,
    path         VARCHAR,
    redactions   INTEGER,
    pages        INTEGER,
    created_at   TIMESTAMP,
    PRIMARY KEY (raw_sha256, scan_key)
);

CREATE TABLE IF NOT EXISTS governance_decisions (  -- overrides as applied, the audit trail of manual decisions
    activity_id  VARCHAR,
    item         VARCHAR,
    from_level   VARCHAR,
    to_level     VARCHAR,
    reason       VARCHAR,
    approved_by  VARCHAR,
    approved_on  DATE,
    applied_at   TIMESTAMP
);

-- Block 3: OCR results per page (expensive, so cached) and page facts the quality gate reads.
CREATE TABLE IF NOT EXISTS ocr_pages (
    sha256       VARCHAR,
    page         INTEGER,
    engine       VARCHAR,
    confidence   DOUBLE,
    words        INTEGER,
    text         VARCHAR,          -- raw OCR text: same sensitivity as the raw object, kept in this catalog only
    created_at   TIMESTAMP,
    PRIMARY KEY (sha256, page, engine)
);
ALTER TABLE content_scans ADD COLUMN IF NOT EXISTS parse_error VARCHAR;
ALTER TABLE content_scans ADD COLUMN IF NOT EXISTS blank_pages INTEGER;
ALTER TABLE content_scans ADD COLUMN IF NOT EXISTS low_text_pages INTEGER;
ALTER TABLE content_scans ADD COLUMN IF NOT EXISTS ocr_needed_pages INTEGER;
ALTER TABLE content_scans ADD COLUMN IF NOT EXISTS ocr_pages INTEGER;
ALTER TABLE content_scans ADD COLUMN IF NOT EXISTS ocr_confidence DOUBLE;
ALTER TABLE content_scans ADD COLUMN IF NOT EXISTS garbled_ratio DOUBLE;
