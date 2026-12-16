"""Phase 0 block 1: source catalog, connectors, immutable raw store, change detection, deduplication."""
from __future__ import annotations

import os
import stat
import subprocess
from pathlib import Path

import httpx
import pytest
from docx import Document
from fastapi.testclient import TestClient

from services.mock_erp.app import create_app
from spindl import paths
from spindl.ingest.bronze import RawStore
from spindl.ingest.catalog import CatalogError, Source, _parse, load_sources
from spindl.ingest.connectors import REGISTRY
from spindl.ingest.dedup import fingerprint_all, find_near_duplicates
from spindl.ingest.sniff import sniff, sniff_file
from spindl.ingest.sync import run_source

PDF = b"%PDF-1.4\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF\n"


def source(**kw) -> Source:
    base = dict(source_id="test", name="Test", kind="documents", formats=("pdf",), connector="folder",
                owner="tests", licence="test", synthetic=True, refresh="daily", storage="copy", config={})
    base.update(kw)
    return Source(**base)


@pytest.fixture()
def store(tmp_path):
    s = RawStore(tmp_path / "bronze")
    yield s
    s.close()


def events(store, source_id="test"):
    return [r[0] for r in store.db.execute("SELECT event FROM item_events WHERE source_id = ? ORDER BY event_at",
                                           [source_id]).fetchall()]


def items(store, source_id="test"):
    return {k: (st, sha) for k, st, sha in store.db.execute(
        "SELECT item_key, status, sha256 FROM source_items WHERE source_id = ?", [source_id]).fetchall()}


# --- 0.1 source catalog --------------------------------------------------------------------------
def test_catalog_is_valid_and_covers_all_formats():
    sources = load_sources()
    assert {s.kind for s in sources} == {"documents", "api", "database"}
    formats = {f for s in sources for f in s.formats}
    assert {"pdf", "docx", "html", "xlsx", "csv", "json"} <= formats
    assert all(s.owner and s.licence for s in sources)
    # demo data must always be marked as such
    assert {s.source_id for s in sources if s.synthetic} >= {"work_instructions", "spare_parts", "erp_plm"}
    assert not any(s.synthetic for s in sources if s.source_id in ("manuals", "cnc_vibration"))


@pytest.mark.parametrize("change,msg", [({"kind": "email"}, "kind"), ({"synthetic": None}, "synthetic"),
                                        ({"format": "mp4"}, "format"), ({"owner": ""}, "owner"),
                                        ({"classification": "secret"}, "classification"),
                                        ({"retention_days": -5}, "retention_days")])
def test_catalog_rejects_incomplete_entries(change, msg):
    d = {"source_id": "x", "name": "x", "kind": "documents", "format": "pdf", "connector": "folder",
         "owner": "o", "licence": "l", "synthetic": False, "refresh": "daily", "storage": "copy",
         "classification": "internal", "retention_days": None}
    d.update(change)
    if change.get("synthetic", 1) is None:
        del d["synthetic"]
    with pytest.raises(CatalogError, match=msg):
        _parse(d)


def test_due_logic():
    from datetime import datetime, timedelta
    now = datetime(2026, 12, 14, 12)
    daily = source(refresh="daily")
    assert daily.is_due(None, now)
    assert not daily.is_due(now - timedelta(hours=3), now)
    assert daily.is_due(now - timedelta(days=1, minutes=1), now)
    assert not source(refresh="manual").is_due(None, now)


# --- format detection ----------------------------------------------------------------------------
def test_sniff_detects_real_formats(tmp_path):
    assert sniff(PDF) == "pdf"
    assert sniff(b"\x89HDF\r\n\x1a\n" + b"\0" * 20) == "hdf5"
    assert sniff(b"\0\0\0\x20ftypisom" + b"\0" * 20) == "video"
    assert sniff(b"<!DOCTYPE html><html><body>x</body></html>") == "html"
    assert sniff(b'{"a": 1}') == "json"
    assert sniff(b"# comment\na,b\n1,2\n") == "csv"
    doc = tmp_path / "a.docx"
    Document().save(doc)
    assert sniff_file(doc) == "docx"
    assert sniff_file(paths.DEMO / "spare_parts" / "spare_parts.xlsx") == "xlsx"


# --- 0.2 + 0.3 folder ingestion, change detection, immutability -----------------------------------
def test_folder_lifecycle_new_unchanged_changed_deleted(store, tmp_path):
    folder = tmp_path / "share"
    folder.mkdir()
    (folder / "a.pdf").write_bytes(PDF)
    (folder / "b.pdf").write_bytes(PDF + b"b")
    src = source(config={"path": str(folder), "include": ["*.pdf"]})

    r = run_source(store, src)
    assert (r.status, r.counts["new"]) == ("ok", 2)
    old_sha = items(store)["a.pdf"][1]

    r = run_source(store, src)
    assert r.counts["unchanged"] == 2 and r.counts["new"] == 0

    (folder / "a.pdf").write_bytes(PDF + b"edited")
    (folder / "b.pdf").unlink()
    r = run_source(store, src)
    assert (r.counts["changed"], r.counts["deleted"]) == (1, 1)
    now = items(store)
    assert now["b.pdf"][0] == "deleted"
    assert now["a.pdf"][1] != old_sha
    # immutability: the old version is still stored, read-only, and nothing was overwritten
    old = store.object_path(old_sha)
    assert old.exists() and not old.stat().st_mode & stat.S_IWUSR
    assert events(store) == ["new", "new", "changed", "deleted"]
    assert store.verify()["corrupted"] == []


