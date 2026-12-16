"""The sync engine: runs one source through its connector into the raw store.

For every item it decides new / changed / unchanged / deleted / rejected / failed, stores new content
once, and writes an audit event. One broken file or page fails that item, not the run.
"""
from __future__ import annotations

import json
import uuid
from dataclasses import dataclass, field
from datetime import datetime

from ..provenance import link, record_activity
from .bronze import RawStore, utcnow
from .catalog import Source
from .connectors import REGISTRY, Connector, ItemRef, SourceUnavailable
from .sniff import sniff, sniff_file


@dataclass
class RunReport:
    run_id: str
    source_id: str
    mode: str
    status: str = "ok"
    counts: dict = field(default_factory=lambda: dict.fromkeys(
        ["seen", "new", "changed", "unchanged", "deleted", "rejected", "failed"], 0))
    message: str | None = None

    def line(self) -> str:
        c = self.counts
        parts = [f"{k} {c[k]}" for k in ["new", "changed", "unchanged", "deleted", "rejected", "failed"] if c[k]]
        return f"{self.source_id:<18} {self.status:<11} {self.mode:<11} seen {c['seen']:>5}  " + ", ".join(parts) \
            + (f"  ({self.message})" if self.message else "")


def sync_catalog(store: RawStore, sources: list[Source]) -> None:
    now = utcnow()
    for s in sources:
        store.db.execute("INSERT OR REPLACE INTO sources VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                         [s.source_id, s.name, s.kind, ",".join(s.formats), s.connector, s.owner, s.licence,
                          s.synthetic, s.refresh, s.storage, now])


def last_success(store: RawStore, source_id: str) -> datetime | None:
    row = store.db.execute("SELECT max(finished_at) FROM ingest_runs WHERE source_id = ? AND status IN ('ok','partial')",
                           [source_id]).fetchone()
    return row[0] if row else None


def _last_cursor(store: RawStore, source_id: str) -> str | None:
    row = store.db.execute("""SELECT cursor FROM ingest_runs WHERE source_id = ? AND status IN ('ok','partial')
                              AND cursor IS NOT NULL ORDER BY finished_at DESC LIMIT 1""", [source_id]).fetchone()
    return row[0] if row else None


