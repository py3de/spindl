-- Spindl knowledge base: one DuckDB file shared by both pipelines.
--   Part B (documents -> knowledge) writes: documents, specs, faults, maintenance_rules, safety_conditions, review_log
--   Part C (machine data)           writes: machines, processes, runs, run_features
--   The bridge between them:                 assets (from knowledge/registry.yaml)
-- Every fact extracted from a manual keeps its source (document + page) so answers can cite it.

-- ------------------------------------------------------------------ Part B: documents
CREATE TABLE IF NOT EXISTS documents (
    doc_id        VARCHAR PRIMARY KEY,   -- e.g. R911347581 (Rexroth) or R414007537 (AVENTICS)
    title         VARCHAR NOT NULL,
    family        VARCHAR NOT NULL,      -- servomotor | drive | pneumatics | robotics | ...
    publisher     VARCHAR NOT NULL,      -- Bosch Rexroth AG | Emerson (AVENTICS)
    doc_type      VARCHAR NOT NULL,      -- operating_instructions | quick_start | overview
    language      VARCHAR NOT NULL,      -- de | en | multi
    edition       VARCHAR,
    pages         INTEGER,
    sha256        VARCHAR NOT NULL,
    twin_doc_id   VARCHAR                -- the same manual in the other language, if any
);

CREATE TABLE IF NOT EXISTS specs (       -- technical data, one row per product variant and parameter
    spec_id       VARCHAR PRIMARY KEY,
    doc_id        VARCHAR NOT NULL REFERENCES documents(doc_id),
    page          INTEGER NOT NULL,
    product       VARCHAR NOT NULL,      -- product family, e.g. HCS01
    variant       VARCHAR NOT NULL,      -- type code, e.g. HCS01.1E-W0018
    parameter     VARCHAR NOT NULL,      -- normalized English name, e.g. rated_input_current
    label         VARCHAR NOT NULL,      -- label as printed in the manual
    symbol        VARCHAR,
    value_text    VARCHAR NOT NULL,      -- as printed, e.g. "12.8 or 9.6"
    value_num     DOUBLE,                -- first numeric value in SI-compatible unit, if any
    unit          VARCHAR,
    conditions    VARCHAR,               -- e.g. "UL", "at 40 °C", "1-phase / 3-phase"
    method        VARCHAR NOT NULL,      -- rule | llm
    confidence    DOUBLE NOT NULL,
    status        VARCHAR NOT NULL DEFAULT 'pending'   -- pending | approved | rejected
);

CREATE TABLE IF NOT EXISTS faults (      -- symptom -> cause -> remedy, as in troubleshooting tables
    fault_id      VARCHAR PRIMARY KEY,
    doc_id        VARCHAR NOT NULL REFERENCES documents(doc_id),
    page          INTEGER NOT NULL,
    language      VARCHAR NOT NULL,
    product       VARCHAR NOT NULL,
    component     VARCHAR,
    symptom       VARCHAR NOT NULL,
    cause         VARCHAR NOT NULL,
    remedy        VARCHAR NOT NULL,
    twin_fault_id VARCHAR,               -- matching row in the other language
    method        VARCHAR NOT NULL,
    confidence    DOUBLE NOT NULL,
    status        VARCHAR NOT NULL DEFAULT 'pending'
);

CREATE TABLE IF NOT EXISTS maintenance_rules (
    rule_id         VARCHAR PRIMARY KEY,
    doc_id          VARCHAR NOT NULL REFERENCES documents(doc_id),
    page            INTEGER NOT NULL,
    language        VARCHAR NOT NULL,
    product         VARCHAR NOT NULL,
    component       VARCHAR,             -- e.g. bearing, cooling ribs, holding brake
    task            VARCHAR NOT NULL,    -- e.g. "clean cooling ribs"
    interval_value  DOUBLE,
    interval_unit   VARCHAR,             -- hours | operating_hours | months | years | cycles
    interval_kind   VARCHAR,             -- at_latest | every | after | condition_based
    condition       VARCHAR,             -- e.g. "if heavily soiled"
    consequence     VARCHAR,             -- what happens if skipped
    quote           VARCHAR NOT NULL,    -- short source sentence (<= 30 words) for the citation check
    method          VARCHAR NOT NULL,
    confidence      DOUBLE NOT NULL,
    status          VARCHAR NOT NULL DEFAULT 'pending'
);

