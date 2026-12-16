"""Phase 0 governance: identity and versions, classification, access, personal data, retention, lineage.

    python -m spindl.govern run [--full]                 # classify everything ingested (only new content is read)
    python -m spindl.govern report                       # levels, personal data, versions and retention per source
    python -m spindl.govern matrix                       # who may see what: principals x example items
    python -m spindl.govern access --as tech-m03 work_instructions:WI-003_drive_fan_cleaning_revB.docx [--show]
    python -m spindl.govern pii [--source shared_drive]  # personal-data inventory (values masked)
    python -m spindl.govern versions [WI-003]            # documents with their versions and states
    python -m spindl.govern lineage <item | doc_id | sha> # where something came from, and what was made of it
    python -m spindl.govern retention [--as-of 2030-01-01]

Items are named source:item_key, e.g. manuals:BoschRexroth_EN_R911347581_MS2N_Servomotors.pdf, or by doc_id.
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import date

from ..ingest.bronze import RawStore
from ..ingest.catalog import load_sources
from ..ingest.text import extract_pages
from .policy import Policy, PolicyError
from .run import Governor, ensure_schema, load_item

EXAMPLES = [  # one item per governance case, for the access matrix
    ("manuals", "BoschRexroth_EN_R911347581_MS2N_Servomotors.pdf"),
    ("manuals", "AVENTICS_EN_AV03-05_ATEX_Valve_System.pdf"),
    ("work_instructions", "WI-002_av03_valve_exchange.docx"),
    ("work_instructions", "WI-003_drive_fan_cleaning_revB.docx"),
    ("work_instructions", "WI-003_drive_fan_cleaning_revA.docx"),
    ("engineering_reports", "RCA-2025-014_spindle_cable_damage_M02.docx"),
    ("shared_drive", "Dienstleister_Kontakte.xlsx"),
    ("maintenance_log", "maintenance_log.csv"),
    ("erp_plm", "work-orders/WO-0001"),
    ("erp_plm", "assets/M01-CLAMPING"),
]
SHORT = {"full": "full", "redacted": "redact", "metadata_only": "meta", "deny": "-"}


def resolve_ref(db, ref: str) -> list[tuple[str, str]]:
    """source:key, a doc_id (its current locations), or a sha prefix -> [(source_id, item_key)]."""
    if ":" in ref:
        s, k = ref.split(":", 1)
        if db.execute("SELECT 1 FROM item_governance WHERE source_id = ? AND item_key = ?", [s, k]).fetchone():
            return [(s, k)]
    rows = db.execute("""SELECT l.source_id, l.item_key FROM document_locations l
                         JOIN documents d USING (doc_id) WHERE l.doc_id = ? AND l.status = 'active'
                         ORDER BY l.sha256 = d.current_sha256 DESC, l.is_copy, 1, 2""", [ref]).fetchall()
    if rows:
        return rows
    if len(ref) >= 8:
        return db.execute("SELECT source_id, item_key FROM item_governance WHERE sha256 LIKE ? ORDER BY 1, 2",
                          [ref + "%"]).fetchall()
    return []


def cmd_run(store, sources, policy, args) -> int:
    print("governing ... (the first run reads every document once; later runs only new content)", file=sys.stderr)
    r = Governor(store, sources, policy).run(full=args.full)
    lv = ", ".join(f"{k} {r[k]}" for k in policy.levels)
    print(f"{r['items']} items governed ({lv}); {r['personal_data']} contain personal data; "
          f"{r['scanned']} objects read; activity {r['activity']}")
    return 0


def cmd_report(store, sources, policy, args) -> int:
    db = store.db
    print(f"policy {policy.version}\n")
    print(f"{'source':<20}{'items':>6}  " + "".join(f"{lv:>13}" for lv in policy.levels)
          + f"{'personal':>10}{'superseded':>12}{'copies':>8}")
    rows = db.execute("""SELECT g.source_id, count(*),
                                count(*) FILTER (WHERE level = 'public'), count(*) FILTER (WHERE level = 'internal'),
                                count(*) FILTER (WHERE level = 'confidential'),
                                count(*) FILTER (WHERE level = 'restricted'),
                                count(*) FILTER (WHERE personal_data),
                                count(*) FILTER (WHERE version_state = 'superseded'),
                                count(*) FILTER (WHERE l.is_copy)
                         FROM item_governance g LEFT JOIN document_locations l USING (source_id, item_key)
                         GROUP BY 1 ORDER BY 1""").fetchall()
    for r in rows:
        print(f"{r[0]:<20}{r[1]:>6}  " + "".join(f"{v:>13}" for v in r[2:6]) + f"{r[6]:>10}{r[7]:>12}{r[8]:>8}")
    n_docs, n_ver = db.execute("SELECT count(DISTINCT doc_id), count(*) FROM document_versions").fetchone()
    print(f"\n{n_docs} documents, {n_ver} versions")
    decisions = db.execute("SELECT item, from_level, to_level, approved_by FROM governance_decisions "
                           "WHERE activity_id = (SELECT max(activity_id) FROM governance_decisions)").fetchall()
    for item, a, b, who in decisions:
        print(f"override applied: {item}: {a} -> {b} (approved by {who})")
    due = db.execute("SELECT count(*) FROM item_governance WHERE retention_until <= current_date").fetchone()[0]
    print(f"retention due today: {due}")
    return 0


def cmd_matrix(store, sources, policy, args) -> int:
    items = [(s, k) for s, k in EXAMPLES if load_item(store.db, s, k)]
    if not items:
        print("no example items governed yet: run `python -m spindl.ingest run --all` and `python -m spindl.govern run`")
        return 1
    users = list(policy.principals)
    print(f"{'item':<46}{'level':<13}" + "".join(f"{u[:11]:>12}" for u in users))
    for s, k in items:
        it = load_item(store.db, s, k)
        label = f"{s}:{k}"
        label = label if len(label) <= 44 else label[:41] + "..."
        flags = ("P" if it.personal_data else " ") + ("s" if it.version_state != "current" else " ")
        print(f"{label:<46}{it.level:<11}{flags}" + "".join(f"{SHORT[policy.decide(u, it).effect]:>12}" for u in users))
    print("\nP = contains personal data, s = superseded version; redact = personal data redacted, "
          "meta = metadata only, - = no access")
    return 0


def cmd_access(store, sources, policy, args) -> int:
    if args.principal not in policy.principals:
        print(f"unknown principal {args.principal}; known: {', '.join(policy.principals)}", file=sys.stderr)
        return 2
    refs = resolve_ref(store.db, args.item)
    if not refs:
        print(f"no governed item matches {args.item}", file=sys.stderr)
        return 2
    s, k = refs[0]
    it = load_item(store.db, s, k)
    d = policy.decide(args.principal, it)
    p = policy.principals[args.principal]
    print(f"{args.principal} ({p.role}) -> {s}:{k}\nlevel {it.level}, personal data {it.personal_data}, "
          f"machines {sorted(it.machines)}, assets {sorted(it.assets)}\n")
    print(f"decision: {d.effect.upper()}")
    for r in d.reasons:
        print(f"  - {r}")
    if args.show:
        print()
        if d.effect == "full":
            sha, media = store.db.execute("SELECT sha256, media_type FROM source_items WHERE source_id = ? AND "
                                          "item_key = ?", [s, k]).fetchone()
            text = "\n".join(extract_pages(store.read(sha), media))
            print(text[:args.chars])
        elif d.effect == "redacted":
            path = store.db.execute("""SELECT t.path FROM silver_texts t JOIN item_governance g
                                       ON t.raw_sha256 = g.sha256 WHERE g.source_id = ? AND g.item_key = ?
                                       ORDER BY t.created_at DESC LIMIT 1""", [s, k]).fetchone()
            from .. import paths
            print((paths.SILVER / path[0]).read_text(encoding="utf-8").replace("\f", "\n")[:args.chars])
        elif d.effect == "metadata_only":
            meta = store.db.execute("""SELECT g.doc_id, g.version_label, g.version_state, g.level, i.media_type,
                                              o.bytes, i.last_changed FROM item_governance g
                                       JOIN source_items i USING (source_id, item_key)
                                       JOIN raw_objects o ON o.sha256 = g.sha256
                                       WHERE g.source_id = ? AND g.item_key = ?""", [s, k]).fetchone()
            print(json.dumps(dict(zip(["doc_id", "version", "state", "level", "media_type", "bytes", "last_changed"],
                                      meta)), default=str, indent=1))
    return 0 if d.allowed or d.effect == "metadata_only" else 3


def cmd_pii(store, sources, policy, args) -> int:
    q = """SELECT g.source_id, g.item_key, f.entity, count(*) AS n, count(DISTINCT f.value_hash) AS distinct_values,
                  list(DISTINCT f.preview ORDER BY f.preview)[:3] AS examples, any_value(f.sensitive)
           FROM item_governance g JOIN content_scans c ON c.sha256 = g.sha256
           JOIN pii_findings f ON f.sha256 = c.sha256 AND f.scan_key = c.scan_key
           WHERE f.category = 'personal'"""
    params = []
    if args.source:
        q += " AND g.source_id = ?"
        params.append(args.source)
    rows = store.db.execute(q + " GROUP BY ALL ORDER BY 1, 2, 3", params).fetchall()
    print(f"{'item':<58}{'entity':<15}{'found':>6}{'distinct':>9}  examples (masked)")
    for s, k, e, n, dv, ex, sens in rows:
        label = f"{s}:{k}"
        label = label if len(label) <= 56 else label[:53] + "..."
        print(f"{label:<58}{e + (' *' if sens else ''):<15}{n:>6}{dv:>9}  {', '.join(ex)}")
    org = store.db.execute("SELECT count(*) FROM pii_findings WHERE category = 'organisation'").fetchone()[0]
    print(f"\n* sensitive. Values are never stored, only a keyed hash and a masked preview. "
          f"{org} organisation contacts (vendor hotlines, role mailboxes) are not personal data and not listed.")
    return 0


def cmd_versions(store, sources, policy, args) -> int:
    q = """SELECT d.doc_id, d.title, d.resolved_by, v.version_label, v.state, v.valid_from,
                  (SELECT string_agg(source_id || ':' || item_key || CASE WHEN is_copy THEN ' (copy)' ELSE '' END, ', ')
                     FROM document_locations l WHERE l.doc_id = d.doc_id AND l.sha256 = v.sha256
                     AND l.status = 'active')
           FROM documents d JOIN document_versions v USING (doc_id)"""
    params = []
    if args.doc:
        q += " WHERE d.doc_id = ?"
        params.append(args.doc)
    else:  # interesting ones: several versions or copies
        q += """ WHERE d.doc_id IN (SELECT doc_id FROM document_versions GROUP BY 1 HAVING count(*) > 1
                                    UNION SELECT doc_id FROM document_locations WHERE is_copy)"""
    for doc_id, title, how, label, state, since, where in store.db.execute(
            q + " ORDER BY 1, v.valid_from NULLS FIRST", params).fetchall():
        print(f"{doc_id:<30} {label or '-':<8} {state:<11} {str(since)[:16]:<17} {where or '(no longer in any source)'}")
    if not args.doc:
        n = store.db.execute("SELECT count(*) FROM documents").fetchone()[0]
        print(f"\n(showing documents with more than one version or copies; {n} documents in total)")
    return 0


def cmd_lineage(store, sources, policy, args) -> int:
    db = store.db
    ids = []
    refs = resolve_ref(db, args.ref)
    for s, k in refs[:1]:
        sha, doc, label = db.execute("SELECT sha256, doc_id, version_label FROM item_governance "
                                     "WHERE source_id = ? AND item_key = ?", [s, k]).fetchone()
        ids = [f"version:{doc}@{label}", f"object:{sha}"]
    if not ids:
        print(f"nothing found for {args.ref}", file=sys.stderr)
        return 2
    acts = {a: (kind, agent, code, ts) for a, kind, agent, code, ts in db.execute(
        "SELECT activity_id, kind, agent, code_version, finished_at FROM activities").fetchall()}

    def show(node: str, depth: int, direction: str, seen: set):
        if node in seen or depth > 6:
            return
        seen.add(node)
        q = ("SELECT parent_id, relation, activity_id FROM lineage WHERE child_id = ?" if direction == "up"
             else "SELECT child_id, relation, activity_id FROM lineage WHERE parent_id = ?")
        for other, rel, act in db.execute(q + " ORDER BY 1", [node]).fetchall():
            kind, agent, code, ts = acts.get(act, ("?", "?", "?", None))
            arrow = f"{rel} ->" if direction == "up" else f"<- {rel}"
            print(f"{'  ' * depth}{arrow} {other}\n{'  ' * depth}     by {kind} {act} ({agent}; code {code}; "
                  f"{str(ts)[:19]})")
            show(other, depth + 1, direction, seen)

    for node in ids:
        print(node)
        show(node, 1, "up", set())
    print(f"\nmade from object:{ids[1].split(':', 1)[1][:12]}...:")
    show(ids[1], 1, "down", set())
    return 0


def cmd_retention(store, sources, policy, args) -> int:
    as_of = args.as_of or date.today()
    rows = store.db.execute("""SELECT source_id, item_key, retention_until, retention_action FROM item_governance
                               WHERE retention_until <= ? ORDER BY retention_until, 1, 2""", [as_of]).fetchall()
    print(f"due by {as_of}: {len(rows)}")
    for s, k, until, action in rows[:args.limit]:
        print(f"  {until}  {action:<22} {s}:{k}")
    plan = store.db.execute("""SELECT retention_action, count(*), min(retention_until) FROM item_governance
                               GROUP BY 1 ORDER BY 1""").fetchall()
    print("\nretention plan:")
    for action, n, first in plan:
        print(f"  {action:<22} {n:>6} items" + (f", first due {first}" if first else ""))
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m spindl.govern", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="command", required=True)
    r = sub.add_parser("run")
    r.add_argument("--full", action="store_true", help="read every object again")
    sub.add_parser("report")
    sub.add_parser("matrix")
    a = sub.add_parser("access")
    a.add_argument("--as", dest="principal", required=True)
    a.add_argument("item")
    a.add_argument("--show", action="store_true", help="print what this principal would get to see")
    a.add_argument("--chars", type=int, default=1500)
    p = sub.add_parser("pii")
    p.add_argument("--source")
    v = sub.add_parser("versions")
    v.add_argument("doc", nargs="?")
    li = sub.add_parser("lineage")
    li.add_argument("ref")
    rt = sub.add_parser("retention")
    rt.add_argument("--as-of", type=date.fromisoformat)
    rt.add_argument("--limit", type=int, default=20)
    args = ap.parse_args(argv)

    try:
        policy = Policy.load()
    except PolicyError as e:
        print(f"policy error: {e}", file=sys.stderr)
        return 2
    sources = load_sources()
    store = RawStore()
    try:
        ensure_schema(store)
        return {"run": cmd_run, "report": cmd_report, "matrix": cmd_matrix, "access": cmd_access, "pii": cmd_pii,
                "versions": cmd_versions, "lineage": cmd_lineage, "retention": cmd_retention}[args.command](
            store, sources, policy, args)
    finally:
        store.close()


if __name__ == "__main__":
    try:
        sys.exit(main())
    except BrokenPipeError:  # output piped into head / more and closed early
        sys.exit(0)
