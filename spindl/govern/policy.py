"""Policy as code: levels, roles, principals, overrides and the access decision (Phase 0.6).

`decide(principal, item)` is the single place where access is decided. The ingestion layer uses it to
explain access today; the retrieval layer of Phase 1 will call the same function before and after search,
so a chunk a user may not see is never retrieved, let alone shown.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

import yaml

from .. import paths

GOVERNANCE = paths.KNOWLEDGE / "governance"
EFFECTS = ("full", "redacted", "metadata_only", "deny")


class PolicyError(ValueError):
    pass


@dataclass(frozen=True)
class Role:
    name: str
    description: str = ""
    content: bool = True
    max_level: str = "public"
    owned_level: str | None = None
    personal_data_level: str | None = None
    scope: str = "none"                 # none | machines | assets | plants
    scope_match: str = "any"            # any | all
    general_documents: bool = True      # may see non-public items that have no scope at all
    personal_data: str = "deny"         # full | redacted | deny


@dataclass(frozen=True)
class Principal:
    id: str
    role: str
    machines: frozenset = frozenset()
    assets: frozenset = frozenset()
    plants: frozenset = frozenset()
    owns: frozenset = frozenset()
    company: str | None = None


@dataclass
class Item:
    """What a decision needs to know about one governed item."""
    source_id: str
    item_key: str
    level: str
    personal_data: bool = False
    machines: frozenset = frozenset()
    assets: frozenset = frozenset()
    plants: frozenset = frozenset()
    version_state: str = "current"
    current_version: str | None = None


@dataclass
class Decision:
    effect: str
    reasons: list[str] = field(default_factory=list)

    @property
    def allowed(self) -> bool:
        return self.effect in ("full", "redacted")


@dataclass
class Override:
    item: str
    level: str
    reason: str
    approved_by: str
    approved_on: date


class Policy:
    def __init__(self, data: dict, principals: list[Principal], overrides: list[Override]):
        self.data = data
        self.version: str = data["policy_version"]
        self.levels: list[str] = list(data["levels"])
        self.rank = {lv: i for i, lv in enumerate(self.levels)}
        self.roles = {name: Role(name=name, **cfg) for name, cfg in data["roles"].items()}
        self.principals = {p.id: p for p in principals}
        self.overrides = overrides
        self._validate()

    # -- loading -------------------------------------------------------------------------------------
    @classmethod
    def load(cls, folder: Path | None = None) -> "Policy":
        folder = folder or GOVERNANCE
        data = yaml.safe_load(open(folder / "policy.yaml", encoding="utf-8"))
        pdata = yaml.safe_load(open(folder / "principals.yaml", encoding="utf-8"))
        odata = yaml.safe_load(open(folder / "overrides.yaml", encoding="utf-8")) or {}
        principals = [Principal(id=p["id"], role=p["role"], machines=frozenset(p.get("machines", [])),
                                assets=frozenset(p.get("assets", [])), plants=frozenset(p.get("plants", [])),
                                owns=frozenset(p.get("owns", [])), company=p.get("company"))
                      for p in pdata["principals"]]
        overrides = [Override(item=o["item"], level=o["level"], reason=o["reason"], approved_by=o["approved_by"],
                              approved_on=o["date"]) for o in (odata.get("overrides") or [])]
        return cls(data, principals, overrides)

    def _validate(self) -> None:
        problems = []
        for r in self.roles.values():
            for lv in (r.max_level, r.owned_level, r.personal_data_level):
                if lv is not None and lv not in self.rank:
                    problems.append(f"role {r.name}: unknown level {lv}")
            if r.scope not in ("none", "machines", "assets", "plants"):
                problems.append(f"role {r.name}: scope {r.scope}")
            if r.scope_match not in ("any", "all"):
                problems.append(f"role {r.name}: scope_match {r.scope_match}")
            if r.personal_data not in ("full", "redacted", "deny"):
                problems.append(f"role {r.name}: personal_data {r.personal_data}")
        for p in self.principals.values():
            if p.role not in self.roles:
                problems.append(f"principal {p.id}: unknown role {p.role}")
        approvers = set(self.data.get("override_approvers", []))
        for o in self.overrides:
            if o.level not in self.rank:
                problems.append(f"override {o.item}: unknown level {o.level}")
            if not o.reason or not str(o.reason).strip():
                problems.append(f"override {o.item}: a reason is required")
            p = self.principals.get(o.approved_by)
            source_id = o.item.split(":", 1)[0]
            if p is None or p.role not in approvers:
                problems.append(f"override {o.item}: {o.approved_by} may not approve overrides")
            elif source_id not in p.owns:
                problems.append(f"override {o.item}: {o.approved_by} does not own source {source_id}")
        if problems:
            raise PolicyError("; ".join(problems))

    # -- helpers -------------------------------------------------------------------------------------
    def higher(self, a: str, b: str) -> str:
        return a if self.rank[a] >= self.rank[b] else b

    def override_for(self, source_id: str, item_key: str) -> Override | None:
        key = f"{source_id}:{item_key}"
        return next((o for o in self.overrides if o.item == key), None)

    # -- the decision --------------------------------------------------------------------------------
    def decide(self, principal: Principal | str, item: Item) -> Decision:
        p = self.principals[principal] if isinstance(principal, str) else principal
        role = self.roles[p.role]
        owner = item.source_id in p.owns
        d = Decision("deny")

        # 1. operators run the platform but do not read its content
        if not role.content:
            d.effect = "metadata_only"
            d.reasons.append(f"role {role.name} has no content access (separation of duties)")
            return d

        # 2. clearance
        allowed = role.max_level
        if owner and role.owned_level:
            allowed = self.higher(allowed, role.owned_level)
            d.reasons.append(f"owns source {item.source_id}: cleared up to {allowed}")
        if item.personal_data and role.personal_data_level:
            allowed = self.higher(allowed, role.personal_data_level)
        if self.rank[item.level] > self.rank[allowed]:
            d.reasons.append(f"level {item.level} is above the clearance of {role.name} ({allowed})")
            return d
        d.reasons.append(f"level {item.level} within clearance {allowed}")

        # 3. scope (public items are open to every role with content access)
        if item.level != "public" and role.scope != "none":
            have = {"machines": p.machines, "assets": p.assets, "plants": p.plants}[role.scope]
            need = {"machines": item.machines, "assets": item.assets, "plants": item.plants}[role.scope]
            if not need:
                if not role.general_documents:
                    d.reasons.append(f"item has no {role.scope} reference; {role.name} sees only scoped documents")
                    return d
                d.reasons.append(f"general document (no {role.scope} reference)")
            elif role.scope_match == "all" and not need <= have:
                d.reasons.append(f"item covers {role.scope} {sorted(need - have)} outside the scope of {p.id}")
                return d
            elif role.scope_match == "any" and not need & have:
                d.reasons.append(f"item concerns {role.scope} {sorted(need)}, {p.id} is scoped to {sorted(have)}")
                return d
            else:
                d.reasons.append(f"{role.scope} in scope: {sorted(need & have)}")

        # 4. personal data
        d.effect = "full"
        if item.personal_data:
            mode = "full" if owner else role.personal_data
            if mode == "deny":
                d.effect = "deny"
                d.reasons.append(f"contains personal data; {role.name} may not see it")
                return d
            d.effect = mode
            d.reasons.append("contains personal data: " + ("shown in full" if mode == "full" else "redacted"))
        if item.version_state != "current":
            d.reasons.append(f"version is {item.version_state}; current is {item.current_version or 'none'}")
        return d
