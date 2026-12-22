"""The data quality gate (Phase 0.8): measure every item, quarantine what fails, rate every source.

Item checks: parsing, OCR (needed / confidence), text completeness, garbled characters, metadata
completeness, duplicates, language, version, data contract. The worst check decides the item: fail means
quarantine. Passing items are routed to their consumer: documents to RAG (Phase 1), records and recordings
to the SQL agent (Phase 3), superseded versions to the archive.

Source rates (the eight metrics): parsing success, OCR confidence, text completeness, metadata completeness,
duplicate rate, corrupted-file rate, language match, version validity. A rate beyond its fail threshold fails
the source, and the gate (`run` exits 1), which fails CI.
"""
from __future__ import annotations

import json
import uuid
from collections import defaultdict
from pathlib import Path

import yaml

from .. import paths
from ..govern.scope import Registry
from ..ingest.bronze import RawStore, utcnow
from ..ingest.text import TEXT_TYPES
from ..provenance import record_activity
from .contracts import check_csv, check_hdf5, check_json, contract_fp
from .metadata import COLUMNS, MetadataBuilder, load_model

SCHEMA = Path(__file__).with_name("schema.sql")
ORDER = {"pass": 0, "warn": 1, "fail": 2}
METRICS = ["parsing_success_rate", "ocr_confidence", "text_completeness", "metadata_completeness",
           "duplicate_rate", "corrupted_rate", "language_match_rate", "version_validity_rate"]


def load_config(path=None) -> dict:
    return yaml.safe_load(open(path or paths.KNOWLEDGE / "quality.yaml", encoding="utf-8"))


def rate(value, rule: dict) -> str:
    """pass / warn / fail for a value against {warn_below, fail_below} or {warn_above, fail_above}."""
    if value is None:
        return "pass"
    if "fail_below" in rule and value < rule["fail_below"]:
        return "fail"
    if "fail_above" in rule and value > rule["fail_above"]:
        return "fail"
    if "warn_below" in rule and value < rule["warn_below"]:
        return "warn"
    if "warn_above" in rule and value > rule["warn_above"]:
        return "warn"
    return "pass"


