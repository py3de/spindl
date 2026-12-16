# Spindl — industrial maintenance copilot

Spindl turns **machine manuals into structured, cited knowledge** and lets engineers **ask questions about
machine data in plain language** — then joins both, so a question like

> *"M02 shows rising vibration in OP07. What could cause it, and what should we check?"*

is answered from the machine's vibration data **and** the motor manual's troubleshooting table, with the page
it came from.

| Part | What it does | Data |
|---|---|---|
| **B — documents → knowledge** | Parses technical manuals and extracts checked records: technical data per product variant, fault → cause → remedy, maintenance rules with intervals, safety conditions. Every record keeps its source page. | 25 operating instructions from Bosch Rexroth (IndraDrive drives, MS2N/MS2S servo motors, ctrlX DRIVE) and AVENTICS (pneumatics), German and English |
| **C — talk to your data** | Answers questions over machine data with checked, read-only SQL, a chart and an explanation; refuses when the data can't answer. | Real vibration recordings of 3 CNC milling machines, 15 operations, 2018–2021 (Bosch Research, CC BY 4.0) |
| **Bridge** | An asset registry links each machine to its motors, drives and pneumatics — and so to their manuals. | `knowledge/registry.yaml` (a demo assumption, see below) |

**Status: phase 0 — foundation.** Repository, knowledge-base schema, data catalog, verified data downloads and CI.
Extraction (B) and the agent (C) follow in the next phases, see [Roadmap](#roadmap).

## Architecture

```
 data/raw (never in git)              pipelines (offline)                          one knowledge base
 manuals/*.pdf ─ download --from ─►  B: parse → split languages → extract   ─┐
                                        → validate → human review           ├─►  knowledge/spindl.duckdb
 cnc/*.h5 ───── git clone, lock ──►  C: vibration features per run         ─┤    documents · specs · faults ·
                                                                             │    maintenance_rules · safety ·
 knowledge/registry.yaml (assets) ──────────────────────────────────────────┘    machines · runs · features · assets
                                                                                          │
                                          agent: catalog search → checked SQL over both → manual search with citations
```

Heavy work (PDF parsing, LLM extraction, signal processing) runs offline; the demo only reads the knowledge base.

## Data and licences

- **Manuals** are copyrighted ("All rights reserved") and are **not in this repository**.
  `data/manifests/manuals.yaml` lists each document with number, edition, language and SHA-256 checksum.
  Download them from the official sources (Bosch Rexroth media directory by document number; AVENTICS links
  in the AV03/AV05 overview sheet), then let the script find and verify them by checksum. The repository only
  holds short extracted facts with their source page.
- **CNC machine data**: Tnani, Feil, Diepold, *Smart Data Collection System for Brownfield CNC Milling Machines:
  A New Benchmark Dataset for Data-Driven Machine Monitoring*, Procedia CIRP 107 (2022) 131–136,
  [doi:10.1016/j.procir.2022.04.022](https://doi.org/10.1016/j.procir.2022.04.022) — data CC BY 4.0,
  [github.com/boschresearch/CNC_Machining](https://github.com/boschresearch/CNC_Machining). The exact commit and
  the checksum of every file are pinned in `data/manifests/cnc.lock.json`.
- **Asset registry — demo assumption.** The CNC dataset does not say which motors or drives are built into
  machines M01–M03. `knowledge/registry.yaml` assigns plausible components so the two parts can be joined;
  every asset carries `assumption = TRUE` and the app labels it. In a plant this table comes from the
  asset-management system.

Spindl is an independent portfolio project. It is not affiliated with or endorsed by Bosch, Bosch Rexroth or
Emerson; product names belong to their owners.

## Quick start

```powershell
python -m venv .venv
.venv\Scripts\activate                      # Linux/macOS: source .venv/bin/activate
pip install -r requirements-dev.txt          # includes two spaCy models (~115 MB) for personal-data detection
pytest -q

# manuals: download them, then collect and verify by checksum
python -m pipelines.b_documents.download --from $HOME\Downloads
python -m pipelines.b_documents.download --verify

# machine data: shallow clone (~0.9 GB) and pin
python -m pipelines.c_machine.download

# knowledge base
python -m spindl.store build
python -m spindl.store info
```

## Phase 0: enterprise data foundation

Before any RAG, every source goes through one ingestion and governance layer, the same way a plant's documents,
APIs and databases would. Block 1 (sources and raw data) and block 2 (identity and governance) are built; the
quality gate and the metadata model follow in block 3.

```
 Documents (PDF, DOCX, XLSX, HTML)   APIs (REST/JSON)   Databases (CSV export, HDF5)
                 \                          |                      /
        source catalog (knowledge/sources.yaml): kind, format, owner, licence, refresh, synthetic
                                            |
        connectors: folder | web (robots.txt, ETag) | rest (paging, cursor) | git_files (pinned)
                                            |
        sync engine: format check by bytes -> new / changed / unchanged / deleted -> audit events
                                            |
        raw / bronze store: content-addressed (SHA-256), write-once, read-only, verifiable
                                            |
        deduplication: exact (same hash) + near-duplicates (MinHash over word 5-grams)
                                            |
        governance: identity + versions | classification + access policy | personal data (Presidio) | retention
                                            |
        silver layer: governed text, personal data redacted, every step traceable (lineage)
```

| # | Capability | How |
|---|---|---|
| 0.1 | Source inventory | 8 sources in one validated catalog; owner, licence and `synthetic` are mandatory |
| 0.2 | Multi-source ingestion | PDF, DOCX, XLSX, HTML, CSV, REST/JSON and HDF5 through four connectors; incremental via file hints, git blob IDs, ETags and `updated_since` cursors |
| 0.3 | Raw / immutable layer | objects named by their SHA-256, written once and made read-only; old versions stay; `verify` re-hashes everything; the 952 MB CNC dataset is registered by reference, not copied |
| 0.4 | Provenance | W3C-PROV-style lineage: every raw object, version and silver text links back to the item, run, connector or detector, and git commit that produced it |
| 0.5 | Document identity + versioning | logical documents separate from content: resolved from the manifest, Office properties, file names, record IDs; versions current / superseded / withdrawn; copies join their document; API record history becomes versions |
| 0.6 | Security classification + access | four levels; source defaults raised by classification stamps and personal data, lowered only by an approved, audited override; 8 roles with attribute-based scope (machines, assets, plants) |
| 0.7 | Personal data | Microsoft Presidio with English and German spaCy models, tuned on the real manuals; tables by header or declared column; values never stored; redacted silver text; GDPR retention plan |
| 0.9 | Deduplication | exact duplicates are stored once by design; near-duplicates (e.g. revision A vs B) are flagged above a similarity of 0.7, never deleted |

Formats are checked from the bytes, not the file name: a video saved as `.pdf` is rejected at the door.
One failing file or page fails that item, not the run; an unreachable source is recorded as `unavailable`.

**Demo sources.** The real sources (manuals, vendor pages, CNC data) don't cover every enterprise format, so
`data/demo/` adds work instructions (DOCX), a spare-parts list (XLSX), a CMMS export (CSV), a shared drive with
copies, and a mock ERP/PLM REST API (`services/mock_erp`). All of it is **synthetic**, says so in every file,
and is marked `synthetic: true` in the catalog.

```powershell
python -m services.mock_erp                         # second terminal: mock ERP on http://127.0.0.1:8070/docs
python -m spindl.ingest sources                     # catalog and reachability
python -m spindl.ingest run --all                   # ingest everything (or --source X, or --due)
python -m spindl.ingest dedup                       # exact and near-duplicates
python -m spindl.ingest status                      # items, volume and last run per source
python -m spindl.ingest history --source erp_plm    # audit trail
python -m spindl.ingest verify                      # re-hash the raw store
```

Try incremental sync: change a work order in the mock ERP (`PATCH /api/v1/work-orders/WO-0003` in its
`/docs` page), run `--source erp_plm` again, and only that record is transferred. Schedule `run --due` with
cron or the Windows Task Scheduler to refresh each source at the interval set in the catalog.

### Governance: who may see what, and why

Policy is code: `knowledge/governance/policy.yaml` (levels, rules, roles), `principals.yaml` (demo users) and
`overrides.yaml` (manual decisions). Every rule has a test, so a policy change that alters access fails CI until
the expected decisions are updated too.

| Role | Sees | Personal data |
|---|---|---|
| Technician | up to internal, **only their machines** | redacted |
| Maintenance planner | up to internal, their plant | redacted |
| Maintenance / reliability engineer | up to **confidential**, their plant | redacted |
| External service partner | public, and internal documents **entirely about their contracted assets** | redacted |
| Data owner | up to internal; **restricted** for the sources they own | full for their sources |
| Data steward | up to confidential, their plant | redacted |
| Privacy officer | up to internal; restricted where personal data is involved | full |
| Platform admin | **metadata only** (runs the platform, does not read it: separation of duties) | none |

Access is decided in one function (`spindl/govern/policy.py`): content access, clearance, scope, personal data,
each with a reason. Phase 1 calls the same function before and after retrieval, so a chunk a user may not see
is never retrieved.

```
python -m spindl.govern matrix
item                                     level          tech-m01-m02  tech-m03  engineer  partner  privacy  admin
work_instructions:WI-003 (rev B)         internal     P redact        -         redact    -        full     meta
engineering_reports:RCA-2025-014         confidential P -             -         redact    -        full     meta
shared_drive:Dienstleister_Kontakte.xlsx restricted   P -             -         -         -        full     meta
erp_plm:assets/M01-CLAMPING              internal       full          -         full      full     full     meta
manuals:BoschRexroth_EN_..._MS2N.pdf     public         full          full      full      full     full     meta
```
(excerpt; P = contains personal data, redact = personal data replaced by `<PERSON>`, `<PHONE_NUMBER>`, ...)

**Personal data, tuned on real documents.** Out of the box, NER found hundreds of "persons" in the servo-motor
manuals (headings, table-of-contents lines) and "credit cards" in motor speed tables. Requiring a context word
next to a name or number (as whole words, also after a name: "Jane Roe, Director"), a name shape, payment
context for cards, and treating vendor hotlines and role mailboxes as organisation contacts brought it to
**14 of 14 findings correct and no false positives on all 1,968 pages** (`SPINDL_REAL_DATA_TESTS=1 pytest -k
real_manuals`, about 40 s). The 14 are the two signatories of a published EU declaration of conformity; the
content rules raised that manual to internal, and an override approved by its data owner returned it to public
(`overrides.yaml`). Medium spaCy models are the default: the small ones missed one of the two signatories.

```powershell
python -m spindl.govern run                          # identity, classification, personal data, silver text
python -m spindl.govern report                       # levels, personal data, versions, copies per source
python -m spindl.govern matrix                       # principals x example items
python -m spindl.govern access --as tech-m03 WI-003 --show   # the decision, its reasons, and what they would see
python -m spindl.govern pii                          # personal-data inventory (masked)
python -m spindl.govern versions                     # documents with several versions or copies
python -m spindl.govern lineage WI-003               # from the version back to the file, run and code version
python -m spindl.govern retention --as-of 2030-01-01 # what is due: delete, or remove personal data
```

Known limits, on purpose for now: access is decided per document, so a technician who may see a
plant-wide maintenance log sees all of its rows (row-level security comes with the SQL agent in Phase 3);
personal-data detection covers English and German (other languages get the pattern checks only).

## Repository layout

```
spindl/                  shared code: paths, manifests, knowledge-base store
spindl/ingest/           Phase 0: source catalog, connectors, sync engine, raw store, deduplication
spindl/govern/           Phase 0: identity + versions, classification, access policy, personal data, retention
spindl/provenance.py     lineage (W3C PROV style) shared by ingestion and governance
services/mock_erp/       mock ERP/PLM REST API serving the synthetic demo records
scripts/                 make_demo_data.py regenerates data/demo/
pipelines/b_documents/   part B: download (checksum-verified), later parse / extract / validate
pipelines/c_machine/     part C: download (pinned commit), run naming, later features
knowledge/               schema.sql, catalog.yaml (semantic layer), registry.yaml (assets), sources.yaml
knowledge/governance/    policy.yaml, principals.yaml (demo users), overrides.yaml (approved decisions)
data/demo/               synthetic demo sources (DOCX, XLSX, CSV, ERP seed), committed
data/manifests/          manuals.yaml, cnc.yaml, cnc.lock.json
tests/                   pytest; CI runs them on every push
```

The **data catalog** (`knowledge/catalog.yaml`) describes every table and column with synonyms in English and
German. The agent searches it before writing SQL; a test makes sure no column is left undocumented.

## Roadmap

| Phase | Content | Done when |
|---|---|---|
| **0. Data foundation** | schema, catalog, registry, verified downloads, CI ✅; block 1: sources, ingestion, raw store, dedup ✅; block 2: provenance, identity and versions, classification and access, personal data ✅; block 3: quality gate, metadata model | every source ingested, governed and quality-checked in CI |
| 1. B core | parsing, technical-data and fault extraction, validation, gold set | precision/recall measured on MS2N, MS2S, HCS01 (DE + EN) |
| 2. B complete | LLM extraction of maintenance rules and safety, review app, all manuals | maintenance plan per asset |
| 3. C core | vibration features, checked SQL, gold questions | execution accuracy measured |
| 4. C complete | self-correction, charts, chat view | refusal and retry rates measured |
| 5. Bridge | combined agent and scenario questions | combined answers with page citations |
| 6. Demo | API, app, public deployment | live links in this README |
