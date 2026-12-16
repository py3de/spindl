"""Phase 0 block 2: provenance, identity and versioning, classification and access, personal data, retention.

The access tests are the policy written as expectations: if someone edits policy.yaml or principals.yaml in
a way that changes who sees what, CI says exactly which decision changed.
"""
from __future__ import annotations

import os
import shutil
from datetime import date
from pathlib import Path

import pytest
import yaml
from fastapi.testclient import TestClient

from services.mock_erp.app import create_app
from spindl import paths
from spindl.govern.identity import label_key, resolve
from spindl.govern.pii import Detector, mask, redact
from spindl.govern.policy import Item, Policy, PolicyError
from spindl.govern.run import Governor, load_item
from spindl.ingest.bronze import RawStore
from spindl.ingest.catalog import load_sources
from spindl.ingest.connectors import REGISTRY
from spindl.ingest.sync import run_source

DEMO_SOURCES = ["work_instructions", "engineering_reports", "spare_parts", "shared_drive", "maintenance_log"]


@pytest.fixture(scope="module")
def policy() -> Policy:
    return Policy.load()


def item(level="internal", personal=False, machines=(), assets=(), source="work_instructions", **kw) -> Item:
    machines = frozenset(machines) | frozenset(a.split("-")[0] for a in assets)
    return Item(source, "x", level, personal, machines, frozenset(assets),
                frozenset({"DEMO-PLANT-1"}) if machines else frozenset(), **kw)


# --- 0.6 access rules, as a table ---------------------------------------------------------------------
WI_M01_M02 = item("internal", True, machines=["M01", "M02"])
WI_CLAMPING = item("internal", True, assets=["M01-CLAMPING"])
RCA = item("confidential", True, assets=["M02-SPINDLE-MOTOR"], source="engineering_reports")
CONTACTS = item("restricted", True, assets=["M01-CLAMPING"], source="shared_drive")
MANUAL = item("public", False, source="manuals")
CNC_RUN = item("confidential", False, machines=["M03"], source="cnc_vibration")
LOG_ALL = item("internal", True, assets=["M01-CLAMPING", "M02-SPINDLE-DRIVE"], source="maintenance_log")
GENERAL = item("internal", False)

EXPECTED = {
    #                     tech-m01-m02 tech-m03   planner    engineer   partner     owner-maint owner-it  steward    privacy  admin
    "WI_M01_M02": ("redacted", "deny", "redacted", "redacted", "deny", "full", "redacted", "redacted", "full", "metadata_only"),
    "WI_CLAMPING": ("redacted", "deny", "redacted", "redacted", "redacted", "full", "redacted", "redacted", "full", "metadata_only"),
    "RCA": ("deny", "deny", "deny", "redacted", "deny", "full", "deny", "redacted", "full", "metadata_only"),
    "CONTACTS": ("deny", "deny", "deny", "deny", "deny", "full", "deny", "deny", "full", "metadata_only"),
    "MANUAL": ("full", "full", "full", "full", "full", "full", "full", "full", "full", "metadata_only"),
    "CNC_RUN": ("deny", "deny", "deny", "full", "deny", "deny", "full", "full", "deny", "metadata_only"),
    "LOG_ALL": ("redacted", "deny", "redacted", "redacted", "deny", "full", "redacted", "redacted", "full", "metadata_only"),
    "GENERAL": ("full", "full", "full", "full", "deny", "full", "full", "full", "full", "metadata_only"),
}
PRINCIPALS = ["tech-m01-m02", "tech-m03", "planner", "engineer", "partner-pneumatics", "owner-maintenance",
              "owner-plant-it", "steward", "privacy", "admin"]


@pytest.mark.parametrize("name", list(EXPECTED))
def test_access_matrix(policy, name):
    it = globals()[name]
    got = tuple(policy.decide(p, it).effect for p in PRINCIPALS)
    assert got == EXPECTED[name], dict(zip(PRINCIPALS, zip(got, EXPECTED[name])))


def test_every_role_has_a_principal_and_a_test(policy):
    assert {p.role for p in policy.principals.values()} == set(policy.roles)
    assert len(policy.roles) == 8


