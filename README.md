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
pip install -r requirements-dev.txt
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

Before any RAG, every source goes through one ingestion layer, the same way a plant's documents, APIs and
databases would. Block 1 (sources and raw data) is built; governance, versioning, quality gate and the
metadata model follow in blocks 2 and 3.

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
```

| # | Capability | How |
|---|---|---|
| 0.1 | Source inventory | 8 sources in one validated catalog; owner, licence and `synthetic` are mandatory |
| 0.2 | Multi-source ingestion | PDF, DOCX, XLSX, HTML, CSV, REST/JSON and HDF5 through four connectors; incremental via file hints, git blob IDs, ETags and `updated_since` cursors |
| 0.3 | Raw / immutable layer | objects named by their SHA-256, written once and made read-only; old versions stay; `verify` re-hashes everything; the 952 MB CNC dataset is registered by reference, not copied |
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

## Repository layout

```
spindl/                  shared code: paths, manifests, knowledge-base store
spindl/ingest/           Phase 0: source catalog, connectors, sync engine, raw store, deduplication
services/mock_erp/       mock ERP/PLM REST API serving the synthetic demo records
scripts/                 make_demo_data.py regenerates data/demo/
pipelines/b_documents/   part B: download (checksum-verified), later parse / extract / validate
pipelines/c_machine/     part C: download (pinned commit), run naming, later features
knowledge/               schema.sql, catalog.yaml (semantic layer), registry.yaml (assets), sources.yaml
data/demo/               synthetic demo sources (DOCX, XLSX, CSV, ERP seed), committed
data/manifests/          manuals.yaml, cnc.yaml, cnc.lock.json
tests/                   pytest; CI runs them on every push
```

The **data catalog** (`knowledge/catalog.yaml`) describes every table and column with synonyms in English and
German. The agent searches it before writing SQL; a test makes sure no column is left undocumented.

## Roadmap

| Phase | Content | Done when |
|---|---|---|
| **0. Data foundation** | schema, catalog, registry, verified downloads, CI ✅; block 1: sources, ingestion, raw store, dedup ✅; block 2: provenance, versioning, classification, PII; block 3: quality gate, metadata model | every source ingested, governed and quality-checked in CI |
| 1. B core | parsing, technical-data and fault extraction, validation, gold set | precision/recall measured on MS2N, MS2S, HCS01 (DE + EN) |
| 2. B complete | LLM extraction of maintenance rules and safety, review app, all manuals | maintenance plan per asset |
| 3. C core | vibration features, checked SQL, gold questions | execution accuracy measured |
| 4. C complete | self-correction, charts, chat view | refusal and retry rates measured |
| 5. Bridge | combined agent and scenario questions | combined answers with page citations |
| 6. Demo | API, app, public deployment | live links in this README |