class _Run:
    def __init__(self, store: RawStore, source: Source, report: RunReport):
        self.store, self.source, self.report = store, source, report
        rows = store.db.execute("""SELECT item_key, sha256, version_hint, status FROM source_items
                                   WHERE source_id = ?""", [source.source_id]).fetchall()
        self.items = {k: {"sha": s, "hint": h, "status": st} for k, s, h, st in rows}

    def event(self, key: str, event: str, sha=None, prev=None, detail=None) -> None:
        self.store.db.execute("INSERT INTO item_events VALUES (?,?,?,?,?,?,?,?)",
                              [self.report.run_id, self.source.source_id, key, event, sha, prev, detail, utcnow()])
        self.report.counts[event] += 1

    def upsert(self, ref: ItemRef, media, sha, hint, status, detail=None, changed=False) -> None:
        now = utcnow()
        self.store.db.execute("""
            INSERT INTO source_items VALUES (?,?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT (source_id, item_key) DO UPDATE SET origin = excluded.origin,
                media_type = excluded.media_type, sha256 = excluded.sha256, version_hint = excluded.version_hint,
                status = excluded.status, detail = excluded.detail, last_seen = excluded.last_seen,
                last_changed = CASE WHEN ? THEN excluded.last_changed ELSE source_items.last_changed END""",
            [self.source.source_id, ref.key, ref.origin, media, sha, hint, status, detail, now, now, now, changed])

    def derived(self, key: str, sha: str) -> None:
        """Provenance: this raw object was derived from this item, by this ingest run."""
        link(self.store.db, f"object:{sha}", f"item:{self.source.source_id}/{key}", "wasDerivedFrom",
             self.report.run_id, utcnow())

    def touch(self, key: str, hint: str | None) -> None:
        self.store.db.execute("UPDATE source_items SET last_seen = ?, version_hint = coalesce(?, version_hint) "
                              "WHERE source_id = ? AND item_key = ?", [utcnow(), hint, self.source.source_id, key])
        self.report.counts["unchanged"] += 1

    def mark_deleted(self, key: str) -> None:
        old = self.items[key]
        self.store.db.execute("UPDATE source_items SET status = 'deleted', last_changed = ? "
                              "WHERE source_id = ? AND item_key = ?", [utcnow(), self.source.source_id, key])
        self.event(key, "deleted", prev=old["sha"])

    def handle(self, connector: Connector, ref: ItemRef) -> None:
        old = self.items.get(ref.key)
        if ref.deleted:
            if old and old["status"] != "deleted":
                self.mark_deleted(ref.key)
            return
        if old and old["status"] != "deleted" and ref.version_hint and ref.version_hint == old["hint"]:
            self.touch(ref.key, None)  # the source system says nothing changed: don't even read it
            return
        try:
            res = connector.fetch(ref, old["hint"] if old else None)
        except Exception as e:  # noqa: BLE001 - one bad item must not stop the run
            self.event(ref.key, "failed", detail=f"{type(e).__name__}: {e}"[:500])
            return
        if res.not_modified and old:
            self.touch(ref.key, res.version_hint)
            return
        hint = res.version_hint or ref.version_hint
        media = sniff_file(res.path) if res.path is not None else sniff(res.content or b"")
        if media not in self.source.formats:
            detail = f"detected {media}, catalog allows {'/'.join(self.source.formats)}"
            if not (old and old["status"] == "rejected"):
                self.event(ref.key, "rejected", detail=detail)
            else:
                self.report.counts["rejected"] += 1
            self.upsert(ref, media, None, hint, "rejected", detail, changed=True)
            return
        if self.source.storage == "reference":
            sha = self.store.put_reference(res.path, media, ref.origin)
        elif res.path is not None:
            sha = self.store.put_file(res.path, media)
        else:
            sha = self.store.put_bytes(res.content, media)
        if old is None or old["status"] != "active":
            self.event(ref.key, "new", sha=sha)
            self.upsert(ref, media, sha, hint, "active", changed=True)
            self.derived(ref.key, sha)
        elif old["sha"] != sha:
            self.event(ref.key, "changed", sha=sha, prev=old["sha"])
            self.upsert(ref, media, sha, hint, "active", changed=True)
            self.derived(ref.key, sha)
        else:
            self.touch(ref.key, hint)  # touched but identical content (e.g. file saved again)


def run_source(store: RawStore, source: Source, full: bool = False, connector: Connector | None = None) -> RunReport:
    cursor = None if full else _last_cursor(store, source.source_id)
    report = RunReport(run_id=f"{source.source_id}-{utcnow():%Y%m%dT%H%M%S}-{uuid.uuid4().hex[:6]}",
                       source_id=source.source_id, mode="incremental" if cursor else "full")
    started, run, next_cursor = utcnow(), _Run(store, source, report), None
    connector = connector or REGISTRY[source.connector](source)
    try:
        scan = connector.scan(cursor=cursor)
        next_cursor = scan.cursor
        seen = set()
        for ref in scan.refs:
            seen.add(ref.key)
            report.counts["seen"] += 1
            run.handle(connector, ref)
        if scan.complete:  # everything was listed, so what is missing now has been deleted at the source
            for key, old in run.items.items():
                if key not in seen and old["status"] == "active":
                    run.mark_deleted(key)
        report.status = "partial" if report.counts["failed"] else "ok"
    except SourceUnavailable as e:
        report.status, report.message = "unavailable", str(e)
    except Exception as e:  # noqa: BLE001
        report.status, report.message = "error", f"{type(e).__name__}: {e}"[:500]
    finally:
        connector.close()
    c = report.counts
    record_activity(store.db, report.run_id, "ingest", f"connector {source.connector} ({type(connector).__name__})",
                    started, utcnow(), summary=report.line().strip())
    store.db.execute("INSERT INTO ingest_runs VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                     [report.run_id, source.source_id, report.mode, started, utcnow(), report.status, c["seen"],
                      c["new"], c["changed"], c["unchanged"], c["deleted"], c["rejected"], c["failed"],
                      next_cursor if report.status in ("ok", "partial") else None, report.message])
    return report


def cursor_summary(cursor: str | None) -> str:
    return ", ".join(f"{k}>{v}" for k, v in json.loads(cursor).items()) if cursor else "-"