class QualityGate:
    def __init__(self, store: RawStore, sources: list, config: dict | None = None, model: dict | None = None,
                 registry: Registry | None = None, silver_root=None):
        self.store, self.db = store, store.db
        self.sources = {s.source_id: s for s in sources}
        self.cfg = config or load_config()
        self.registry = registry or Registry()
        self.meta = MetadataBuilder(self.db, self.sources, model or load_model(), self.registry, silver_root)
        self.db.execute(SCHEMA.read_text(encoding="utf-8"))

    # ------------------------------------------------------------------------------------------------
    def run(self) -> dict:
        act = f"quality-{utcnow():%Y%m%dT%H%M%S}-{uuid.uuid4().hex[:6]}"
        started = utcnow()
        records = self.meta.build()
        self._write("item_metadata", COLUMNS, [[r[c] for c in COLUMNS] for r in records], replace_all=True)
        facts = self._facts()
        results, gate = [], []
        per_source = defaultdict(list)
        for rec in records:
            checks = self._item_checks(rec, facts.get((rec["source_id"], rec["item_key"]), {}))
            status = max((c[2] for c in checks), key=ORDER.get, default="pass")
            reasons = [f"{c[0]}: {c[3]}" for c in checks if c[2] != "pass"]
            route = self._route(rec, status)
            if route == "archive":
                reasons.append("version: superseded, kept for traceability only")
            results += [[rec["source_id"], rec["item_key"], *c] for c in checks]
            gate.append([rec["source_id"], rec["item_key"], status, route, reasons, act])
            per_source[rec["source_id"]].append((rec, {c[0]: c for c in checks}))
        self._write("quality_results", ["source_id", "item_key", "check_name", "value", "status", "detail"],
                    results, replace_all=True)
        self._write("quality_gate", ["source_id", "item_key", "status", "route", "reasons", "activity_id"], gate,
                    replace_all=True)
        summary = self._rate_sources(per_source, act)
        failed = sorted(s for s, m in summary.items() if m["status"] == "fail")
        routes = defaultdict(int)
        for g in gate:
            routes[g[3]] += 1
        record_activity(self.db, act, "quality", f"quality gate {self.cfg['version']}, metadata model "
                        f"{self.meta.model['version']}", started, utcnow(),
                        summary=f"{len(gate)} items; routes {dict(routes)}; failed sources {failed or 'none'}")
        return {"activity": act, "items": len(gate), "routes": dict(routes), "sources": summary, "failed": failed}

    # -- inputs --------------------------------------------------------------------------------------
    def _facts(self) -> dict:
        """Per item: the latest content scan, duplicate flags and contract results."""
        out = defaultdict(dict)
        for row in self.db.execute("""
                WITH scan AS (SELECT * FROM content_scans QUALIFY row_number() OVER
                                (PARTITION BY sha256 ORDER BY scanned_at DESC) = 1)
                SELECT g.source_id, g.item_key, s.parse_error, s.pages, s.blank_pages, s.low_text_pages,
                       s.ocr_needed_pages, s.ocr_pages, s.ocr_confidence, s.garbled_ratio, s.language,
                       s.sha256 IS NOT NULL AS scanned
                FROM item_governance g LEFT JOIN scan s ON s.sha256 = g.sha256""").fetchall():
            out[(row[0], row[1])].update(zip(["parse_error", "pages", "blank", "low_text", "ocr_needed", "ocr_pages",
                                              "ocr_confidence", "garbled", "detected_language", "scanned"], row[2:]))
        for s, k, doc, src in self.db.execute("""SELECT l.source_id, l.item_key, l.doc_id, d.source_id
                                                 FROM document_locations l JOIN documents d USING (doc_id)
                                                 WHERE l.is_copy AND l.status = 'active'""").fetchall():
            out[(s, k)]["duplicate"] = f"copy of {doc} (authoritative in {src})"
        for a_items, b_items in self.db.execute("""
                SELECT (SELECT list(source_id || ':' || item_key) FROM item_governance WHERE sha256 = n.sha256_a),
                       (SELECT list(source_id || ':' || item_key) FROM item_governance WHERE sha256 = n.sha256_b)
                FROM near_duplicates n""").fetchall():
            for mine, other in ((a_items or [], b_items or []), (b_items or [], a_items or [])):
                for ref in mine:
                    s, k = ref.split(":", 1)
                    doc_a = self.db.execute("SELECT doc_id FROM item_governance WHERE source_id = ? AND item_key = ?",
                                            [s, k]).fetchone()
                    others = [o for o in other if self.db.execute(
                        "SELECT doc_id FROM item_governance WHERE source_id || ':' || item_key = ?",
                        [o]).fetchone() != doc_a]
                    if others:  # near-duplicates of the same document are its versions, not duplicates
                        out[(s, k)].setdefault("duplicate", f"near-duplicate of {others[0]}")
        self._contracts(out)
        return out

    def _contracts(self, out: dict) -> None:
        contracts = self.cfg.get("contracts", {})
        ids = set(self.registry.asset_machine) | set(self.registry.machine_plant)
        for source_id, contract in contracts.items():
            src = self.sources.get(source_id)
            if src is None:
                continue
            fp = contract_fp(contract, ids)
            items = self.db.execute("SELECT g.item_key, g.sha256, i.media_type FROM item_governance g JOIN "
                                    "source_items i USING (source_id, item_key) WHERE g.source_id = ?",
                                    [source_id]).fetchall()
            for key, sha, media in items:
                row = self.db.execute("SELECT readable, violations, details FROM contract_checks WHERE sha256 = ? "
                                      "AND contract_fp = ?", [sha, fp]).fetchone()
                if row is None:
                    if contract["format"] == "csv":
                        readable, problems, facts = check_csv(self.store.read(sha), contract, self.registry)
                    elif contract["format"] == "json":
                        readable, problems, facts = check_json(self.store.read(sha), key, contract, self.registry)
                    else:
                        local = src.resolve(src.config["path"]) / key
                        if not local.exists():
                            readable, problems, facts = False, [f"file not found at {local}"], {}
                        else:
                            readable, problems, facts = check_hdf5(local, contract)
                    details = json.dumps({"problems": problems[:20], **facts})
                    self.db.execute("INSERT OR REPLACE INTO contract_checks VALUES (?,?,?,?,?,?)",
                                    [sha, fp, readable, len(problems), details, utcnow()])
                    row = (readable, len(problems), details)
                out[(source_id, key)]["contract"] = (bool(row[0]), row[1], json.loads(row[2]))

    # -- item checks ---------------------------------------------------------------------------------
    def _item_checks(self, rec: dict, f: dict) -> list[tuple]:
        """(check, value, status, detail) per check that applies to this item."""
        t = self.cfg["item"]
        c = []
        if rec["media_type"] in TEXT_TYPES:
            if not f.get("scanned"):
                c.append(("parsing", 0.0, "fail", "not scanned yet: run `python -m spindl.govern run`"))
            elif f.get("parse_error"):
                c.append(("parsing", 0.0, "fail", f"unreadable ({f['parse_error']})"))
            else:
                c.append(("parsing", 1.0, "pass", f"{f.get('pages') or 0} pages"))
                if f.get("ocr_needed"):
                    c.append(("ocr", 0.0, t["needs_ocr"],
                              f"{f['ocr_needed']} scanned pages and no OCR engine (install Tesseract)"))
                if f.get("ocr_pages"):
                    conf = f["ocr_confidence"]
                    c.append(("ocr_confidence", conf, rate(conf, t["ocr_confidence"]),
                              f"{f['ocr_pages']} pages read by OCR, mean word confidence {conf:.2f}"))
                usable_of = (f.get("pages") or 0) - (f.get("blank") or 0)
                if usable_of > 0:
                    complete = round((usable_of - (f.get("low_text") or 0)) / usable_of, 3)
                    c.append(("text_completeness", complete, rate(complete, t["text_completeness"]),
                              f"{usable_of - (f.get('low_text') or 0)} of {usable_of} non-blank pages with text"))
                g = f.get("garbled") or 0.0
                c.append(("garbled_ratio", g, rate(g, t["garbled_ratio"]), f"{g:.4f} of characters unreadable"))
        if "contract" in f:
            readable, n, details = f["contract"]
            c.append(("parsing", 1.0, "pass", "readable") if readable
                     else ("parsing", 0.0, "fail", "; ".join(details["problems"])[:300]))
            facts = {k: v for k, v in details.items() if k != "problems"}
            c.append(("contract", float(n), "fail" if n else "pass",
                      (f"{n} violations: " + "; ".join(details["problems"][:3])) if n
                      else "meets its data contract" + (f" ({facts})" if facts else "")))
        comp = rec["completeness"]
        detail = "all required fields filled" if not rec["missing"] else f"missing {', '.join(rec['missing'])}"
        if rec["invalid"]:
            detail += f"; outside vocabulary: {', '.join(rec['invalid'])}"
        c.append(("metadata_completeness", comp, "warn" if rec["invalid"] and rate(comp, t["metadata_completeness"])
                  == "pass" else rate(comp, t["metadata_completeness"]), detail))
        if f.get("duplicate"):
            c.append(("duplicate", 1.0, "warn", f["duplicate"]))
        declared = (self.meta.manifest.get(rec["sha256"]) or {}).get("language")
        detected = f.get("detected_language")
        if declared and detected and declared != "multi":
            ok = declared == detected
            c.append(("language", 1.0 if ok else 0.0, "pass" if ok else "warn",
                      f"declared {declared}, detected {detected}"))
        if rec["version_state"] not in ("current", "superseded"):
            c.append(("version", 0.0, "fail", f"version state {rec['version_state']}"))
        return c

    @staticmethod
    def _route(rec: dict, status: str) -> str:
        if status == "fail":
            return "quarantine"
        if rec["version_state"] != "current":
            return "archive"
        return "rag" if rec["source_kind"] == "documents" else "sql"

    # -- source rates --------------------------------------------------------------------------------
    def _rate_sources(self, per_source: dict, act: str) -> dict:
        rejected = dict(self.db.execute("SELECT source_id, count(*) FROM source_items WHERE status = 'rejected' "
                                        "GROUP BY 1").fetchall())
        valid_docs = dict(self.db.execute("""
            SELECT d.source_id, avg(CASE WHEN (SELECT count(*) FROM document_versions v
                                              WHERE v.doc_id = d.doc_id AND v.state = 'current') = 1
                                         THEN 1.0 ELSE 0.0 END)
            FROM documents d GROUP BY 1""").fetchall())
        summary, rows, now = {}, [], utcnow()
        sources = sorted(set(per_source) | set(rejected))
        for sid in sources:
            items = per_source.get(sid, [])
            n = len(items) + rejected.get(sid, 0)
            parse_fail = sum(1 for _r, ch in items if ch.get("parsing", (0, 0, "pass"))[2] == "fail")
            parsed = [ch for _r, ch in items if "parsing" in ch]
            ocr = [ch["ocr_confidence"][1] for _r, ch in items if "ocr_confidence" in ch]
            text = [ch["text_completeness"][1] for _r, ch in items if "text_completeness" in ch]
            lang = [ch["language"][1] for _r, ch in items if "language" in ch]
            values = {
                "parsing_success_rate": (round(1 - (parse_fail + rejected.get(sid, 0)) / n, 3)
                                         if parsed or rejected.get(sid) else None),
                "ocr_confidence": round(sum(ocr) / len(ocr), 3) if ocr else None,
                "text_completeness": round(sum(text) / len(text), 3) if text else None,
                "metadata_completeness": round(sum(r["completeness"] for r, _ in items) / len(items), 3)
                if items else None,
                "duplicate_rate": round(sum(1 for _r, ch in items if "duplicate" in ch) / len(items), 3)
                if items else None,
                "corrupted_rate": round((parse_fail + rejected.get(sid, 0)) / n, 3) if n else None,
                "language_match_rate": round(sum(lang) / len(lang), 3) if lang else None,
                "version_validity_rate": round(valid_docs[sid], 3) if sid in valid_docs else None,
            }
            rules = {**self.cfg["source"]["defaults"]}
            for metric, rule in (self.cfg["source"].get("overrides", {}).get(sid) or {}).items():
                rules[metric] = rule
            statuses = {m: rate(values[m], rules[m]) for m in METRICS}
            summary[sid] = {"values": values, "statuses": statuses,
                            "status": max(statuses.values(), key=ORDER.get)}
            rows += [[act, sid, m, values[m], statuses[m], now] for m in METRICS]
        self._write("quality_sources", ["activity_id", "source_id", "metric", "value", "status", "measured_at"], rows)
        return summary

    # -- writing -------------------------------------------------------------------------------------
    def _write(self, table: str, cols: list[str], rows: list[list], replace_all: bool = False) -> None:
        if replace_all:
            self.db.execute(f"DELETE FROM {table}")
        for i in range(0, len(rows), 500):
            chunk = rows[i:i + 500]
            ph = "(" + ",".join("?" * len(cols)) + ")"
            self.db.execute(f"INSERT INTO {table} ({', '.join(cols)}) VALUES " + ",".join([ph] * len(chunk)),
                            [v for r in chunk for v in r])
