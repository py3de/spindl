"""Generate the SYNTHETIC demo sources in data/demo/ (committed to the repo).

The real sources (manuals, vendor web pages, CNC vibration data) cannot cover every enterprise format, so
these stand in for what a plant would also have: work instructions (DOCX), a spare-parts list (XLSX), a
maintenance-log export from the CMMS (CSV) and the ERP/PLM records behind the mock REST API (JSON).

Every file says it is synthetic, and the source catalog marks these sources `synthetic: true`. Asset IDs
come from knowledge/registry.yaml, document references from data/manifests/manuals.yaml; no technical
values are invented, the instructions point to the manuals instead.

    python scripts/make_demo_data.py
"""
from __future__ import annotations

import csv
import json
import random
import shutil
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import yaml
from docx import Document
from openpyxl import Workbook

ROOT = Path(__file__).resolve().parent.parent
DEMO = ROOT / "data" / "demo"
BANNER = "SYNTHETIC DEMO DATA - generated for the Spindl portfolio project, not a real plant document."
FIXED = datetime(2026, 12, 1, 8, 0, tzinfo=timezone.utc)

INSTRUCTIONS = [
    {
        "id": "WI-001", "rev": "A", "file": "WI-001_spindle_motor_cable_check.docx",
        "title": "Spindle motor: check power and encoder cable connections",
        "scope": "Machines M01, M02, M03 - spindle motor MS2N (assets M0x-SPINDLE-MOTOR)",
        "refs": ["R911347581 (MS2N operating instructions, EN)", "R911339032 (HCS04 drive, EN)"],
        "steps": [
            "Switch off the machine and secure it against restarting (lockout/tagout).",
            "Wait for the discharge time stated on the drive and in the drive manual before touching connections.",
            "Check the single-cable connector on the motor for damage, contamination and correct locking.",
            "Check the cable routing for kinks and chafing along the drag chain.",
            "Record findings in the CMMS with the asset ID; replace damaged cables per the motor manual.",
        ],
        "author": "Erika Mustermann, maintenance engineering, Tel. +49 711 555 0100",
    },
    {
        "id": "WI-002", "rev": "A", "file": "WI-002_av03_valve_exchange.docx",
        "title": "Clamping pneumatics: exchange a valve on the AV03 valve system",
        "scope": "Machine M01 - workpiece clamping (asset M01-CLAMPING)",
        "refs": ["R412018507 (AV03/AV05 assembly instructions)"],
        "steps": [
            "Move the clamping to a safe state and depressurise the valve system.",
            "Switch off the electrical supply of the valve system.",
            "Remove the valve as described in the assembly instructions; keep the seal.",
            "Fit the new valve with the seal and tighten the screws to the torque in the instructions.",
            "Restore air and power, run a clamping cycle and check for leaks.",
        ],
        "author": "Erika Mustermann, maintenance engineering, Tel. +49 711 555 0100",
    },
    {
        "id": "WI-003", "rev": "A", "file": "WI-003_drive_fan_cleaning_revA.docx",
        "title": "Drive cabinet: clean drive fans and heat sinks",
        "scope": "Machines M01, M02 - HCS01 and HCS04 drives",
        "refs": ["R911339012 (HCS01 drive, EN)", "R911339032 (HCS04 drive, EN)"],
        "steps": [
            "Switch off the machine and secure it against restarting (lockout/tagout).",
            "Wait for the discharge time stated on the drive before opening the cabinet.",
            "Remove dust from fans and heat sinks with dry, oil-free compressed air.",
            "Check that the fans turn freely; replace noisy or blocked fans.",
            "Close the cabinet and record the cleaning in the CMMS.",
        ],
        "author": "Erika Mustermann, maintenance engineering, Tel. +49 711 555 0100",
    },
]
# Revision B of WI-003: one added step. A near-duplicate of rev A on purpose (dedup and, later, versioning).
REV_B = dict(INSTRUCTIONS[2], rev="B", file="WI-003_drive_fan_cleaning_revB.docx")
REV_B["steps"] = REV_B["steps"][:4] + ["Check the cabinet filter mats and replace them if they are clogged."] \
    + REV_B["steps"][4:]