def test_unchanged_files_are_not_read_again(store, tmp_path, monkeypatch):
    folder = tmp_path / "share"
    folder.mkdir()
    (folder / "a.pdf").write_bytes(PDF)
    src = source(config={"path": str(folder)})
    run_source(store, src)
    monkeypatch.setattr(RawStore, "put_file", lambda *a, **k: pytest.fail("unchanged file was read again"))
    assert run_source(store, src).counts["unchanged"] == 1


def test_wrong_format_is_rejected_and_not_stored(store, tmp_path):
    folder = tmp_path / "share"
    folder.mkdir()
    (folder / "EDGE Edition.pdf").write_bytes(b"\0\0\0\x20ftypisom" + b"\0" * 100)  # a video named .pdf
    r = run_source(store, source(config={"path": str(folder)}))
    assert r.counts["rejected"] == 1
    assert items(store)["EDGE Edition.pdf"] == ("rejected", None)
    assert store.db.execute("SELECT count(*) FROM raw_objects").fetchone()[0] == 0


def test_missing_folder_is_recorded_as_unavailable(store, tmp_path):
    r = run_source(store, source(config={"path": str(tmp_path / "nope")}))
    assert r.status == "unavailable"
    assert store.db.execute("SELECT status FROM ingest_runs").fetchone()[0] == "unavailable"


def test_identical_content_from_two_sources_is_stored_once(store, tmp_path):
    for name in ("a", "b"):
        (tmp_path / name).mkdir()
        (tmp_path / name / f"{name}.pdf").write_bytes(PDF)
        run_source(store, source(source_id=name, config={"path": str(tmp_path / name)}))
    assert store.db.execute("SELECT count(*) FROM raw_objects").fetchone()[0] == 1
    (copies,) = store.db.execute("SELECT copies FROM exact_duplicates").fetchone()
    assert copies == 2


def test_git_files_use_blob_ids_and_reference_storage(store, tmp_path):
    repo = tmp_path / "repo"
    (repo / "data").mkdir(parents=True)
    (repo / "data" / "run.h5").write_bytes(b"\x89HDF\r\n\x1a\n" + b"\1" * 64)
    git = ["git", "-C", str(repo), "-c", "user.email=t@t", "-c", "user.name=t"]
    subprocess.run(git[:3] + ["init", "-q"], check=True)
    subprocess.run(git + ["add", "."], check=True)
    subprocess.run(git + ["commit", "-qm", "x"], check=True)
    src = source(formats=("hdf5",), connector="git_files", storage="reference",
                 config={"path": str(repo), "include": ["data/**/*.h5"], "repository": "https://example/repo"})
    assert run_source(store, src).counts["new"] == 1
    hint, origin = store.db.execute("SELECT version_hint, origin FROM source_items").fetchone()
    assert hint.startswith("git:") and "@" in origin
    storage, = store.db.execute("SELECT storage FROM raw_objects").fetchone()
    assert storage == "reference" and not any(store.objects.rglob("*/*"))  # registered, not copied


# --- REST: incremental sync against the mock ERP ---------------------------------------------------
@pytest.fixture()
def erp():
    app = create_app(api_key="secret")
    src = source(source_id="erp", kind="api", formats=("json",), connector="rest",
                 config={"collections": ["assets", "work-orders"], "page_size": 7,
                         "base_url_default": "http://erp.test", "api_key_env": "TEST_ERP_KEY"})
    return app, src


def rest_connector(app, src):
    return REGISTRY["rest"](src, client=TestClient(app, base_url="http://erp.test"))


def test_rest_requires_the_api_key_from_the_environment(store, erp, monkeypatch):
    app, src = erp
    monkeypatch.delenv("TEST_ERP_KEY", raising=False)
    assert run_source(store, src, connector=rest_connector(app, src)).status == "error"
    monkeypatch.setenv("TEST_ERP_KEY", "secret")
    assert run_source(store, src, connector=rest_connector(app, src)).status == "ok"


