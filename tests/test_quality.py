"""Phase 0 block 3: OCR, data quality gate, data contracts, metadata model, pre-filtered candidates."""
from __future__ import annotations

import io
import json

import h5py
import numpy as np
import pytest
from fastapi.testclient import TestClient

from services.mock_erp.app import create_app
from spindl import paths
from spindl.govern.lang import detect_language
from spindl.govern.policy import Policy
from spindl.govern.run import Governor
from spindl.govern.scope import Registry
from spindl.ingest.bronze import RawStore
from spindl.ingest.catalog import load_sources
from spindl.ingest.connectors import REGISTRY
from spindl.ingest.sync import run_source
from spindl.ingest.text import extract_document
from spindl.ocr import Ocr, find_tesseract
from spindl.quality.contracts import check_csv, check_hdf5, check_json
from spindl.quality.find import candidates
from spindl.quality.gate import QualityGate, load_config, rate
from spindl.quality.metadata import Vocabulary, load_model

SCANS = paths.DEMO / "scans"
needs_tesseract = pytest.mark.skipif(find_tesseract() is None, reason="Tesseract is not installed")


def text_pdf(text: str) -> bytes:
    """A minimal one-page PDF with a real text layer (Helvetica), built by hand."""
    stream = f"BT /F1 12 Tf 72 720 Td ({text}) Tj ET".encode()
    objs = [b"<< /Type /Catalog /Pages 2 0 R >>", b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 5 0 R >> >> "
            b"/Contents 4 0 R >>",
            b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream",
            b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    out, offsets = io.BytesIO(), []
    out.write(b"%PDF-1.4\n")
    for i, o in enumerate(objs, start=1):
        offsets.append(out.tell())
        out.write(f"{i} 0 obj\n".encode() + o + b"\nendobj\n")
    xref = out.tell()
    out.write(f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode())
    for off in offsets:
        out.write(f"{off:010d} 00000 n \n".encode())
    out.write(f"trailer << /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode())
    return out.getvalue()


# --- OCR -------------------------------------------------------------------------------------------
def test_pages_with_a_text_layer_are_not_sent_to_ocr():
    ex = extract_document(text_pdf("Servo motor MS2N operating instructions, chapter 4: maintenance " * 2), "pdf",
                          ocr=Ocr())
    assert ex.error is None and not ex.info[0].needs_ocr and not ex.info[0].ocr


def test_scans_are_detected_even_without_an_ocr_engine():
    ex = extract_document((SCANS / "inspection_M03_2025-09-14.pdf").read_bytes(), "pdf", ocr=Ocr(enabled=False))
    assert ex.info[0].needs_ocr and not ex.info[0].ocr and ex.info[0].chars == 0


@needs_tesseract
def test_ocr_reads_scans_in_english_and_german():
    en = extract_document((SCANS / "inspection_M03_2025-09-14.pdf").read_bytes(), "pdf", ocr=Ocr())
    de = extract_document((SCANS / "pruefprotokoll_M01_pneumatik.pdf").read_bytes(), "pdf", ocr=Ocr())
    assert en.info[0].ocr and en.info[0].ocr_confidence > 0.8 and "Mustermann" in en.pages[0]
    assert de.info[0].ocr and de.info[0].ocr_confidence > 0.8 and "Dichtheit der Ventile" in de.pages[0]
    assert detect_language(en.pages[0]) == "en" and detect_language(de.pages[0]) == "de"


def test_a_truncated_file_is_a_finding_not_a_crash():
    ex = extract_document((SCANS / "inspection_M02_transfer_aborted.pdf").read_bytes(), "pdf", ocr=Ocr())
    assert ex.error and ex.pages == []


def test_ids_are_found_despite_ocr_confusing_0_and_o():
    machines, assets = Registry().mentioned("INSPECTION RECORD - MACHINE MO3\nAsset: MO3-SPINDLE-MOTOR")
    assert machines == {"M03"} and assets == {"M03-SPINDLE-MOTOR"}


# --- thresholds and contracts ------------------------------------------------------------------------
@pytest.mark.parametrize("value,rule,expected", [
    (0.99, {"warn_below": 1.0, "fail_below": 0.95}, "warn"), (0.90, {"warn_below": 1.0, "fail_below": 0.95}, "fail"),
    (1.0, {"warn_below": 1.0, "fail_below": 0.95}, "pass"), (0.3, {"warn_above": 0.0, "fail_above": 0.2}, "fail"),
    (None, {"warn_below": 1.0}, "pass"),
])
def test_thresholds(value, rule, expected):
    assert rate(value, rule) == expected


CSV_CONTRACT = load_config()["contracts"]["maintenance_log"]


def test_the_real_maintenance_log_meets_its_contract():
    readable, problems, facts = check_csv((paths.DEMO / "cmms" / "maintenance_log.csv").read_bytes(), CSV_CONTRACT,
                                          Registry())
    assert readable and problems == [] and facts["rows"] == 60


def test_csv_contract_violations_are_specific():
    csv = ("event_id,date,machine_id,asset_id,type,description,downtime_min,technician_id\n"
           "EV-00001,2025-01-06,M01,M01-CLAMPING,inspection,ok,0,T-01\n"
           "EV-00001,06.01.2025,M01,M02-CLAMPING,repair,ok,-5,Max\n").encode()
    _, problems, _ = check_csv(csv, CSV_CONTRACT, Registry())
    text = " | ".join(problems)
    for expected in ["not unique", "not a date", "belongs to M02, not M01", "not one of", "below 0",
                     "does not match"]:
        assert expected in text, (expected, problems)


def test_a_changed_export_format_fails_the_contract():
    _, problems, _ = check_csv(b"id;datum;anlage\n1;2025-01-01;M01\n", CSV_CONTRACT, Registry())
    assert problems and problems[0].startswith("missing columns")


def test_json_contract():
    contract = load_config()["contracts"]["erp_plm"]
    good = {"id": "WO-0001", "asset_id": "M01-CLAMPING", "type": "corrective", "status": "closed",
            "opened": "2025-01-06", "updated_at": "2026-12-01T08:00:00.000000Z"}
    assert check_json(json.dumps(good).encode(), "work-orders/WO-0001", contract, Registry())[1] == []
    bad = dict(good, asset_id="M09-UNKNOWN", status="lost")
    problems = check_json(json.dumps(bad).encode(), "work-orders/WO-0001", contract, Registry())[1]
    assert len(problems) == 2


def test_hdf5_contract(tmp_path):
    contract = load_config()["contracts"]["cnc_vibration"]
    good, flat, text = tmp_path / "good.h5", tmp_path / "flat.h5", tmp_path / "text.h5"
    with h5py.File(good, "w") as h:
        h["vibration_data"] = np.zeros((4000, 3), dtype="int64")
    with h5py.File(flat, "w") as h:
        h["vibration_data"] = np.zeros(4000)
    with h5py.File(text, "w") as h:
        h["readings"] = np.zeros((4000, 3))
    assert check_hdf5(good, contract) == (True, [], {"dtype": "int64", "rows": 4000})
    assert "1 dimensions" in check_hdf5(flat, contract)[1][0]
    assert "missing" in check_hdf5(text, contract)[1][0]
    broken = tmp_path / "broken.h5"
    broken.write_bytes(good.read_bytes()[:500])
    assert check_hdf5(broken, contract)[0] is False


# --- metadata vocabularies ---------------------------------------------------------------------------
def test_vocabularies_map_synonyms_in_english_and_german():
    v = load_model()["vocabularies"]
    products, doc_types = Vocabulary(v["products"]), Vocabulary(v["doc_types"])
    assert products.canonical("ctrlX_DRIVE") == "ctrlX DRIVE"
    assert products.mentioned("Ventilsystem AV03, Servomotor MS2N") == {"AV03-AV05", "MS2N"}
    assert doc_types.mentioned("Prüfprotokoll Pneumatik") == {"inspection_record"}
    assert doc_types.mentioned("Dienstleister Kontakte") == {"contact_list"}


# --- end to end on the demo sources -------------------------------------------------------------------
DEMO = ["work_instructions", "engineering_reports", "scanned_records", "spare_parts", "shared_drive",
        "maintenance_log"]


def _ingest(root, ocr):
    store = RawStore(root / "bronze")
    sources = load_sources()
    by_id = {s.source_id: s for s in sources}
    for sid in DEMO:
        run_source(store, by_id[sid])
    erp = by_id["erp_plm"]
    run_source(store, erp, connector=REGISTRY["rest"](erp, client=TestClient(create_app(api_key=""),
                                                                               base_url="http://erp.test")))
    Governor(store, sources, Policy.load(), silver_root=root / "silver", ocr=ocr).run()
    gate = QualityGate(store, sources, silver_root=root / "silver").run()
    return store, gate


@pytest.fixture(scope="module")
def demo(tmp_path_factory):
    store, gate = _ingest(tmp_path_factory.mktemp("q"), Ocr())
    yield store, gate
    store.close()


def routes(store) -> dict:
    return dict(store.db.execute("SELECT source_id || ':' || item_key, route FROM quality_gate").fetchall())


@needs_tesseract
def test_routes_on_the_demo_sources(demo):
    store, gate = demo
    r = routes(store)
    assert r["scanned_records:inspection_M02_transfer_aborted.pdf"] == "quarantine"
    assert r["scanned_records:inspection_M03_2025-09-14.pdf"] == "rag"
    assert r["work_instructions:WI-003_drive_fan_cleaning_revA.docx"] == "archive"      # superseded by rev B
    assert r["maintenance_log:maintenance_log.csv"] == "sql" and r["erp_plm:work-orders/WO-0001"] == "sql"
    assert gate["failed"] == [] and gate["sources"]["scanned_records"]["status"] == "warn"
    assert gate["sources"]["shared_drive"]["values"]["duplicate_rate"] == pytest.approx(0.667, abs=0.001)


@needs_tesseract
def test_personal_data_on_scans_is_found_through_ocr_and_redacted(demo):
    store, _ = demo
    personal, = store.db.execute("SELECT personal_data FROM item_governance WHERE item_key = ?",
                                 ["inspection_M03_2025-09-14.pdf"]).fetchone()
    entities = {e for (e,) in store.db.execute(
        "SELECT DISTINCT f.entity FROM pii_findings f JOIN item_governance g USING (sha256) "
        "WHERE g.item_key = 'inspection_M03_2025-09-14.pdf' AND f.category = 'personal'").fetchall()}
    assert personal and entities == {"PERSON", "PHONE_NUMBER"}


@needs_tesseract
def test_metadata_records(demo):
    store, _ = demo
    rec = dict(zip(["doc_type", "products", "language", "machines", "completeness"], store.db.execute(
        "SELECT doc_type, products, language, machines, completeness FROM item_metadata WHERE item_key = ?",
        ["pruefprotokoll_M01_pneumatik.pdf"]).fetchone()))
    assert rec == {"doc_type": "inspection_record", "products": ["AV03-AV05"], "language": "de",
                   "machines": ["M01"], "completeness": 1.0}
    copy_type, = store.db.execute("SELECT doc_type FROM item_metadata WHERE item_key = 'Ersatzteile_final_v2.xlsx'"
                                  ).fetchone()
    assert copy_type == "spare_parts_list"  # a copy inherits what its document is


@needs_tesseract
def test_candidates_are_filtered_by_metadata_gate_and_policy(demo):
    store, _ = demo
    policy = Policy.load()
    found, funnel = candidates(store.db, policy, "partner-pneumatics", product="AV03-AV05")
    keys = {c.item_key for c in found}
    assert "WI-002_av03_valve_exchange.docx" in keys and "pruefprotokoll_M01_pneumatik.pdf" in keys
    assert all(c.effect == "redacted" for c in found)
    found, _ = candidates(store.db, policy, "tech-m01-m02", doc_type="work_instruction")
    keys = {c.item_key for c in found}
    assert "WI-003_drive_fan_cleaning_revB.docx" in keys
    assert "WI-003_drive_fan_cleaning_revA.docx" not in keys          # superseded: archived, not retrieved
    found, funnel = candidates(store.db, policy, "tech-m03", doc_type="inspection_record")
    assert [c.item_key for c in found] == ["inspection_M03_2025-09-14.pdf"] and funnel["denied_by_policy"] == 1


def test_without_ocr_scans_are_quarantined_not_passed_empty(tmp_path):
    store, gate = _ingest(tmp_path, Ocr(enabled=False))
    r = routes(store)
    reasons, = store.db.execute("SELECT reasons FROM quality_gate WHERE item_key = 'inspection_M03_2025-09-14.pdf'"
                                ).fetchone()
    store.close()
    assert r["scanned_records:inspection_M03_2025-09-14.pdf"] == "quarantine"
    assert any("no OCR engine" in x for x in reasons)
    assert "scanned_records" in gate["failed"]   # a source of unreadable scans fails the gate
