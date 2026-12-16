"""All file locations in one place. SPINDL_HOME overrides the project root (used by tests)."""
from __future__ import annotations

import os
from pathlib import Path

ROOT = Path(os.getenv("SPINDL_HOME", Path(__file__).resolve().parent.parent))
DATA = ROOT / "data"
RAW = DATA / "raw"
RAW_MANUALS = RAW / "manuals"
RAW_CNC = RAW / "cnc"
INTERIM = DATA / "interim"
MANIFESTS = DATA / "manifests"
KNOWLEDGE = ROOT / "knowledge"
SCHEMA = KNOWLEDGE / "schema.sql"
REGISTRY = KNOWLEDGE / "registry.yaml"
CATALOG = KNOWLEDGE / "catalog.yaml"
DB = Path(os.getenv("SPINDL_DB", KNOWLEDGE / "spindl.duckdb"))
SOURCES = KNOWLEDGE / "sources.yaml"
DEMO = DATA / "demo"
# Raw / bronze layer: immutable, content-addressed objects plus their catalog (never committed)
BRONZE = Path(os.getenv("SPINDL_BRONZE", DATA / "bronze"))
BRONZE_OBJECTS = BRONZE / "objects"
BRONZE_DB = BRONZE / "catalog.duckdb"
# Silver layer: governed text (extracted, personal data redacted), what Phase 1 chunks and embeds
SILVER = Path(os.getenv("SPINDL_SILVER", DATA / "silver"))
