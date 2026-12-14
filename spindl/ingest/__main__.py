"""Phase 0 ingestion: source catalog -> connectors -> immutable raw store -> deduplication.

    python -m spindl.ingest sources                     # the catalog, with each source's reachability
    python -m spindl.ingest run --source manuals        # one or more sources (repeat --source)
    python -m spindl.ingest run --all                   # every source in the catalog
    python -m spindl.ingest run --due                   # only sources whose refresh interval has passed
    python -m spindl.ingest run --source erp_plm --full # ignore the cursor, list everything again
    python -m spindl.ingest dedup [--threshold 0.7]     # fingerprint new objects, report duplicates
    python -m spindl.ingest status                      # items per source, last run, stored volume
    python -m spindl.ingest history --source erp_plm    # audit trail of changes
    python -m spindl.ingest verify                      # re-hash every stored object

Schedule `run --due` with cron or the Windows Task Scheduler, e.g. every 15 minutes.
"""
from __future__ import annotations

import argparse
import sys

from .bronze import RawStore, utcnow
from .catalog import load_sources
from .connectors import REGISTRY, SourceUnavailable
from .dedup import fingerprint_all, find_near_duplicates, report
from .sync import last_success, run_source, sync_catalog


def _mb(n) -> str:
    n = n or 0
    return f"{n / 1e6:,.1f} MB" if n >= 1e6 else f"{n / 1e3:,.1f} kB"


def cmd_sources(store, sources, args) -> int:
    print(f"{'source':<18} {'kind':<10} {'format':<10} {'connector':<10} {'refresh':<8} {'synthetic':<9} reachable")
    for s in sources:
        try:
            if s.connector in ("folder", "git_files"):
                REGISTRY[s.connector](s).files()
                ok = "yes"
            else:
                ok = "network"  # checked when the run fetches
        except SourceUnavailable as e:
            ok = f"no: {e}"
        print(f"{s.source_id:<18} {s.kind:<10} {'/'.join(s.formats):<10} {s.connector:<10} {s.refresh:<8} "
              f"{str(s.synthetic).lower():<9} {ok}")
    return 0


def cmd_run(store, sources, args) -> int:
    by_id = {s.source_id: s for s in sources}
    unknown = set(args.source or []) - set(by_id)
    if unknown:
        print(f"unknown source(s): {', '.join(sorted(unknown))}", file=sys.stderr)
        return 2
    if args.source:
        chosen = [by_id[i] for i in args.source]
    elif args.all:
        chosen = sources
    elif args.due:
        now = utcnow()
        chosen = [s for s in sources if s.is_due(last_success(store, s.source_id), now)]
    else:
        print("name a --source, or use --all or --due", file=sys.stderr)
        return 2
    if not chosen:
        print("nothing due")
    worst = 0
    for s in chosen:
        r = run_source(store, s, full=args.full)
        print(r.line())
        worst = max(worst, {"ok": 0, "partial": 1, "unavailable": 1, "error": 2}[r.status])
    return 1 if worst == 2 else 0


def cmd_dedup(store, sources, args) -> int:
    added = fingerprint_all(store)
    pairs = find_near_duplicates(store, threshold=args.threshold)
    rep = report(store)
    print(f"fingerprinted {added} new object(s)\n")
    print(f"Exact duplicates (same bytes, stored once): {len(rep['exact'])}")
    for sha, copies, items in rep["exact"]:
        print(f"  {sha[:12]}  x{copies}  " + " | ".join(items))
    print(f"\nNear-duplicates (similarity >= {args.threshold}): {len(pairs)}")
    for sim, a, b in rep["near"]:
        print(f"  {sim:.2f}  {a}  <->  {b}")
    return 0


def cmd_status(store, sources, args) -> int:
    rows = store.db.execute("""
        SELECT s.source_id, s.synthetic,
               count(i.item_key) FILTER (WHERE i.status = 'active'),
               count(i.item_key) FILTER (WHERE i.status = 'deleted'),
               count(i.item_key) FILTER (WHERE i.status = 'rejected'),
               (SELECT sum(o.bytes) FROM raw_objects o WHERE o.sha256 IN
                  (SELECT sha256 FROM source_items WHERE source_id = s.source_id AND status = 'active')),
               (SELECT status || ' ' || strftime(finished_at, '%Y-%m-%d %H:%M') FROM ingest_runs r
                 WHERE r.source_id = s.source_id ORDER BY finished_at DESC LIMIT 1)
        FROM sources s LEFT JOIN source_items i USING (source_id)
        GROUP BY ALL ORDER BY 1""").fetchall()
    print(f"{'source':<18} {'synthetic':<9} {'active':>6} {'deleted':>7} {'rejected':>8} {'volume':>12}  last run (UTC)")
    for sid, syn, act, dele, rej, vol, last in rows:
        print(f"{sid:<18} {str(syn).lower():<9} {act:>6} {dele:>7} {rej:>8} {_mb(vol):>12}  {last or 'never'}")
    copy, ref = store.db.execute("""SELECT sum(bytes) FILTER (WHERE storage = 'copy'),
                                    sum(bytes) FILTER (WHERE storage = 'reference') FROM raw_objects""").fetchone()
    print(f"\nraw store: {_mb(copy)} copied, {_mb(ref)} referenced (pinned upstream)")
    return 0


def cmd_history(store, sources, args) -> int:
    q = "SELECT event_at, source_id, event, item_key, detail FROM item_events"
    params = []
    if args.source:
        q += " WHERE source_id IN (" + ",".join("?" * len(args.source)) + ")"
        params = args.source
    for at, sid, ev, key, detail in store.db.execute(q + " ORDER BY event_at DESC LIMIT ?", params + [args.limit]).fetchall():
        print(f"{at:%Y-%m-%d %H:%M:%S}  {sid:<16} {ev:<8} {key}" + (f"  ({detail})" if detail else ""))
    return 0


def cmd_verify(store, sources, args) -> int:
    v = store.verify()
    print(f"ok {len(v['ok'])}, missing {len(v['missing'])}, corrupted {len(v['corrupted'])}")
    for k in ("missing", "corrupted"):
        for sha in v[k]:
            print(f"  {k}: {sha}")
    return 1 if v["missing"] or v["corrupted"] else 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m spindl.ingest", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="command", required=True)
    sub.add_parser("sources")
    r = sub.add_parser("run")
    r.add_argument("--source", action="append")
    r.add_argument("--all", action="store_true")
    r.add_argument("--due", action="store_true")
    r.add_argument("--full", action="store_true", help="ignore incremental cursors")
    d = sub.add_parser("dedup")
    d.add_argument("--threshold", type=float, default=0.7)
    sub.add_parser("status")
    h = sub.add_parser("history")
    h.add_argument("--source", action="append")
    h.add_argument("--limit", type=int, default=30)
    sub.add_parser("verify")
    args = ap.parse_args(argv)

    sources = load_sources()
    store = RawStore()
    try:
        sync_catalog(store, sources)
        return {"sources": cmd_sources, "run": cmd_run, "dedup": cmd_dedup, "status": cmd_status,
                "history": cmd_history, "verify": cmd_verify}[args.command](store, sources, args)
    finally:
        store.close()


if __name__ == "__main__":
    sys.exit(main())