def write_instruction(wi: dict, path: Path) -> None:
    doc = Document()
    doc.core_properties.author = "Spindl demo generator"
    doc.core_properties.title = f"{wi['id']} rev {wi['rev']} - {wi['title']}"
    doc.core_properties.created = doc.core_properties.modified = FIXED.replace(tzinfo=None)
    doc.add_paragraph(BANNER)
    doc.add_heading(f"{wi['id']} - {wi['title']}", level=1)
    t = doc.add_table(rows=0, cols=2)
    for k, v in [("Document", wi["id"]), ("Revision", wi["rev"]), ("Scope", wi["scope"]),
                 ("Author", wi["author"])]:
        row = t.add_row().cells
        row[0].text, row[1].text = k, v
    doc.add_heading("References", level=2)
    for r in wi["refs"]:
        doc.add_paragraph(r, style="List Bullet")
    doc.add_heading("Steps", level=2)
    for s in wi["steps"]:
        doc.add_paragraph(s, style="List Number")
    doc.save(path)


REPORT = {
    "id": "RCA-2025-014", "rev": "A", "file": "RCA-2025-014_spindle_cable_damage_M02.docx",
    "title": "Root cause analysis: repeated spindle stops on machine M02",
    "classification": "Confidential",
    "author": "Max Mustermann, reliability engineering, Tel. +49 711 555 0123",
    "summary": [
        "Machine M02 stopped three times within two weeks with a spindle drive fault (asset M02-SPINDLE-DRIVE).",
        "Inspection found chafing on the spindle motor power cable in the drag chain (asset M02-SPINDLE-MOTOR).",
        "Root cause: the cable was routed outside its guide after a previous repair.",
        "Actions: re-route and replace the cable per WI-001, add a cable-routing check to the preventive plan.",
    ],
}

# Freelance service technicians (sole traders): names, contact data and bank details, so the shared drive
# holds one file with sensitive personal data. The IBANs are the published documentation examples.
CONTRACTORS = [
    ("Otto Normalverbraucher", "otto.normal@example.org", "+49 711 555 0141", "DE89 3704 0044 0532 0130 00"),
    ("Lieschen Müller", "lieschen.mueller@example.org", "+49 711 555 0142", "DE02 1203 0000 0000 2020 51"),
    ("John Doe", "john.doe@example.net", "+43 1 555 0143", "AT61 1904 3002 3457 3201"),
]


def write_report(r: dict, path: Path) -> None:
    doc = Document()
    doc.core_properties.author = "Spindl demo generator"
    doc.core_properties.title = f"{r['id']} rev {r['rev']} - {r['title']}"
    doc.core_properties.created = doc.core_properties.modified = FIXED.replace(tzinfo=None)
    doc.add_paragraph(BANNER)
    doc.add_paragraph(f"Classification: {r['classification']}")
    doc.add_heading(f"{r['id']} - {r['title']}", level=1)
    doc.add_paragraph(f"Author: {r['author']}")
    doc.add_heading("Findings", level=2)
    for line in r["summary"]:
        doc.add_paragraph(line, style="List Bullet")
    doc.save(path)


def write_contractors(path: Path) -> None:
    wb = Workbook()
    ws = wb.active
    ws.title = "contractors"
    ws.append([BANNER])
    ws.append(["Name", "E-Mail", "Telefon", "IBAN", "Leistung"])
    for name, mail, phone, iban in CONTRACTORS:
        ws.append([name, mail, phone, iban, "Service technician, pneumatics (asset M01-CLAMPING)"])
    wb.properties.creator = "Spindl demo generator"
    wb.properties.created = wb.properties.modified = FIXED.replace(tzinfo=None)
    wb.save(path)


