import re

import duckdb
import yaml

from spindl import paths
from spindl.manifest import load_manuals
from spindl.store import build


def schema_columns() -> dict[str, list[str]]:
    con = duckdb.connect()
    con.execute(paths.SCHEMA.read_text())
    rows = con.execute("SELECT table_name, column_name FROM information_schema.columns ORDER BY table_name, ordinal_position").fetchall()
    out: dict[str, list[str]] = {}
    for t, c in rows:
        out.setdefault(t, []).append(c)
    return out


def test_build_loads_documents_machines_assets(tmp_path):
    counts = build(tmp_path / "k.duckdb")
    assert counts["documents"] == 25
    assert counts["machines"] == 3
    assert counts["assets"] >= 9
    for t in ("specs", "faults", "maintenance_rules", "safety_conditions", "runs", "run_features"):
        assert counts[t] == 0  # filled by the pipelines in later phases


def test_catalog_describes_every_column_and_nothing_else():
    cat = yaml.safe_load(open(paths.CATALOG))["tables"]
    schema = schema_columns()
    assert set(cat) == set(schema)
    for table, cols in schema.items():
        assert set(cat[table]["columns"]) == set(cols), table
        assert cat[table]["description"] and cat[table]["synonyms"], table


def test_registry_refers_only_to_known_manuals_and_machines():
    reg = yaml.safe_load(open(paths.REGISTRY))
    docs = {m.doc_id: m for m in load_manuals()}
    machines = {m["machine_id"] for m in reg["machines"]}
    for a in reg["assets"]:
        assert a["machine_id"] in machines
        for d in a["doc_ids"]:
            assert d in docs, (a["asset_id"], d)
            assert docs[d].product == a["product"], (a["asset_id"], d)
    for m in machines:  # every machine needs a spindle motor for the combined questions
        assert any(a["machine_id"] == m and a["role"] == "spindle_motor" for a in reg["assets"])


def test_registry_is_marked_as_assumption(tmp_path):
    db = tmp_path / "k.duckdb"
    build(db)
    con = duckdb.connect(str(db), read_only=True)
    assert con.execute("SELECT bool_and(assumption) FROM assets").fetchone()[0] is True
    assert "DEMO ASSUMPTION" in paths.REGISTRY.read_text()


def test_language_twins_are_mutual_and_same_product():
    docs = {m.doc_id: m for m in load_manuals()}
    twins = [m for m in docs.values() if m.twin_doc_id]
    assert len(twins) == 16
    for m in twins:
        t = docs[m.twin_doc_id]
        assert t.twin_doc_id == m.doc_id and t.product == m.product and {t.language, m.language} == {"de", "en"}


def test_manifest_ids_and_checksums_are_unique_and_well_formed():
    ms = load_manuals()
    assert len({m.doc_id for m in ms}) == len(ms) == 25
    assert len({m.sha256 for m in ms}) == len(ms)
    assert all(re.fullmatch(r"[0-9a-f]{64}", m.sha256) for m in ms)
