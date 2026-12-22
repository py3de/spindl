"""The metadata model (Phase 0.10): one record per item, built from the catalog, governance, the manifest,
the registry and the content itself, checked against controlled vocabularies (knowledge/metadata.yaml)."""
from __future__ import annotations

import re
from pathlib import PurePosixPath

import yaml

from .. import paths
from ..govern.identity import load_manifest
from ..govern.scope import Registry


def load_model(path=None) -> dict:
    return yaml.safe_load(open(path or paths.KNOWLEDGE / "metadata.yaml", encoding="utf-8"))


class Vocabulary:
    """Canonical values with synonyms; `canonical()` maps any synonym (any case) to its canonical value."""

    def __init__(self, entries: dict[str, list[str]]):
        self.values = set(entries)
        self._map = {}
        for value, synonyms in entries.items():
            for s in [value, *synonyms]:
                self._map[_norm(s)] = value
        alts = sorted(self._map, key=len, reverse=True)
        self._rx = re.compile(r"(?<![\w])(" + "|".join(re.escape(a) for a in alts) + r")(?![\w])")

    def canonical(self, value: str | None) -> str | None:
        return self._map.get(_norm(value)) if value else None

    def mentioned(self, text: str) -> set[str]:
        return {self._map[m] for m in self._rx.findall(_norm(text))}


def _norm(s: str) -> str:
    return re.sub(r"[\s_]+", " ", str(s).lower()).strip()


class MetadataBuilder:
    def __init__(self, db, sources: dict, model: dict | None = None, registry: Registry | None = None,
                 silver_root=None):
        self.db, self.sources = db, sources
        self.model = model or load_model()
        self.registry = registry or Registry()
        self.silver = silver_root or paths.SILVER
        v = self.model["vocabularies"]
        self.doc_types, self.products, self.languages = (Vocabulary(v["doc_types"]), Vocabulary(v["products"]),
                                                         Vocabulary(v["languages"]))
        self.family_of = {p: fam for fam, ps in v["families"].items() for p in ps}
        self.asset_product = {a["asset_id"]: a["product"] for a in
                              yaml.safe_load(open(paths.KNOWLEDGE / "registry.yaml", encoding="utf-8"))["assets"]}
        self.manifest = load_manifest()

    def build(self) -> list[dict]:
        rows = self.db.execute("""
            WITH scan AS (SELECT * FROM content_scans QUALIFY row_number() OVER
                            (PARTITION BY sha256 ORDER BY scanned_at DESC) = 1)
            SELECT g.source_id, g.item_key, g.sha256, g.doc_id, g.version_label, g.version_state, g.level,
                   g.personal_data, g.assets, g.machines, g.plants, g.synthetic, i.media_type, d.title,
                   v.valid_from, s.language, s.pages, d.source_id AS authoritative, l.is_copy, t.path
            FROM item_governance g
            JOIN source_items i USING (source_id, item_key)
            LEFT JOIN documents d ON d.doc_id = g.doc_id
            LEFT JOIN document_versions v ON v.doc_id = g.doc_id AND v.sha256 = g.sha256
            LEFT JOIN document_locations l ON l.source_id = g.source_id AND l.item_key = g.item_key
            LEFT JOIN scan s ON s.sha256 = g.sha256
            LEFT JOIN silver_texts t ON t.raw_sha256 = g.sha256 AND t.scan_key = s.scan_key
            ORDER BY 1, 2""").fetchall()
        records, by_doc = [], {}
        for r in rows:
            rec = self._record(*r)
            records.append(rec)
            if not r[18]:  # the authoritative (non-copy) item defines the document's type and products
                by_doc.setdefault(rec["doc_id"], rec)
        for rec in records:  # copies inherit what their document is
            auth = by_doc.get(rec["doc_id"])
            if auth is not None and auth is not rec:
                for f in ("doc_type", "products", "product_families", "language"):
                    rec[f] = rec[f] or auth[f]
            self._check(rec)
        return records

    def _record(self, source_id, key, sha, doc_id, vlabel, vstate, level, personal, assets, machines, plants,
                synthetic, media, title, valid_from, language, pages, authoritative, is_copy, silver_path) -> dict:
        src = self.sources[source_id]
        man = self.manifest.get(sha) if media == "pdf" else None
        doc_type = (self.doc_types.canonical(man["doc_type"]) if man
                    else self._doc_type(source_id, key, title))
        products = set()
        if man:
            products.add(self.products.canonical(man["product"]) or man["product"])
        products |= {self.products.canonical(self.asset_product[a]) or self.asset_product[a]
                     for a in (assets or []) if a in self.asset_product}
        if src.kind == "documents" and not man:
            # vendor pages link to many products: only their title and URL say which product they are about
            body = "" if source_id == "vendor_pages" else self._silver(silver_path)
            products |= self.products.mentioned(" ".join([title or "", key, body]))
        lang = (man or {}).get("language") or (language if language in ("en", "de") else None)
        return {
            "source_id": source_id, "item_key": key, "doc_id": doc_id, "title": title, "doc_type": doc_type,
            "products": sorted(products), "product_families": sorted({self.family_of[p] for p in products
                                                                      if p in self.family_of}),
            "assets": sorted(assets or []), "machines": sorted(machines or []), "plants": sorted(plants or []),
            "language": self.languages.canonical(lang) if lang else None, "level": level,
            "personal_data": bool(personal), "version_label": vlabel, "version_state": vstate,
            "valid_from": valid_from, "source_kind": src.kind, "owner": src.owner, "synthetic": bool(synthetic),
            "media_type": media, "pages": pages, "sha256": sha,
        }

    def _doc_type(self, source_id: str, key: str, title: str | None) -> str | None:
        if source_id == "erp_plm":
            return {"assets": "erp_asset", "work-orders": "erp_work_order"}.get(PurePosixPath(key).parts[0])
        default = self.model.get("source_doc_types", {}).get(source_id)
        if default:
            return default
        found = self.doc_types.mentioned(f"{title or ''} {PurePosixPath(key).stem}")
        return sorted(found)[0] if len(found) == 1 else None

    def _silver(self, path: str | None, limit: int = 20_000) -> str:
        if not path:
            return ""
        f = self.silver / path
        return f.read_text(encoding="utf-8")[:limit] if f.exists() else ""

    def _check(self, rec: dict) -> None:
        required = self.model["required"][rec["source_kind"]]
        missing = [f for f in required if rec.get(f) in (None, "", [])]
        invalid = []
        if rec["doc_type"] and rec["doc_type"] not in self.doc_types.values:
            invalid.append(f"doc_type={rec['doc_type']}")
        invalid += [f"products={p}" for p in rec["products"] if p not in self.products.values]
        rec["missing"], rec["invalid"] = missing, invalid
        rec["completeness"] = round(1 - len(missing) / len(required), 3)


COLUMNS = ["source_id", "item_key", "doc_id", "title", "doc_type", "products", "product_families", "assets",
           "machines", "plants", "language", "level", "personal_data", "version_label", "version_state",
           "valid_from", "source_kind", "owner", "synthetic", "media_type", "pages", "completeness", "missing",
           "invalid"]
