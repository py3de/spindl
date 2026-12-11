"""Manifests describe the source data: which files, where they come from, and their checksums."""
from __future__ import annotations

import hashlib
from dataclasses import dataclass
from pathlib import Path

import yaml

from . import paths


def sha256_file(path: Path, chunk: int = 1 << 20) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while block := f.read(chunk):
            h.update(block)
    return h.hexdigest()


@dataclass(frozen=True)
class Manual:
    doc_id: str
    title: str
    publisher: str
    family: str
    product: str
    doc_type: str
    language: str
    edition: str | None
    pages: int
    file: str
    sha256: str
    source: str
    twin_doc_id: str | None = None

    @property
    def path(self) -> Path:
        return paths.RAW_MANUALS / self.file


def load_manuals(path: Path | None = None) -> list[Manual]:
    data = yaml.safe_load(open(path or paths.MANIFESTS / "manuals.yaml", encoding="utf-8"))
    return [Manual(**d) for d in data["documents"]]


def load_cnc(path: Path | None = None) -> dict:
    return yaml.safe_load(open(path or paths.MANIFESTS / "cnc.yaml", encoding="utf-8"))


def check_manuals(manuals: list[Manual]) -> dict[str, list[str]]:
    """Group manuals by state: ok (present, checksum matches), missing, mismatch."""
    out: dict[str, list[str]] = {"ok": [], "missing": [], "mismatch": []}
    for m in manuals:
        if not m.path.exists():
            out["missing"].append(m.file)
        elif sha256_file(m.path) != m.sha256:
            out["mismatch"].append(m.file)
        else:
            out["ok"].append(m.file)
    return out