def test_decisions_explain_themselves(policy):
    d = policy.decide("tech-m03", WI_M01_M02)
    assert d.effect == "deny" and any("scoped to ['M03']" in r for r in d.reasons)
    d = policy.decide("admin", CONTACTS)
    assert any("separation of duties" in r for r in d.reasons)
    superseded = item("internal", False, machines=["M01"], version_state="superseded", current_version="B")
    assert any("current is B" in r for r in policy.decide("tech-m01-m02", superseded).reasons)


def _policy_copy(tmp_path: Path, overrides: list) -> Path:
    folder = tmp_path / "gov"
    shutil.copytree(paths.KNOWLEDGE / "governance", folder)
    (folder / "overrides.yaml").write_text(yaml.safe_dump({"overrides": overrides}), encoding="utf-8")
    return folder


@pytest.mark.parametrize("override,msg", [
    ({"approved_by": "engineer"}, "may not approve"),            # only data owners approve
    ({"approved_by": "owner-plant-it"}, "does not own"),         # and only for their own sources
    ({"reason": ""}, "reason is required"),
    ({"level": "secret"}, "unknown level"),
])
def test_overrides_need_an_owner_a_reason_and_a_valid_level(tmp_path, override, msg):
    o = {"item": "shared_drive:x.xlsx", "level": "internal", "reason": "copy of the official list",
         "approved_by": "owner-maintenance", "date": date(2026, 12, 16)} | override
    with pytest.raises(PolicyError, match=msg):
        Policy.load(_policy_copy(tmp_path, [o]))


# --- 0.7 personal data: precision cases taken from the real manuals ------------------------------------
@pytest.fixture(scope="module")
def detector(policy) -> Detector:
    return Detector(policy.data["personal_data"])


def found(detector, text):
    fs, _ = detector.analyze_pages([text])
    return [(f.entity, f.category, f.value) for f in fs]


@pytest.mark.parametrize("text", [
    "- Blanking plugs for Ø 6: material number\n2123206000\n- Blanking plugs",       # material number, not a phone
    "Maximum speed nmax min-1 5500 4300 6000 3400 4700\nThermal class",              # Luhn-valid, not a card
    "Material Leiter blanke Cu-Litze\nLeitungstyp 9X0.25 [PVC]",                    # "Leiter" = conductor
    "GSDML-Datei Available\nCertification Approved\nETHERNET/IP\nMode Adapter (Slave)",
    "Die serienmäßig gelieferte Motor-Haltebremse oder eine externe Bremse",
    "1.3.1 Sicherheitshinweise ........................................ 4",
])
def test_no_false_positives_on_technical_text(detector, text):
    assert [f for f in found(detector, text) if f[1] == "personal"] == []


def test_signatories_of_a_declaration_are_found(detector):
    text = ("Signed for and on behalf of: AVENTICS SAS\nBonneville, 25/08/2022\nOrt/Place Datum/Date "
            "Christophe Champouillon, \n Director \n Research and Development \nEric Buchet \nDirector \n")
    names = {v for e, c, v in found(detector, text) if e == "PERSON"}
    assert names == {"Christophe Champouillon", "Eric Buchet"}


def test_vendor_contacts_are_organisation_not_personal(detector):
    text = "Bosch Rexroth AG\nService hotline Tel. +49 9352 18 0\nE-mail: service@boschrexroth.com"
    fs = found(detector, text)
    assert fs and all(c == "organisation" for _, c, _ in fs)


@pytest.mark.parametrize("mail,category", [
    ("service.svc@boschrexroth.de", "organisation"), ("TechnicalService@boschrexroth-us.com", "organisation"),
    ("aventics@emerson.com", "organisation"), ("port@boschrexroth.de", "organisation"),
    ("jane.roe@boschrexroth.com", "personal"), ("otto.normal@example.org", "personal"),
])
def test_role_mailboxes_versus_named_mailboxes(detector, mail, category):
    fs = found(detector, f"Kontakt / contact: {mail}")
    assert [(e, c) for e, c, _ in fs] == [("EMAIL_ADDRESS", category)]


