"""Pre-filtered retrieval candidates: the first step of every Phase 1 search.

Before any vector or keyword search, the candidate set is narrowed by metadata (product, document type,
language, machine, asset), by the quality gate (only items routed to RAG: passed, current version) and by
the access policy (only what this principal may see, with personal data redacted where the policy says so).
Searching only within that set is faster, more precise, and cannot leak what the user may not see.
"""
from __future__ import annotations

from dataclasses import dataclass

from ..govern.policy import Policy
from ..govern.run import load_item


@dataclass
class Candidate:
    source_id: str
    item_key: str
    title: str
    doc_type: str
    products: list
    language: str
    effect: str           # full | redacted


FILTERS = {"product": "products", "doc_type": "doc_type", "language": "language", "machine": "machines",
           "asset": "assets", "family": "product_families", "source": "source_id"}


def candidates(db, policy: Policy, principal: str, route: str = "rag", **filters) -> tuple[list[Candidate], dict]:
    """Items matching the filters, routed to `route` by the quality gate, that `principal` may see.
    Returns the candidates and a count of what was filtered out at each step (for explaining results)."""
    where, params = ["q.route = ?"], [route]
    for name, value in filters.items():
        if value in (None, ""):
            continue
        col = FILTERS[name]
        if col in ("products", "machines", "assets", "product_families"):
            where.append(f"list_contains(m.{col}, ?)")
        else:
            where.append(f"m.{col} = ?")
        params.append(value)
    total = db.execute("SELECT count(*) FROM item_metadata").fetchone()[0]
    rows = db.execute(f"""SELECT m.source_id, m.item_key, m.title, m.doc_type, m.products, m.language
                          FROM item_metadata m JOIN quality_gate q USING (source_id, item_key)
                          WHERE {' AND '.join(where)} ORDER BY m.source_id, m.item_key""", params).fetchall()
    out, denied = [], 0
    for s, k, title, doc_type, products, language in rows:
        d = policy.decide(principal, load_item(db, s, k))
        if d.allowed:
            out.append(Candidate(s, k, title or k, doc_type, list(products or []), language, d.effect))
        else:
            denied += 1
    return out, {"items": total, "after_filters_and_gate": len(rows), "denied_by_policy": denied,
                 "candidates": len(out)}
