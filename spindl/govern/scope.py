"""Which machines, assets and plants an item concerns: the attributes that attribute-based access uses.

Evidence, strongest first: the asset registry (which manual belongs to which asset), structured fields
(an ERP record's asset_id, a CNC run's machine folder), then asset and machine IDs mentioned in the text.
Vendor manuals are scoped by the registry only, so a stray "M02" in a thread table cannot widen access.
"""
from __future__ import annotations

import json
import re
from collections import defaultdict
from pathlib import PurePosixPath

import yaml

from .. import paths


class Registry:
    def __init__(self, path=None):
        data = yaml.safe_load(open(path or paths.KNOWLEDGE / "registry.yaml", encoding="utf-8"))
        self.machine_plant = {m["machine_id"]: m.get("plant") for m in data["machines"]}
        self.asset_machine = {a["asset_id"]: a["machine_id"] for a in data["assets"]}
        self.doc_assets: dict[str, set] = defaultdict(set)
        for a in data["assets"]:
            for d in a.get("doc_ids", []):
                self.doc_assets[d].add(a["asset_id"])
        alt = lambda ids: "|".join(re.escape(i) for i in sorted(ids, key=len, reverse=True))  # noqa: E731
        self._assets = re.compile(rf"(?<![\w-])({alt(self.asset_machine)})(?![\w-])")
        self._machines = re.compile(rf"(?<![\w-])({alt(self.machine_plant)})(?![\w])")

    def mentioned(self, text: str) -> tuple[set, set]:
        assets = set(self._assets.findall(text))
        machines = set(self._machines.findall(text))
        return machines, assets

    def scope(self, *, source_id: str, item_key: str, media: str, doc_id: str, content: bytes | None,
              text_machines=(), text_assets=()) -> tuple[frozenset, frozenset, frozenset]:
        machines, assets = set(), set()
        if doc_id in self.doc_assets:
            assets |= self.doc_assets[doc_id]
        elif media == "hdf5":
            first = PurePosixPath(item_key).parts
            machines |= {p for p in first if p in self.machine_plant}
        elif media == "json" and content:
            rec = json.loads(content)
            for field in ("asset_id",):
                if rec.get(field) in self.asset_machine:
                    assets.add(rec[field])
            if rec.get("id") in self.asset_machine:
                assets.add(rec["id"])
            if rec.get("machine_id") in self.machine_plant:
                machines.add(rec["machine_id"])
        elif source_id not in ("manuals", "vendor_pages"):
            machines |= set(text_machines)
            assets |= set(text_assets)
        machines |= {self.asset_machine[a] for a in assets}
        plants = {self.machine_plant[m] for m in machines if self.machine_plant.get(m)}
        return frozenset(machines), frozenset(assets), frozenset(plants)