def test_personal_data_in_english_and_german(detector):
    en = found(detector, "Author: Erika Mustermann, maintenance engineering, Tel. +49 711 555 0100")
    de = found(detector, "Ansprechpartner: Lieschen Müller, Telefon +49 711 555 0142, lieschen.mueller@example.org")
    assert {e for e, c, _ in en if c == "personal"} == {"PERSON", "PHONE_NUMBER"}
    assert {e for e, c, _ in de if c == "personal"} == {"PERSON", "PHONE_NUMBER", "EMAIL_ADDRESS"}


def test_credit_cards_need_a_payment_context(detector):
    assert [e for e, *_ in found(detector, "Bezahlt mit Kreditkarte 4111 1111 1111 1111")] == ["CREDIT_CARD"]
    assert found(detector, "Drehzahlen 4111 1111 1111 1111 je Achse") == []


def test_tables_by_header_and_declared_columns(detector):
    rows = [["DEMO"], ["Name", "E-Mail", "Leistung"], ["Otto Normalverbraucher", "otto@example.org", "Service"]]
    assert {(f.entity, f.value) for f in detector.analyze_table(rows, {})} == {
        ("PERSON", "Otto Normalverbraucher"), ("EMAIL_ADDRESS", "otto@example.org")}
    log = [["event_id", "technician_id"], ["EV-1", "T-07"], ["EV-2", "T-03"]]
    assert [f.value for f in detector.analyze_table(log, {"technician_id": "EMPLOYEE_ID"})] == ["T-07", "T-03"]


def test_masking_and_redaction(detector):
    assert mask("Erika Mustermann") == "E**** M*********"
    assert mask("erika@example.com") == "e****@e******.com"
    text = "Author: Erika Mustermann, Tel. +49 711 555 0100. Hotline: service@boschrexroth.com"
    fs, _ = detector.analyze_pages([text])
    out = redact(text, fs)
    assert "Mustermann" not in out and "555 0100" not in out and "<PERSON>" in out
    assert "service@boschrexroth.com" in out  # organisation contacts stay


# --- 0.5 identity -------------------------------------------------------------------------------------
def test_version_labels_sort_naturally():
    assert sorted(["B", "A", "AA"], key=label_key) == ["A", "B", "AA"]
    assert sorted(["10", "08", "07"], key=label_key) == ["07", "08", "10"]


def test_edits_without_a_new_revision_label_keep_the_newest_revision_current(tmp_path, policy):
    """Revisions A and B both edited afterwards (as when the demo data changes): B's latest edit is current."""
    from docx import Document
    folder = tmp_path / "wi"
    folder.mkdir()

    def save(rev, text):
        d = Document()
        d.core_properties.title = f"WI-009 rev {rev} - Test"
        d.add_paragraph(text)
        d.save(folder / f"WI-009_rev{rev}.docx")
    from spindl.ingest.catalog import Source
    src = Source(source_id="work_instructions", name="t", kind="documents", formats=("docx",), connector="folder",
                 owner="t", licence="t", synthetic=True, refresh="daily", storage="copy",
                 config={"path": str(folder)})
    store = RawStore(tmp_path / "bronze")
    save("A", "first")
    save("B", "first")
    run_source(store, src)
    save("A", "second edit")
    save("B", "second edit")
    run_source(store, src)
    Governor(store, [src], policy, silver_root=tmp_path / "silver").run()
    rows = store.db.execute("SELECT version_label, state FROM document_versions WHERE doc_id = 'WI-009' "
                            "ORDER BY valid_from, version_label").fetchall()
    store.close()
    assert sorted(rows) == [("A", "superseded"), ("A.1", "superseded"), ("B", "superseded"), ("B.1", "current")]


def test_cnc_runs_with_the_same_file_name_are_different_documents():
    a = resolve("cnc_vibration", "data/M01/OP01/good/M01_Aug_2019_OP01_000.h5", "hdf5", "repo@abc1234:x", "s1",
                lambda: b"", {})
    b = resolve("cnc_vibration", "data/M01/OP01/bad/M01_Aug_2019_OP01_000.h5", "hdf5", "repo@abc1234:x", "s2",
                lambda: b"", {})
    assert a.doc_id != b.doc_id and a.doc_id == "cnc:M01/OP01/good/M01_Aug_2019_OP01_000"


