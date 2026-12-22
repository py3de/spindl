"""The governance run: identity and versions, content scans, classification, retention, silver text, lineage.

Derived state (documents, versions, classifications) is rebuilt on every run from the raw layer and the
policy, so a policy change takes effect everywhere at once. Reading content is the expensive part and is
cached per object and scan configuration: a second run only reads what is new.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import tempfile
import uuid
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path

from .. import paths
from ..ingest.bronze import RawStore, utcnow
from ..ingest.catalog import Source
from ..ingest.text import TEXT_TYPES, extract_document, extract_tables
from ..ocr import Ocr, OcrPage
from ..provenance import link, record_activity
from .identity import Identity, as_copy, label_key, load_manifest, resolve
from .pii import Detector, Finding, mask, redact, value_hash
from .policy import Item, Policy
from .scope import Registry

SCHEMA = Path(__file__).with_name("schema.sql")


@dataclass
class Scan:
    language: str = "unknown"
    pages: int = 0
    chars: int = 0
    findings: list = field(default_factory=list)   # rows from pii_findings
    marker_level: str | None = None
    marker_text: str | None = None
    machines: tuple = ()
    assets: tuple = ()


def ensure_schema(store: RawStore) -> None:
    store.db.execute(SCHEMA.read_text(encoding="utf-8"))


# Bump when the text pipeline changes (extraction, language detection, OCR handling): cached scans are redone.
SCAN_VERSION = "3"


def scan_key(detector_fp: str, policy: Policy, source: Source, ocr: str = "none") -> str:
    """Fingerprint of everything that decides what a scan finds; a change means the content is read again.
    Includes the OCR engine: installing Tesseract later makes scanned documents be read again."""
    parts = [SCAN_VERSION, detector_fp, json.dumps(policy.data["classification"]["markers"], sort_keys=True),
             json.dumps(source.personal_data_columns, sort_keys=True), ocr]
    return hashlib.sha256("|".join(parts).encode()).hexdigest()[:16]


class OcrCache:
    """OCR results per object, page and engine, so a page is only ever read once."""

    def __init__(self, db, engine: str):
        self.db, self.engine = db, engine

    def get(self, sha: str, page: int) -> OcrPage | None:
        row = self.db.execute("SELECT text, confidence, words FROM ocr_pages WHERE sha256 = ? AND page = ? AND "
                              "engine = ?", [sha, page, self.engine]).fetchone()
        return OcrPage(row[0], row[1], row[2]) if row else None

    def put(self, sha: str, page: int, result: OcrPage) -> None:
        self.db.execute("INSERT OR REPLACE INTO ocr_pages VALUES (?,?,?,?,?,?,?)",
                        [sha, page, self.engine, result.confidence, result.words, result.text, utcnow()])


class Governor:
    def __init__(self, store: RawStore, sources: list[Source], policy: Policy, silver_root: Path | None = None,
                 registry: Registry | None = None, ocr: Ocr | None = None):
        self.store, self.db, self.policy = store, store.db, policy
        self.sources = {s.source_id: s for s in sources}
        self.order = {s.source_id: i for i, s in enumerate(sources)}
        self.silver = silver_root or paths.SILVER
        self.registry = registry or Registry()
        self._detector: Detector | None = None
        self._ocr: Ocr | None = ocr
        self._rows: dict[str, list] = defaultdict(list)  # batched inserts, written by _flush()
        self.pd_cfg = policy.data["personal_data"]
        self.markers = [(re.compile(m["pattern"], re.I | re.M), m["level"])
                        for m in policy.data["classification"]["markers"]]
        ensure_schema(store)

    @property
    def detector(self) -> Detector:
        if self._detector is None:  # loading spaCy models takes seconds; only when something must be read
            self._detector = Detector(self.pd_cfg)
        return self._detector

    @property
    def ocr(self) -> Ocr:
        if self._ocr is None:
            self._ocr = Ocr()
        return self._ocr

    def detector_fp(self) -> str:
        return hashlib.sha256(json.dumps(self.pd_cfg, sort_keys=True, default=str).encode()).hexdigest()[:12]

    # ------------------------------------------------------------------------------------------------
    def run(self, full: bool = False) -> dict:
        act = f"govern-{utcnow():%Y%m%dT%H%M%S}-{uuid.uuid4().hex[:6]}"
        started = utcnow()
        if full:
            self.db.execute("DELETE FROM content_scans")
            self.db.execute("DELETE FROM pii_findings")
            self.db.execute("DELETE FROM silver_texts")
        self._backfill_ingest_lineage()
        rows = self.db.execute("""SELECT source_id, item_key, sha256, media_type, status, origin, first_seen,
                                         last_changed FROM source_items
                                  WHERE sha256 IS NOT NULL AND status IN ('active', 'deleted')""").fetchall()
        rows = [r for r in rows if r[0] in self.sources]
        rows.sort(key=lambda r: (self.order[r[0]], r[1]))
        identities = self._identities(rows)
        versions = self._versions(rows, identities, act)
        scanned = 0
        stats = defaultdict(int)
        self.db.execute("DELETE FROM item_governance")
        for source_id, key, sha, media, status, origin, first_seen, last_changed in rows:
            if status != "active":
                continue
            src = self.sources[source_id]
            scan, new = self._scan(src, sha, media, act)
            scanned += new
            ident = identities[(source_id, key)]
            vstate, vlabel = versions[(ident.doc_id, sha)]
            gov = self._classify(src, key, sha, media, ident, vstate, vlabel, scan, last_changed, act)
            stats[gov["level"]] += 1
            stats["personal_data"] += gov["personal"]
        self._flush()
        record_activity(self.db, act, "govern", self.detector_agent(), started, utcnow(),
                        summary=f"{len([r for r in rows if r[4] == 'active'])} items, {scanned} objects scanned",
                        policy_version=self.policy.version)
        return {"activity": act, "items": sum(stats[lv] for lv in self.policy.levels), "scanned": scanned,
                **{lv: stats[lv] for lv in self.policy.levels}, "personal_data": stats["personal_data"]}

    def _flush(self) -> None:
        """Write the batched rows with multi-row INSERTs (DuckDB's executemany inserts row by row)."""
        conflict = {"lineage": " ON CONFLICT DO NOTHING"}
        for table in ("documents", "document_versions", "document_locations", "item_governance", "lineage"):
            rows = self._rows.pop(table, [])
            if table == "lineage":  # duplicates within one batch would break ON CONFLICT
                rows = list({(r[0], r[1], r[2]): r for r in rows}.values())
            for i in range(0, len(rows), 500):
                chunk = rows[i:i + 500]
                ph = "(" + ",".join("?" * len(chunk[0])) + ")"
                self.db.execute(f"INSERT INTO {table} VALUES " + ",".join([ph] * len(chunk)) + conflict.get(table, ""),
                                [v for r in chunk for v in r])

    def _link(self, child: str, parent: str, relation: str, act: str) -> None:
        self._rows["lineage"].append([child, parent, relation, act, utcnow()])

    def detector_agent(self) -> str:
        return (self._detector.describe() if self._detector else f"governance (detector config {self.detector_fp()})") \
            + f", policy {self.policy.version}"

    # -- 0.4 provenance for objects ingested before lineage existed ----------------------------------
    def _backfill_ingest_lineage(self) -> None:
        self.db.execute("""
            INSERT INTO lineage
            SELECT DISTINCT 'object:' || sha256, 'item:' || source_id || '/' || item_key, 'wasDerivedFrom',
                   run_id, event_at
            FROM item_events WHERE event IN ('new', 'changed') AND sha256 IS NOT NULL
            ON CONFLICT DO NOTHING""")

    # -- 0.5 identity and versions -------------------------------------------------------------------
    def _identities(self, rows) -> dict:
        manifest = load_manifest()
        by_sha: dict[str, Identity] = {}
        out = {}
        for source_id, key, sha, media, status, origin, *_ in rows:
            ident = resolve(source_id, key, media, origin or "", sha, lambda s=sha: self.store.read(s), manifest)
            if ident.resolved_by == "location" and sha in by_sha:
                ident = as_copy(ident, by_sha[sha])
            by_sha.setdefault(sha, ident)
            out[(source_id, key)] = ident
        return out

    def _versions(self, rows, identities, act) -> dict:
        """Write documents, versions and locations; return {(doc_id, sha): (state, label)}."""
        for t in ("documents", "document_versions", "document_locations"):
            self.db.execute(f"DELETE FROM {t}")
        arrived = {(s, k, sha): t for s, k, sha, t in self.db.execute(
            "SELECT source_id, item_key, sha256, min(event_at) FROM item_events WHERE event IN ('new','changed') "
            "GROUP BY ALL").fetchall()}
        history = defaultdict(list)  # earlier contents of API records and files, from the audit trail
        for s, k, sha, t in self.db.execute(
                "SELECT source_id, item_key, previous_sha256, event_at FROM item_events "
                "WHERE event = 'changed' AND previous_sha256 IS NOT NULL").fetchall():
            history[(s, k)].append((sha, t))
        docs: dict[str, dict] = {}
        for source_id, key, sha, media, status, origin, first_seen, _ in rows:
            ident = identities[(source_id, key)]
            d = docs.setdefault(ident.doc_id, {"ident": ident, "versions": {}, "locations": []})
            when = arrived.get((source_id, key, sha), first_seen)
            v = d["versions"].setdefault(sha, {"label": ident.label, "from": when, "active": False})
            v["from"] = min(v["from"], when) if v["from"] and when else (v["from"] or when)
            v["active"] |= status == "active"
            for old_sha, _t in history[(source_id, key)]:
                # an earlier content of this item: same revision label (if any), earlier arrival
                ov = d["versions"].setdefault(old_sha, {"label": ident.label, "from": None, "active": False})
                ov["from"] = ov["from"] or arrived.get((source_id, key, old_sha))
            d["locations"].append((source_id, key, sha, status))
        result = {}
        for doc_id, d in docs.items():
            vs = d["versions"]
            explicit = all(v["label"] for v in vs.values())
            when = lambda s: (vs[s]["from"] or datetime.min, s)  # noqa: E731
            order = sorted(vs, key=(lambda s: (label_key(vs[s]["label"]), *when(s))) if explicit else when)
            if explicit:  # an edit without a new revision label: A, A.1, A.2, ... in arrival order
                count = defaultdict(int)
                for s in order:
                    lab = vs[s]["label"]
                    vs[s]["label"] = lab if count[lab] == 0 else f"{lab}.{count[lab]}"
                    count[lab] += 1
            else:
                for i, s in enumerate(order, start=1):
                    vs[s]["label"] = f"v{i}"
            active = [s for s in order if vs[s]["active"]]
            current = active[-1] if active else None
            for i, s in enumerate(order):
                if s == current:
                    state = "current"
                elif current is None:
                    state = "withdrawn"
                else:
                    state = "superseded" if order.index(s) < order.index(current) else "withdrawn"
                nxt = vs[order[i + 1]]["from"] if i + 1 < len(order) else None
                self._rows["document_versions"].append(
                    [doc_id, s, vs[s]["label"], state, vs[s]["from"], nxt if state != "current" else None])
                result[(doc_id, s)] = (state, vs[s]["label"])
                vid = f"version:{doc_id}@{vs[s]['label']}"
                self._link(vid, f"doc:{doc_id}", "specializationOf", act)
                self._link(vid, f"object:{s}", "alternateOf", act)
                if i > 0:
                    self._link(vid, f"version:{doc_id}@{vs[order[i - 1]]['label']}", "wasRevisionOf", act)
            ident = d["ident"]
            authoritative = d["locations"][0][0]  # first source in catalog order that holds the document
            self._rows["documents"].append([doc_id, ident.title, ident.work_id, ident.language, authoritative,
                                            ident.resolved_by, current])
            for source_id, key, sha, status in d["locations"]:
                is_copy = source_id != authoritative or identities[(source_id, key)].resolved_by.startswith("copy")
                self._rows["document_locations"].append([doc_id, sha, source_id, key, status, is_copy])
        self._flush()
        return result

    # -- content scan (cached) -----------------------------------------------------------------------
    def _scan(self, src: Source, sha: str, media: str, act: str) -> tuple[Scan, int]:
        if media not in TEXT_TYPES:
            return Scan(), 0
        key = scan_key(self.detector_fp(), self.policy, src, self.ocr.describe())
        row = self.db.execute("""SELECT language, pages, text_chars, marker_level, marker_text, machines, assets
                                 FROM content_scans WHERE sha256 = ? AND scan_key = ?""", [sha, key]).fetchone()
        if row:
            findings = self.db.execute("SELECT entity, category, sensitive FROM pii_findings "
                                       "WHERE sha256 = ? AND scan_key = ?", [sha, key]).fetchall()
            return Scan(row[0], row[1], row[2], findings, row[3], row[4], tuple(row[5] or ()), tuple(row[6] or ())), 0

        data = self.store.read(sha)
        ex = extract_document(data, media, ocr=self.ocr, cache=OcrCache(self.db, self.ocr.describe()), sha=sha)
        facts = {"parse_error": ex.error, "blank_pages": sum(i.blank for i in ex.info),
                 "low_text_pages": sum(1 for i in ex.info if not i.blank and i.chars < 50),
                 "ocr_needed_pages": sum(1 for i in ex.info if i.needs_ocr and not i.ocr),
                 "ocr_pages": sum(i.ocr for i in ex.info),
                 "ocr_confidence": (round(sum(i.ocr_confidence for i in ex.info if i.ocr) /
                                          max(1, sum(i.ocr for i in ex.info)), 3) if any(i.ocr for i in ex.info)
                                    else None),
                 "garbled_ratio": ex.garbled_ratio}
        if ex.error:  # unreadable: recorded for the quality gate, nothing to scan or redact
            self._save_scan(sha, key, "unknown", [], None, None, set(), set(), 0, facts)
            return Scan(), 1
        pages = ex.pages
        text_findings, language = self.detector.analyze_pages(pages)
        table_findings = []
        try:
            tables = extract_tables(data, media)
        except Exception:  # noqa: BLE001 - text was readable; a table layer that is not is no reason to stop
            tables = []
        for no, table in enumerate(tables, start=1):
            table_findings += self.detector.analyze_table(table, src.personal_data_columns, page=no)
        table_values = {(f.page, re.sub(r"\s+", "", f.value).lower()) for f in table_findings}
        findings = table_findings + [f for f in text_findings
                                     if (f.page, re.sub(r"\s+", "", f.value).lower()) not in table_values]
        sensitive = {e for e, v in self.pd_cfg["entities"].items() if v.get("sensitive")}
        for f in findings:
            self.db.execute("INSERT INTO pii_findings VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                            [sha, key, f.entity, f.category, f.entity in sensitive, f.page, f.start, f.end, f.score,
                             f.recognizer, value_hash(f.value), mask(f.value)])
        level, mtext = None, None
        for page in pages:
            for rx, lv in self.markers:
                m = rx.search(page)
                if m and (level is None or self.policy.rank[lv] > self.policy.rank[level]):
                    level, mtext = lv, m.group(0).strip()[:80]
        machines, assets = self.registry.mentioned("\n".join(pages))
        personal = [f for f in findings if f.category == "personal"]
        self._save_scan(sha, key, language, pages, level, mtext, machines, assets, len(personal), facts)
        self._write_silver(sha, key, pages, findings, act)
        rows = [(f.entity, f.category, f.entity in sensitive) for f in findings]
        return Scan(language, len(pages), sum(map(len, pages)), rows, level, mtext,
                    tuple(sorted(machines)), tuple(sorted(assets))), 1

    def _save_scan(self, sha, key, language, pages, level, mtext, machines, assets, n_personal, facts) -> None:
        cols = ["sha256", "scan_key", "scanned_at", "language", "pages", "text_chars", "findings", "marker_level",
                "marker_text", "machines", "assets", *facts]
        vals = [sha, key, utcnow(), language, len(pages), sum(map(len, pages)), n_personal, level, mtext,
                sorted(machines), sorted(assets), *facts.values()]
        self.db.execute(f"INSERT OR REPLACE INTO content_scans ({', '.join(cols)}) VALUES "
                        f"({', '.join('?' * len(cols))})", vals)

    def _write_silver(self, sha: str, key: str, pages: list[str], findings: list[Finding], act: str) -> None:
        by_page = defaultdict(list)
        for f in findings:
            by_page[f.page].append(f)
        out = []
        for no, text in enumerate(pages, start=1):
            fs = by_page.get(no, [])
            text = redact(text, [f for f in fs if f.recognizer not in ("declared_column", "table_header")])
            for f in fs:  # table findings carry row numbers, not offsets: redact them by value
                if f.recognizer in ("declared_column", "table_header") and f.category == "personal":
                    text = re.sub(rf"(?<![\w-]){re.escape(f.value)}(?![\w-])", f"<{f.entity}>", text)
            out.append(text)
        data = "\f".join(out).encode("utf-8")
        silver_sha = hashlib.sha256(data).hexdigest()
        target = self.silver / "text" / silver_sha[:2] / f"{silver_sha}.txt"
        _write_once(target, data)
        n = sum(1 for f in findings if f.category == "personal")
        self.db.execute("INSERT OR REPLACE INTO silver_texts VALUES (?,?,?,?,?,?,?)",
                        [sha, key, silver_sha, target.relative_to(self.silver).as_posix(), n, len(pages), utcnow()])
        link(self.db, f"silver:{silver_sha}", f"object:{sha}", "wasDerivedFrom", act, utcnow())

    # -- 0.6 classification and 0.7 retention --------------------------------------------------------
    def _classify(self, src: Source, key: str, sha: str, media: str, ident: Identity, vstate: str, vlabel: str,
                  scan: Scan, last_changed, act: str) -> dict:
        pol = self.policy
        level, reasons = src.classification, [f"source default: {src.classification}"]
        if scan.marker_level and pol.rank[scan.marker_level] > pol.rank[level]:
            level = scan.marker_level
            reasons.append(f"classification stamp '{scan.marker_text}'")
        personal = sorted({e for e, cat, _s in scan.findings if cat == "personal"})
        sensitive = sorted({e for e, cat, s in scan.findings if cat == "personal" and s})
        if personal:
            lv = pol.data["classification"]["personal_data_min_level"]
            if pol.rank[lv] > pol.rank[level]:
                level = lv
            reasons.append(f"personal data: {', '.join(personal)}")
        if sensitive:
            lv = pol.data["classification"]["sensitive_personal_data_min_level"]
            if pol.rank[lv] > pol.rank[level]:
                level = lv
            reasons.append(f"sensitive personal data: {', '.join(sensitive)}")
        override = pol.override_for(src.source_id, key)
        if override and override.level != level:
            self.db.execute("INSERT INTO governance_decisions VALUES (?,?,?,?,?,?,?,?)",
                            [act, f"{src.source_id}:{key}", level, override.level, override.reason,
                             override.approved_by, override.approved_on, utcnow()])
            reasons.append(f"override {level} -> {override.level} by {override.approved_by} on {override.approved_on}: "
                           f"{override.reason}")
            level = override.level
        content = self.store.read(sha) if media == "json" else None
        machines, assets, plants = self.registry.scope(source_id=src.source_id, item_key=key, media=media,
                                                       doc_id=ident.doc_id, content=content,
                                                       text_machines=scan.machines, text_assets=scan.assets)
        until, action = self._retention(src, bool(personal), last_changed)
        self._rows["item_governance"].append(
            [src.source_id, key, sha, ident.doc_id, vlabel, vstate, level, bool(personal), bool(sensitive), personal,
             sorted(machines), sorted(assets), sorted(plants), src.synthetic, reasons, until, action, pol.version,
             act, utcnow()])
        return {"level": level, "personal": bool(personal)}

    def _retention(self, src: Source, personal: bool, last_changed) -> tuple[date | None, str]:
        basis = (last_changed or utcnow()).date()
        pd_days = self.pd_cfg.get("retention_days")
        if personal and pd_days and (src.retention_days is None or pd_days < src.retention_days):
            return basis + timedelta(days=pd_days), "remove personal data"
        if src.retention_days:
            return basis + timedelta(days=src.retention_days), "delete"
        return None, "keep while in use"


def _write_once(target: Path, data: bytes) -> None:
    if target.exists():
        return
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=target.parent, prefix=".tmp-")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.replace(tmp, target)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    os.chmod(target, stat.S_IREAD | stat.S_IRGRP | stat.S_IROTH)


# -- reading governed items back ---------------------------------------------------------------------
def load_item(db, source_id: str, item_key: str) -> Item | None:
    row = db.execute("""SELECT g.level, g.personal_data, g.machines, g.assets, g.plants, g.version_state,
                               (SELECT version_label FROM document_versions v
                                 WHERE v.doc_id = g.doc_id AND v.state = 'current')
                        FROM item_governance g WHERE source_id = ? AND item_key = ?""",
                     [source_id, item_key]).fetchone()
    if not row:
        return None
    return Item(source_id, item_key, row[0], bool(row[1]), frozenset(row[2] or ()), frozenset(row[3] or ()),
                frozenset(row[4] or ()), row[5] or "current", row[6])
