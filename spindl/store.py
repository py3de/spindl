"""Build and open the shared knowledge base (one DuckDB file).

    python -m spindl.store build      # create the schema and load documents, machines and assets
    python -m spindl.store info       # row counts per table
"""
from __future__ import annotations

import argparse
from pathlib import Path

import duckdb
import yaml

from . import paths
from .manifest import load_manuals


def connect(db: Path | None = None, read_only: bool = False) -> duckdb.DuckDBPyConnection:
    return duckdb.connect(str(db or paths.DB), read_only=read_only)


def create_schema(con: duckdb.DuckDBPyConnection) -> None:
    con.execute(paths.SCHEMA.read_text(encoding="utf-8"))


def load_documents(con: duckdb.DuckDBPyConnection) -> int:
    rows = [(m.doc_id, m.title, m.family, m.publisher, m.doc_type, m.language, m.edition, m.pages, m.sha256,
             m.twin_doc_id) for m in load_manuals()]
    con.execute("DELETE FROM documents")
    con.executemany("INSERT INTO documents VALUES (?,?,?,?,?,?,?,?,?,?)", rows)
    return len(rows)


def load_registry(con: duckdb.DuckDBPyConnection) -> tuple[int, int]:
    reg = yaml.safe_load(open(paths.REGISTRY, encoding="utf-8"))
    con.execute("DELETE FROM assets")
    con.execute("DELETE FROM machines")
    con.executemany("INSERT INTO machines VALUES (?,?,?)",
                    [(m["machine_id"], m["machine_type"], m.get("description")) for m in reg["machines"]])
    con.executemany("INSERT INTO assets VALUES (?,?,?,?,?,?,?,?)",
                    [(a["asset_id"], a["machine_id"], a["role"], a["product"], a.get("variant"),
                      ",".join(a["doc_ids"]), a.get("installed"), a.get("assumption", True)) for a in reg["assets"]])
    return len(reg["machines"]), len(reg["assets"])


def build(db: Path | None = None) -> dict[str, int]:
    db = db or paths.DB
    db.parent.mkdir(parents=True, exist_ok=True)
    if db.exists():
        db.unlink()  # always rebuild from sources; the file is a build product
    con = connect(db)
    create_schema(con)
    n_docs = load_documents(con)
    n_machines, n_assets = load_registry(con)
    counts = table_counts(con)
    con.close()
    return counts | {"_documents_loaded": n_docs, "_machines": n_machines, "_assets": n_assets}


def table_counts(con: duckdb.DuckDBPyConnection) -> dict[str, int]:
    tables = [r[0] for r in con.execute("SELECT table_name FROM information_schema.tables ORDER BY 1").fetchall()]
    return {t: con.execute(f'SELECT count(*) FROM "{t}"').fetchone()[0] for t in tables}


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", choices=["build", "info"])
    a = ap.parse_args()
    if a.command == "build":
        counts = build()
        print(f"built {paths.DB}")
    else:
        con = connect(read_only=True)
        counts = table_counts(con)
    for k, v in counts.items():
        if not k.startswith("_"):
            print(f"  {k:<18} {v:>7}")


if __name__ == "__main__":
    main()
