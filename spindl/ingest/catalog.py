"""The source catalog (knowledge/sources.yaml): load, validate, and decide which sources are due."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path

import yaml

from .. import paths

KINDS = {"documents", "api", "database"}
FORMATS = {"pdf", "html", "docx", "xlsx", "csv", "json", "hdf5"}
CONNECTORS = {"folder", "web", "rest", "git_files"}
REFRESH = {"manual": None, "hourly": timedelta(hours=1), "daily": timedelta(days=1), "weekly": timedelta(weeks=1)}
STORAGE = {"copy", "reference"}
LEVELS = ("public", "internal", "confidential", "restricted")  # ordered, lowest first


@dataclass(frozen=True)
class Source:
    source_id: str
    name: str
    kind: str
    formats: tuple[str, ...]
    connector: str
    owner: str
    licence: str
    synthetic: bool
    refresh: str
    storage: str
    classification: str = "internal"
    retention_days: int | None = None
    personal_data_columns: dict = field(default_factory=dict, hash=False, compare=False)
    config: dict = field(default_factory=dict, hash=False, compare=False)
    notes: str | None = None

    def is_due(self, last_success: datetime | None, now: datetime) -> bool:
        interval = REFRESH[self.refresh]
        if interval is None:
            return False  # manual sources run only when named
        return last_success is None or now - last_success >= interval

    def resolve(self, rel: str) -> Path:
        """Paths in the catalog are relative to the project root unless absolute."""
        p = Path(rel).expanduser()
        return p if p.is_absolute() else paths.ROOT / p


class CatalogError(ValueError):
    pass


def _parse(d: dict) -> Source:
    fmt = d.get("format")
    formats = tuple(fmt) if isinstance(fmt, list) else (fmt,)
    problems = []
    for key in ["source_id", "name", "kind", "format", "connector", "owner", "licence", "refresh", "storage"]:
        if not d.get(key):
            problems.append(f"missing {key}")
    if d.get("kind") not in KINDS:
        problems.append(f"kind must be one of {sorted(KINDS)}")
    if not set(formats) <= FORMATS:
        problems.append(f"format must be in {sorted(FORMATS)}")
    if d.get("connector") not in CONNECTORS:
        problems.append(f"connector must be one of {sorted(CONNECTORS)}")
    if d.get("refresh") not in REFRESH:
        problems.append(f"refresh must be one of {sorted(REFRESH)}")
    if d.get("storage") not in STORAGE:
        problems.append(f"storage must be one of {sorted(STORAGE)}")
    if "synthetic" not in d:
        problems.append("synthetic must be stated explicitly")
    if d.get("classification") not in LEVELS:
        problems.append(f"classification must be one of {list(LEVELS)}")
    if "retention_days" not in d:
        problems.append("retention_days must be stated explicitly (null = while in use)")
    elif d["retention_days"] is not None and (not isinstance(d["retention_days"], int) or d["retention_days"] <= 0):
        problems.append("retention_days must be a positive number of days or null")
    cols = d.get("personal_data_columns") or {}
    if not isinstance(cols, dict):
        problems.append("personal_data_columns must map column name -> entity type")
    if problems:
        raise CatalogError(f"source {d.get('source_id', '?')}: " + "; ".join(problems))
    return Source(source_id=d["source_id"], name=d["name"], kind=d["kind"], formats=formats,
                  connector=d["connector"], owner=d["owner"], licence=d["licence"], synthetic=bool(d["synthetic"]),
                  refresh=d["refresh"], storage=d["storage"], classification=d.get("classification"),
                  retention_days=d.get("retention_days"), personal_data_columns=cols,
                  config=d.get("config") or {}, notes=d.get("notes"))


def load_sources(path: Path | None = None) -> list[Source]:
    data = yaml.safe_load(open(path or paths.SOURCES, encoding="utf-8"))
    sources = [_parse(d) for d in data["sources"]]
    ids = [s.source_id for s in sources]
    dupes = {i for i in ids if ids.count(i) > 1}
    if dupes:
        raise CatalogError(f"duplicate source_id: {sorted(dupes)}")
    return sources
