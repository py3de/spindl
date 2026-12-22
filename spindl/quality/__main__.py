"""Phase 0 quality: data quality gate, data contracts, metadata model, pre-filtered retrieval candidates.

    python -m spindl.quality run                    # measure everything; exits 1 if a source fails the gate
    python -m spindl.quality report                 # the eight rates per source, with status
    python -m spindl.quality quarantine             # items that failed, and why
    python -m spindl.quality checks <item>          # every check of one item
    python -m spindl.quality metadata <item>        # the metadata record of one item
    python -m spindl.quality find --as tech-m01-m02 --product MS2N --language en
    python -m spindl.quality contracts              # data-contract results for structured sources

Run after `python -m spindl.ingest run` and `python -m spindl.govern run`. Items: source:item_key or doc_id.
"""
from __future__ import annotations

import argparse
import json
import sys

from ..govern.__main__ import resolve_ref
from ..govern.policy import Policy
from ..govern.run import ensure_schema
from ..ingest.bronze import RawStore
from ..ingest.catalog import load_sources
from .find import candidates
from .gate import METRICS, SCHEMA, QualityGate

MARK = {"pass": " ", "warn": "!", "fail": "X"}
SHORT = {"parsing_success_rate": "parsing", "ocr_confidence": "ocr conf", "text_completeness": "text",
         "metadata_completeness": "metadata", "duplicate_rate": "duplicates", "corrupted_rate": "corrupted",
         "language_match_rate": "language", "version_validity_rate": "versions"}


def _fmt(v) -> str:
    return "-" if v is None else f"{v:.2f}"


def print_rates(db, activity: str | None = None) -> None:
    act = activity or db.execute("SELECT max(activity_id) FROM quality_sources").fetchone()[0]
    rows = db.execute("SELECT source_id, metric, value, status FROM quality_sources WHERE activity_id = ?",
                      [act]).fetchall()
    table: dict = {}
    for s, m, v, st in rows:
        table.setdefault(s, {})[m] = (v, st)
    print(f"{'source':<20}" + "".join(f"{SHORT[m]:>12}" for m in METRICS) + "   status")
    for s in sorted(table):
        cells = table[s]
        worst = max((st for _v, st in cells.values()), key={"pass": 0, "warn": 1, "fail": 2}.get)
        print(f"{s:<20}" + "".join(f"{_fmt(cells[m][0]):>11}{MARK[cells[m][1]]}" for m in METRICS) + f"   {worst}")
    print("\n! warn, X fail;  - not applicable.  duplicates and corrupted are rates (lower is better), "
          "the others are shares (higher is better)")


def cmd_run(store, sources, args) -> int:
    r = QualityGate(store, sources).run()
    print_rates(store.db, r["activity"])
    routes = ", ".join(f"{k} {v}" for k, v in sorted(r["routes"].items()))
    print(f"\n{r['items']} items: {routes}")
    if r["failed"]:
        print(f"GATE FAILED: {', '.join(r['failed'])}")
        return 1
    print("gate passed")
    return 0


def cmd_report(store, sources, args) -> int:
    print_rates(store.db)
    for route, n in store.db.execute("SELECT route, count(*) FROM quality_gate GROUP BY 1 ORDER BY 1").fetchall():
        print(f"  {route:<11} {n:>6}")
    return 0


def cmd_quarantine(store, sources, args) -> int:
    rows = store.db.execute("""SELECT source_id, item_key, reasons FROM quality_gate WHERE route = 'quarantine'
                               ORDER BY 1, 2""").fetchall()
    print(f"{len(rows)} quarantined")
    for s, k, reasons in rows:
        print(f"  {s}:{k}")
        for r in reasons:
            if not r.startswith("duplicate"):
                print(f"      {r}")
    warned = store.db.execute("SELECT count(*) FROM quality_gate WHERE status = 'warn'").fetchone()[0]
    print(f"\n{warned} items passed with warnings (`python -m spindl.quality checks <item>` shows why)")
    return 0


def cmd_checks(store, sources, args) -> int:
    refs = resolve_ref(store.db, args.item)
    if not refs:
        print(f"no item matches {args.item}", file=sys.stderr)
        return 2
    s, k = refs[0]
    status, route = store.db.execute("SELECT status, route FROM quality_gate WHERE source_id = ? AND item_key = ?",
                                     [s, k]).fetchone()
    print(f"{s}:{k}  ->  {status.upper()}, route {route}\n")
    for check, value, st, detail in store.db.execute(
            "SELECT check_name, value, status, detail FROM quality_results WHERE source_id = ? AND item_key = ?",
            [s, k]).fetchall():
        print(f"  {MARK[st]} {check:<22} {_fmt(value):>6}  {detail}")
    return 0