CREATE TABLE IF NOT EXISTS safety_conditions (
    safety_id     VARCHAR PRIMARY KEY,
    doc_id        VARCHAR NOT NULL REFERENCES documents(doc_id),
    page          INTEGER NOT NULL,
    language      VARCHAR NOT NULL,
    product       VARCHAR NOT NULL,
    level         VARCHAR NOT NULL,      -- danger | warning | caution | notice
    hazard        VARCHAR NOT NULL,      -- e.g. "hot surface > 60 °C"
    applies_to    VARCHAR,               -- task or situation
    measures      VARCHAR NOT NULL,      -- what to do
    method        VARCHAR NOT NULL,
    confidence    DOUBLE NOT NULL,
    status        VARCHAR NOT NULL DEFAULT 'pending'
);

CREATE TABLE IF NOT EXISTS review_log (  -- every human decision on an extracted record
    review_id     VARCHAR PRIMARY KEY,
    record_table  VARCHAR NOT NULL,
    record_id     VARCHAR NOT NULL,
    decision      VARCHAR NOT NULL,      -- approve | reject | edit
    reviewer      VARCHAR NOT NULL,
    note          VARCHAR,
    decided_at    TIMESTAMP NOT NULL
);

-- ------------------------------------------------------------------ Part C: machine data
CREATE TABLE IF NOT EXISTS machines (
    machine_id    VARCHAR PRIMARY KEY,   -- M01, M02, M03 (Bosch CNC_Machining dataset)
    machine_type  VARCHAR NOT NULL,      -- cnc_milling
    description   VARCHAR
);

CREATE TABLE IF NOT EXISTS processes (
    process_id    VARCHAR PRIMARY KEY,   -- OP00 ... OP14
    description   VARCHAR
);

CREATE TABLE IF NOT EXISTS runs (        -- one recorded execution of a process on a machine
    run_id        VARCHAR PRIMARY KEY,   -- e.g. M02_Aug_2019_OP03_000
    machine_id    VARCHAR NOT NULL REFERENCES machines(machine_id),
    process_id    VARCHAR NOT NULL REFERENCES processes(process_id),
    timeframe     VARCHAR NOT NULL,      -- e.g. Aug_2019 (dataset period, 6 months each)
    period_start  DATE NOT NULL,
    label         VARCHAR NOT NULL,      -- good | bad
    n_samples     INTEGER NOT NULL,
    duration_s    DOUBLE NOT NULL        -- n_samples / 2000 Hz
);

CREATE TABLE IF NOT EXISTS run_features (-- vibration features per run and axis
    run_id        VARCHAR NOT NULL REFERENCES runs(run_id),
    axis          VARCHAR NOT NULL,      -- x | y | z
    rms           DOUBLE NOT NULL,
    peak          DOUBLE NOT NULL,
    crest_factor  DOUBLE NOT NULL,
    kurtosis      DOUBLE NOT NULL,
    band_0_100    DOUBLE,                -- spectral energy share per frequency band (Hz)
    band_100_300  DOUBLE,
    band_300_600  DOUBLE,
    band_600_1000 DOUBLE,
    PRIMARY KEY (run_id, axis)
);

-- ------------------------------------------------------------------ bridge
CREATE TABLE IF NOT EXISTS assets (      -- which components each machine uses (DEMO ASSUMPTION, see registry.yaml)
    asset_id      VARCHAR PRIMARY KEY,   -- e.g. M02-SPINDLE-MOTOR
    machine_id    VARCHAR NOT NULL REFERENCES machines(machine_id),
    role          VARCHAR NOT NULL,      -- spindle_motor | axis_motor | drive | pneumatics
    product       VARCHAR NOT NULL,      -- MS2N, HCS01, ...
    variant       VARCHAR,               -- type code, if assumed
    doc_ids       VARCHAR NOT NULL,      -- manuals for this component, comma-separated
    installed     DATE,
    assumption    BOOLEAN NOT NULL DEFAULT TRUE
);
