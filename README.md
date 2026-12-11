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

## Repository layout

```
spindl/                  shared code: paths, manifests, knowledge-base store
pipelines/b_documents/   part B: download (checksum-verified), later parse / extract / validate
pipelines/c_machine/     part C: download (pinned commit), run naming, later features
knowledge/               schema.sql, catalog.yaml (semantic layer), registry.yaml (assets)
data/manifests/          manuals.yaml, cnc.yaml, cnc.lock.json
tests/                   pytest; CI runs them on every push
```

The **data catalog** (`knowledge/catalog.yaml`) describes every table and column with synonyms in English and
German. The agent searches it before writing SQL; a test makes sure no column is left undocumented.

## Roadmap

| Phase | Content | Done when |
|---|---|---|
| **0. Foundation** ✅ | schema, catalog, registry, verified downloads, CI | knowledge base builds in CI |
| 1. B core | parsing, technical-data and fault extraction, validation, gold set | precision/recall measured on MS2N, MS2S, HCS01 (DE + EN) |
| 2. B complete | LLM extraction of maintenance rules and safety, review app, all manuals | maintenance plan per asset |
| 3. C core | vibration features, checked SQL, gold questions | execution accuracy measured |
| 4. C complete | self-correction, charts, chat view | refusal and retry rates measured |
| 5. Bridge | combined agent and scenario questions | combined answers with page citations |
| 6. Demo | API, app, public deployment | live links in this README |