# Scanned paper records: images of text only, no text layer, so only OCR can read them. Both carry a person's
# name, so OCR text must reach the personal-data scan. A third file is a scan cut off mid-transfer.
SCANS = [
    ("inspection_M03_2025-09-14.pdf", [
        BANNER[:60], BANNER[60:],
        "",
        "INSPECTION RECORD - MACHINE M03",
        "Asset: M03-SPINDLE-MOTOR (MS2N servo motor)",
        "Date: 2025-09-14   Shift: early",
        "Inspector: Max Mustermann, Tel. +49 711 555 0133",
        "",
        "1. Power connector locked and undamaged ......... OK",
        "2. Encoder cable routing in drag chain .......... OK",
        "3. Motor housing temperature by hand ............ OK",
        "4. Unusual noise at 3000 rpm .................... none",
        "",
        "Result: no findings. Next inspection in 6 months.",
    ]),
    ("pruefprotokoll_M01_pneumatik.pdf", [
        "SYNTHETISCHE DEMODATEN - kein echtes Dokument.",
        "",
        "PRUEFPROTOKOLL PNEUMATIK - MASCHINE M01",
        "Anlage: M01-CLAMPING (Ventilsystem AV03)",
        "Datum: 2025-10-02",
        "Pruefer: Erika Mustermann, Telefon +49 711 555 0100",
        "",
        "1. Dichtheit der Ventile geprueft ............... in Ordnung",
        "2. Spanndruck am Werkstueck gemessen ............ in Ordnung",
        "3. Schalldaempfer verschmutzt ................... gereinigt",
        "",
        "Ergebnis: Anlage freigegeben.",
    ]),
]
FONT_CANDIDATES = ["/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", "C:/Windows/Fonts/arial.ttf",
                   "/Library/Fonts/Arial.ttf", "/System/Library/Fonts/Supplemental/Arial.ttf"]


def write_scan(lines: list[str], path: Path, seed: int) -> None:
    """An A4 page at 200 dpi, slightly rotated, grey and noisy, saved as an image-only PDF."""
    import numpy as np
    from PIL import Image, ImageDraw, ImageFilter, ImageFont
    font_path = next((f for f in FONT_CANDIDATES if Path(f).exists()), None)
    font = ImageFont.truetype(font_path, 34) if font_path else ImageFont.load_default(size=34)
    img = Image.new("L", (1654, 2339), 245)
    draw = ImageDraw.Draw(img)
    y = 180
    for line in lines:
        draw.text((150, y), line, fill=25, font=font)
        y += 62
    rng = np.random.default_rng(seed)
    img = img.rotate(0.7, resample=Image.BICUBIC, fillcolor=245).filter(ImageFilter.GaussianBlur(0.6))
    arr = np.asarray(img, dtype=np.int16) + rng.normal(0, 9, (img.height, img.width)).astype(np.int16)
    Image.fromarray(np.clip(arr, 0, 255).astype("uint8")).save(path, "PDF", resolution=200)


def write_spare_parts(assets: list[dict], path: Path, rng: random.Random) -> None:
    wb = Workbook()
    ws = wb.active
    ws.title = "spare_parts"
    ws.append([BANNER])
    ws.append(["part_no", "description", "product", "asset_id", "qty_on_hand", "min_qty", "lead_time_days"])
    parts = {"spindle_motor": ["power cable", "encoder cable", "shaft seal"],
             "drive": ["fan unit", "control panel"], "axis_drive": ["fan unit"],
             "axis_motor": ["motor cable"], "pneumatics": ["valve", "seal kit", "silencer"]}
    n = 1
    for a in assets:
        for p in parts[a["role"]]:
            ws.append([f"DEMO-SP-{n:04d}", f"{a['product']} {p}", a["product"], a["asset_id"],
                       rng.randint(0, 6), rng.randint(1, 2), rng.choice([5, 10, 20, 40])])
            n += 1
    wb.properties.creator = "Spindl demo generator"
    wb.properties.created = wb.properties.modified = FIXED.replace(tzinfo=None)
    wb.save(path)


