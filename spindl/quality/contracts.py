"""Data contracts for structured sources: the schema the SQL agent of Part C relies on (knowledge/quality.yaml).

A contract states columns or fields, whether they are required, their type, pattern, allowed values, and
references into the asset registry. CSV exports, ERP records and HDF5 recordings are checked against it;
violations fail the item, and the result is cached per object and contract version.
"""
from __future__ import annotations

import hashlib
import json
import re
from datetime import date, datetime
from pathlib import Path, PurePosixPath

from ..ingest.text import extract_tables

MAX_DETAILS = 20


def contract_fp(contract: dict, registry_ids: set) -> str:
    blob = json.dumps(contract, sort_keys=True) + "|" + ",".join(sorted(registry_ids))
    return hashlib.sha256(blob.encode()).hexdigest()[:16]


def _type_ok(kind: str, v: str) -> bool:
    try:
        if kind == "date":
            date.fromisoformat(v)
        elif kind == "timestamp":
            datetime.fromisoformat(v.replace("Z", "+00:00"))
        elif kind == "integer":
            int(v)
        return True
    except (ValueError, TypeError):
        return False


class FieldRules:
    def __init__(self, rules: dict[str, dict], registry):
        self.rules, self.registry = rules, registry
        self.patterns = {c: re.compile(r["pattern"]) for c, r in rules.items() if "pattern" in r}

    def check(self, rec: dict, where: str, problems: list, seen: dict) -> None:
        for col, rule in self.rules.items():
            v = rec.get(col)
            v = "" if v is None else str(v).strip()
            if not v:
                if rule.get("required"):
                    problems.append(f"{where}: {col} is missing")
                continue
            if "type" in rule and not _type_ok(rule["type"], v):
                problems.append(f"{where}: {col}={v!r} is not a {rule['type']}")
            elif rule.get("type") == "integer" and "min" in rule and int(v) < rule["min"]:
                problems.append(f"{where}: {col}={v} is below {rule['min']}")
            if col in self.patterns and not self.patterns[col].match(v):
                problems.append(f"{where}: {col}={v!r} does not match {rule['pattern']}")
            if "allowed" in rule and v not in rule["allowed"]:
                problems.append(f"{where}: {col}={v!r} is not one of {rule['allowed']}")
            if rule.get("registry") == "assets" and v not in self.registry.asset_machine:
                problems.append(f"{where}: {col}={v!r} is not an asset in the registry")
            if rule.get("registry") == "machines" and v not in self.registry.machine_plant:
                problems.append(f"{where}: {col}={v!r} is not a machine in the registry")
            if "belongs_to" in rule and v in self.registry.asset_machine:
                owner = str(rec.get(rule["belongs_to"]) or "")
                if owner and self.registry.asset_machine[v] != owner:
                    problems.append(f"{where}: {col}={v} belongs to {self.registry.asset_machine[v]}, not {owner}")
            if rule.get("unique"):
                if v in seen.setdefault(col, set()):
                    problems.append(f"{where}: {col}={v!r} is not unique")
                seen[col].add(v)


def check_csv(data: bytes, contract: dict, registry) -> tuple[bool, list[str], dict]:
    rows = extract_tables(data, "csv")[0]
    cols = contract["columns"]
    header_at = next((i for i, r in enumerate(rows) if set(cols) <= set(r)), None)
    if header_at is None:
        header = next((r for r in rows if len(r) > 1), [])
        return True, [f"missing columns: {sorted(set(cols) - set(header))}"], {}
    header = rows[header_at]
    problems, seen, rules = [], {}, FieldRules(cols, registry)
    for n, row in enumerate(rows[header_at + 1:], start=header_at + 2):
        if not any(c.strip() for c in row):
            continue
        rules.check(dict(zip(header, row)), f"row {n}", problems, seen)
    return True, problems, {"rows": len(rows) - header_at - 1}


def check_json(data: bytes, key: str, contract: dict, registry) -> tuple[bool, list[str], dict]:
    collection = PurePosixPath(key).parts[0]
    rules = contract["collections"].get(collection)
    if rules is None:
        return True, [f"no contract for collection {collection!r}"], {}
    try:
        rec = json.loads(data)
    except ValueError as e:
        return False, [f"not valid JSON: {e}"], {}
    problems: list[str] = []
    FieldRules(rules, registry).check(rec, key, problems, {})
    return True, problems, {}


def check_hdf5(path: Path, contract: dict) -> tuple[bool, list[str], dict]:
    import h5py
    try:
        with h5py.File(path, "r") as h:
            name = contract["dataset"]
            if name not in h:
                return True, [f"dataset {name!r} missing (has {sorted(h.keys())})"], {}
            d = h[name]
            facts = {"dtype": str(d.dtype), "rows": int(d.shape[0]) if d.ndim else 0}
            problems = []
            if d.ndim != contract["ndim"]:
                problems.append(f"{name} has {d.ndim} dimensions, expected {contract['ndim']}")
            elif d.shape[1] != contract["columns"]:
                problems.append(f"{name} has {d.shape[1]} columns, expected {contract['columns']}")
            if d.dtype.kind not in contract["dtype_kinds"]:
                problems.append(f"{name} has type {d.dtype}, expected numeric")
            if d.ndim and d.shape[0] < contract["min_rows"]:
                problems.append(f"{name} has {d.shape[0]} rows, expected at least {contract['min_rows']}")
            return True, problems, facts
    except (OSError, KeyError) as e:
        return False, [f"unreadable: {e}"[:200]], {}