# --- end to end on the demo sources ---------------------------------------------------------------------
@pytest.fixture(scope="module")
def governed(tmp_path_factory, policy):
    root = tmp_path_factory.mktemp("gov")
    store = RawStore(root / "bronze")
    sources = load_sources()
    by_id = {s.source_id: s for s in sources}
    for sid in DEMO_SOURCES:
        assert run_source(store, by_id[sid]).status == "ok"
    erp_app = create_app(api_key="")
    erp = by_id["erp_plm"]
    run_source(store, erp, connector=REGISTRY["rest"](erp, client=TestClient(erp_app, base_url="http://erp.test")))
    gov = Governor(store, sources, policy, silver_root=root / "silver")
    first = gov.run()
    yield {"store": store, "gov": gov, "first": first, "erp_app": erp_app, "erp": erp, "root": root}
    store.close()


def level_of(store, source, key):
    return store.db.execute("SELECT level, personal_data, version_state, reasons FROM item_governance "
                            "WHERE source_id = ? AND item_key = ?", [source, key]).fetchone()


def test_classification_of_the_demo_sources(governed):
    st = governed["store"]
    lv, personal, _, reasons = level_of(st, "engineering_reports", "RCA-2025-014_spindle_cable_damage_M02.docx")
    assert lv == "confidential" and personal and any("Classification: Confidential" in r for r in reasons)
    lv, personal, _, reasons = level_of(st, "shared_drive", "Dienstleister_Kontakte.xlsx")
    assert lv == "restricted" and any("IBAN_CODE" in r for r in reasons)
    assert level_of(st, "spare_parts", "spare_parts.xlsx")[:2] == ("internal", False)
    assert level_of(st, "maintenance_log", "maintenance_log.csv")[:2] == ("internal", True)  # pseudonymous IDs


def test_versions_and_copies(governed):
    st = governed["store"]
    assert level_of(st, "work_instructions", "WI-003_drive_fan_cleaning_revA.docx")[2] == "superseded"
    assert level_of(st, "work_instructions", "WI-003_drive_fan_cleaning_revB.docx")[2] == "current"
    copies = dict(st.db.execute("SELECT item_key, doc_id FROM document_locations WHERE is_copy").fetchall())
    assert copies == {"valve change (copy).docx": "WI-002", "Ersatzteile_final_v2.xlsx": "spare_parts:spare_parts.xlsx"}


def test_access_on_governed_items(governed, policy):
    db = governed["store"].db
    wi3 = load_item(db, "work_instructions", "WI-003_drive_fan_cleaning_revB.docx")
    assert wi3.machines == {"M01", "M02"}
    assert policy.decide("tech-m01-m02", wi3).effect == "redacted"
    assert policy.decide("tech-m03", wi3).effect == "deny"
    wi2 = load_item(db, "work_instructions", "WI-002_av03_valve_exchange.docx")
    assert wi2.assets == {"M01-CLAMPING"} and policy.decide("partner-pneumatics", wi2).effect == "redacted"
    clamp = load_item(db, "erp_plm", "assets/M01-CLAMPING")
    assert policy.decide("partner-pneumatics", clamp).effect == "full"


def test_silver_text_is_redacted_and_linked(governed):
    st, root = governed["store"], governed["root"]
    sha = st.db.execute("SELECT sha256 FROM item_governance WHERE item_key = 'Dienstleister_Kontakte.xlsx'").fetchone()[0]
    path, n = st.db.execute("SELECT path, redactions FROM silver_texts WHERE raw_sha256 = ?", [sha]).fetchone()
    text = (root / "silver" / path).read_text(encoding="utf-8")
    assert n == 12 and "Normalverbraucher" not in text and "DE89" not in text and "<IBAN_CODE>" in text
    silver = st.db.execute("SELECT silver_sha256 FROM silver_texts WHERE raw_sha256 = ?", [sha]).fetchone()[0]
    assert st.db.execute("SELECT count(*) FROM lineage WHERE child_id = ? AND parent_id = ?",
                         [f"silver:{silver}", f"object:{sha}"]).fetchone()[0] == 1
    # and the raw object goes back to the file it came from, via the ingest run
    assert st.db.execute("SELECT parent_id FROM lineage WHERE child_id = ? AND relation = 'wasDerivedFrom'",
                         [f"object:{sha}"]).fetchone()[0] == "item:shared_drive/Dienstleister_Kontakte.xlsx"