def test_rest_full_then_incremental_changes_and_deletes(store, erp, monkeypatch):
    monkeypatch.setenv("TEST_ERP_KEY", "secret")
    app, src = erp
    client = TestClient(app, base_url="http://erp.test", headers={"X-API-Key": "secret"})
    r = run_source(store, src, connector=rest_connector(app, src))
    assert r.mode == "full" and r.counts["new"] == 43  # 13 assets + 30 work orders, over several pages

    r = run_source(store, src, connector=rest_connector(app, src))
    assert r.mode == "incremental" and r.counts["seen"] == 0  # nothing changed, nothing transferred

    client.patch("/api/v1/work-orders/WO-0003", json={"status": "open"})
    client.delete("/api/v1/assets/M03-CLAMPING")
    r = run_source(store, src, connector=rest_connector(app, src))
    assert (r.counts["changed"], r.counts["deleted"], r.counts["seen"]) == (1, 1, 2)
    assert items(store, "erp")["assets/M03-CLAMPING"][0] == "deleted"

    r = run_source(store, src, full=True, connector=rest_connector(app, src))
    assert r.mode == "full" and r.counts["unchanged"] == 42


# --- web pages: robots.txt and conditional requests ------------------------------------------------
def web_connector(src, pages: dict, robots: str = ""):
    calls = []

    def handler(req: httpx.Request) -> httpx.Response:
        calls.append(req)
        if req.url.path == "/robots.txt":
            return httpx.Response(200, text=robots)
        html, etag = pages[str(req.url)]
        if req.headers.get("if-none-match") == etag:
            return httpx.Response(304)
        return httpx.Response(200, content=html, headers={"etag": etag, "content-type": "text/html"})
    conn = REGISTRY["web"](src, client=httpx.Client(transport=httpx.MockTransport(handler)))
    return conn, calls


def test_web_uses_etags_and_respects_robots(store):
    url = "https://vendor.test/product"
    src = source(formats=("html",), connector="web", config={"urls": [url]})
    pages = {url: (b"<!DOCTYPE html><html><body>Servo motor</body></html>", '"v1"')}

    conn, _ = web_connector(src, pages)
    assert run_source(store, src, connector=conn).counts["new"] == 1
    conn, calls = web_connector(src, pages)
    assert run_source(store, src, connector=conn).counts["unchanged"] == 1
    assert calls[-1].headers["if-none-match"] == '"v1"'  # answered with 304, page not downloaded again

    pages[url] = (b"<!DOCTYPE html><html><body>Servo motor, new data</body></html>", '"v2"')
    conn, _ = web_connector(src, pages)
    assert run_source(store, src, connector=conn).counts["changed"] == 1

    blocked = source(source_id="blocked", formats=("html",), connector="web", config={"urls": [url]})
    conn, _ = web_connector(blocked, pages, robots="User-agent: *\nDisallow: /")
    r = run_source(store, blocked, connector=conn)
    assert r.counts["failed"] == 1 and r.status == "partial"


# --- 0.9 deduplication -----------------------------------------------------------------------------
def write_docx(path: Path, steps: list[str]) -> None:
    d = Document()
    d.add_heading("Drive cabinet: clean drive fans and heat sinks", 1)
    for s in steps:
        d.add_paragraph(s)
    d.save(path)


def test_near_duplicates_found_unrelated_documents_not(store, tmp_path):
    steps = [f"Step {i}: carry out maintenance action number {i} on the drive cabinet carefully" for i in range(12)]
    folder = tmp_path / "wi"
    folder.mkdir()
    write_docx(folder / "revA.docx", steps)
    write_docx(folder / "revB.docx", steps + ["Check the cabinet filter mats and replace them if clogged"])
    write_docx(folder / "other.docx", [f"Pneumatic valve {i} exchange with new seal kit and leak test" for i in range(12)])
    run_source(store, source(formats=("docx",), config={"path": str(folder)}))
    assert fingerprint_all(store) == 3
    pairs = find_near_duplicates(store, threshold=0.7)
    keys = {store.db.execute("SELECT item_key FROM source_items WHERE sha256 = ?", [s]).fetchone()[0]
            for a, b, _ in pairs for s in (a, b)}
    assert keys == {"revA.docx", "revB.docx"}


def test_demo_sources_contain_the_intended_duplicates(store):
    for sid in ("work_instructions", "spare_parts", "shared_drive"):
        src = next(s for s in load_sources() if s.source_id == sid)
        assert run_source(store, src).status == "ok"
    assert store.db.execute("SELECT count(*) FROM exact_duplicates").fetchone()[0] == 2
    fingerprint_all(store)
    assert len(find_near_duplicates(store)) == 1  # WI-003 revision A and B


def test_verify_detects_tampering(store, tmp_path):
    (tmp_path / "f").mkdir()
    (tmp_path / "f" / "a.pdf").write_bytes(PDF)
    run_source(store, source(config={"path": str(tmp_path / "f")}))
    (sha,) = store.db.execute("SELECT sha256 FROM raw_objects").fetchone()
    p = store.object_path(sha)
    os.chmod(p, stat.S_IWUSR | stat.S_IRUSR)
    p.write_bytes(b"tampered")
    assert store.verify()["corrupted"] == [sha]


def test_secrets_are_not_in_the_catalog():
    text = paths.SOURCES.read_text(encoding="utf-8").lower()
    assert "api_key:" not in text and "password" not in text and "token:" not in text