def cmd_metadata(store, sources, args) -> int:
    refs = resolve_ref(store.db, args.item)
    if not refs:
        print(f"no item matches {args.item}", file=sys.stderr)
        return 2
    s, k = refs[0]
    cur = store.db.execute("SELECT * FROM item_metadata WHERE source_id = ? AND item_key = ?", [s, k])
    row = cur.fetchone()
    print(json.dumps(dict(zip([d[0] for d in cur.description], row)), default=str, indent=1, ensure_ascii=False))
    return 0


def cmd_find(store, sources, args) -> int:
    policy = Policy.load()
    if args.principal not in policy.principals:
        print(f"unknown principal {args.principal}", file=sys.stderr)
        return 2
    found, funnel = candidates(store.db, policy, args.principal, route=args.route, product=args.product,
                               doc_type=args.doc_type, language=args.language, machine=args.machine,
                               asset=args.asset, family=args.family, source=args.source)
    print(f"{funnel['items']} items -> {funnel['after_filters_and_gate']} match the filters and passed the gate "
          f"-> {funnel['denied_by_policy']} not visible to {args.principal} -> {funnel['candidates']} candidates\n")
    for c in found[:args.limit]:
        flag = " (personal data redacted)" if c.effect == "redacted" else ""
        print(f"  {c.doc_type or '-':<22} {c.language or '-':<5} {','.join(c.products) or '-':<16} "
              f"{c.source_id}:{c.item_key}{flag}")
    if len(found) > args.limit:
        print(f"  ... {len(found) - args.limit} more")
    return 0


def cmd_contracts(store, sources, args) -> int:
    rows = store.db.execute("""SELECT q.source_id, count(*), count(*) FILTER (WHERE q.status = 'pass'),
                                      sum(q.value)
                               FROM quality_results q WHERE q.check_name = 'contract' GROUP BY 1 ORDER BY 1""").fetchall()
    for s, n, ok, violations in rows:
        print(f"{s:<18} {ok}/{n} items meet the contract, {int(violations or 0)} violations")
    dtypes = store.db.execute("""SELECT json_extract_string(c.details, '$.dtype') AS dtype, count(*)
                                 FROM contract_checks c JOIN item_governance g USING (sha256)
                                 WHERE g.source_id = 'cnc_vibration' GROUP BY 1 ORDER BY 2 DESC""").fetchall()
    if dtypes:
        print("\ncnc_vibration data types (all numeric, but mixed: Part C has to normalise them):")
        for dt, n in dtypes:
            print(f"  {dt:<10} {n:>5} files")
    bad = store.db.execute("""SELECT source_id, item_key, detail FROM quality_results
                              WHERE check_name = 'contract' AND status = 'fail' ORDER BY 1, 2 LIMIT 10""").fetchall()
    for s, k, d in bad:
        print(f"  X {s}:{k}: {d}")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m spindl.quality", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="command", required=True)
    sub.add_parser("run")
    sub.add_parser("report")
    sub.add_parser("quarantine")
    c = sub.add_parser("checks")
    c.add_argument("item")
    m = sub.add_parser("metadata")
    m.add_argument("item")
    f = sub.add_parser("find")
    f.add_argument("--as", dest="principal", required=True)
    for opt in ("product", "doc-type", "language", "machine", "asset", "family", "source"):
        f.add_argument(f"--{opt}")
    f.add_argument("--route", default="rag", choices=["rag", "sql"])
    f.add_argument("--limit", type=int, default=25)
    sub.add_parser("contracts")
    args = ap.parse_args(argv)
    sources = load_sources()
    store = RawStore()
    try:
        ensure_schema(store)
        store.db.execute(SCHEMA.read_text(encoding="utf-8"))
        return {"run": cmd_run, "report": cmd_report, "quarantine": cmd_quarantine, "checks": cmd_checks,
                "metadata": cmd_metadata, "find": cmd_find, "contracts": cmd_contracts}[args.command](
            store, sources, args)
    finally:
        store.close()


if __name__ == "__main__":
    try:
        sys.exit(main())
    except BrokenPipeError:
        sys.exit(0)