def test_values_are_never_stored(governed):
    rows = governed["store"].db.execute("SELECT preview, value_hash FROM pii_findings").fetchall()
    assert rows and not any("Mustermann" in p or "DE89" in p for p, _ in rows)


def test_second_run_reads_nothing_and_api_changes_become_versions(governed):
    gov, st = governed["gov"], governed["store"]
    assert governed["first"]["scanned"] > 0
    assert gov.run()["scanned"] == 0  # cached per object and configuration
    TestClient(governed["erp_app"]).patch("/api/v1/work-orders/WO-0002", json={"status": "open"})
    erp = governed["erp"]
    client = TestClient(governed["erp_app"], base_url="http://erp.test")
    assert run_source(st, erp, connector=REGISTRY["rest"](erp, client=client)).counts["changed"] == 1
    assert gov.run()["scanned"] == 1
    states = st.db.execute("SELECT version_label, state FROM document_versions WHERE doc_id = ? ORDER BY 1",
                           ["erp_plm:work-orders/WO-0002"]).fetchall()
    assert states == [("v1", "superseded"), ("v2", "current")]


def test_retention_plan(governed):
    rows = dict(governed["store"].db.execute(
        "SELECT item_key, retention_action FROM item_governance WHERE source_id IN ('shared_drive', 'maintenance_log', "
        "'spare_parts')").fetchall())
    assert rows["Dienstleister_Kontakte.xlsx"] == "delete"           # shared drive keeps 365 days, less than 3 years
    assert rows["maintenance_log.csv"] == "remove personal data"     # log kept 10 years, personal data 3 years
    assert rows["spare_parts.xlsx"] == "delete"


def test_overrides_are_applied_and_audited(tmp_path, governed):
    st = governed["store"]
    folder = _policy_copy(tmp_path, [{"item": "shared_drive:Ersatzteile_final_v2.xlsx", "level": "confidential",
                                      "reason": "contains negotiated prices", "approved_by": "owner-maintenance",
                                      "date": date(2026, 12, 16)}])
    gov = Governor(st, load_sources(), Policy.load(folder), silver_root=governed["root"] / "silver")
    gov.run()
    assert level_of(st, "shared_drive", "Ersatzteile_final_v2.xlsx")[0] == "confidential"
    who, = st.db.execute("SELECT approved_by FROM governance_decisions WHERE item = ?",
                         ["shared_drive:Ersatzteile_final_v2.xlsx"]).fetchone()
    assert who == "owner-maintenance"


# --- optional: precision on the real manuals (not in CI: the manuals are not in the repository) -----------
@pytest.mark.skipif(not os.getenv("SPINDL_REAL_DATA_TESTS") or not (paths.DATA / "raw" / "manuals").is_dir(),
                    reason="set SPINDL_REAL_DATA_TESTS=1 with the manuals in data/raw/manuals (about 40 s)")
def test_real_manuals_contain_exactly_the_two_signatories(detector):
    from spindl.ingest.text import extract_pages
    personal = set()
    for pdf in sorted((paths.DATA / "raw" / "manuals").glob("*.pdf")):
        fs, _ = detector.analyze_pages(extract_pages(pdf.read_bytes(), "pdf"))
        personal |= {(pdf.name, f.entity, f.value) for f in fs if f.category == "personal"}
    assert personal == {("AVENTICS_EN_AV03-05_ATEX_Valve_System.pdf", "PERSON", "Christophe Champouillon"),
                        ("AVENTICS_EN_AV03-05_ATEX_Valve_System.pdf", "PERSON", "Eric Buchet")}