def maintenance_events(assets: list[dict], rng: random.Random) -> list[dict]:
    texts = {"inspection": "Visual inspection, no findings", "preventive": "Cleaning per work instruction",
             "corrective": "Unplanned stop, component checked and reset"}
    rows, day = [], date(2025, 1, 6)
    for i in range(60):
        a = rng.choice(assets)
        kind = rng.choices(list(texts), weights=[5, 3, 2])[0]
        rows.append({"event_id": f"EV-{i + 1:05d}", "date": day.isoformat(), "machine_id": a["machine_id"],
                     "asset_id": a["asset_id"], "type": kind, "description": texts[kind],
                     "downtime_min": 0 if kind == "inspection" else rng.choice([15, 30, 45, 90, 180]),
                     "technician_id": f"T-{rng.randint(1, 8):02d}"})
        day += timedelta(days=rng.randint(2, 9))
    return rows


def write_csv(rows: list[dict], path: Path) -> None:
    with open(path, "w", newline="", encoding="utf-8") as f:
        f.write(f"# {BANNER}\n")
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)


def erp_seed(assets: list[dict], events: list[dict]) -> dict:
    ts = FIXED.strftime("%Y-%m-%dT%H:%M:%S.%fZ")  # same format as the API's updates, so strings sort by time
    erp_assets = [{"id": a["asset_id"], "machine_id": a["machine_id"], "product": a["product"],
                   "role": a["role"], "status": "in_service", "updated_at": ts} for a in assets]
    orders = [{"id": f"WO-{i + 1:04d}", "asset_id": e["asset_id"], "type": e["type"], "status": "closed",
               "opened": e["date"], "work_instruction": "WI-003" if e["type"] == "preventive" else None,
               "updated_at": ts} for i, e in enumerate(e for e in events if e["type"] != "inspection")]
    return {"_note": BANNER, "assets": erp_assets, "work_orders": orders}


def main() -> None:
    assets = yaml.safe_load(open(ROOT / "knowledge" / "registry.yaml", encoding="utf-8"))["assets"]
    rng = random.Random(42)
    if DEMO.exists():
        shutil.rmtree(DEMO)
    for sub in ["work_instructions", "engineering_reports", "spare_parts", "cmms", "erp", "shared_drive", "scans"]:
        (DEMO / sub).mkdir(parents=True)
    for wi in INSTRUCTIONS + [REV_B]:
        write_instruction(wi, DEMO / "work_instructions" / wi["file"])
    write_report(REPORT, DEMO / "engineering_reports" / REPORT["file"])
    write_spare_parts(assets, DEMO / "spare_parts" / "spare_parts.xlsx", rng)
    events = maintenance_events(assets, rng)
    write_csv(events, DEMO / "cmms" / "maintenance_log.csv")
    (DEMO / "erp" / "seed.json").write_text(json.dumps(erp_seed(assets, events), indent=1), encoding="utf-8")
    # A shared drive where people saved copies under other names: exact duplicates on purpose.
    shutil.copy2(DEMO / "work_instructions" / INSTRUCTIONS[1]["file"], DEMO / "shared_drive" / "valve change (copy).docx")
    shutil.copy2(DEMO / "spare_parts" / "spare_parts.xlsx", DEMO / "shared_drive" / "Ersatzteile_final_v2.xlsx")
    write_contractors(DEMO / "shared_drive" / "Dienstleister_Kontakte.xlsx")
    for i, (name, lines) in enumerate(SCANS):
        write_scan(lines, DEMO / "scans" / name, seed=i)
    whole = (DEMO / "scans" / SCANS[0][0]).read_bytes()  # a transfer that broke off: the first 40 % of a scan
    (DEMO / "scans" / "inspection_M02_transfer_aborted.pdf").write_bytes(whole[: len(whole) * 2 // 5])
    (DEMO / "README.md").write_text(
        f"# Demo sources\n\n{BANNER}\n\nRegenerate with `python scripts/make_demo_data.py`. "
        "See knowledge/sources.yaml for how each folder is catalogued.\n", encoding="utf-8")
    print(f"wrote {sum(1 for _ in DEMO.rglob('*') if _.is_file())} files to {DEMO.relative_to(ROOT)}",
          file=sys.stderr)


if __name__ == "__main__":
    main()
