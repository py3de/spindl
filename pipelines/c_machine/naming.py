"""Parse the CNC_Machining file layout: data/<machine>/<process>/<label>/<machine>_<Mon>_<Year>_<process>_<nnn>.h5"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date
from pathlib import Path

MONTHS = {m: i for i, m in enumerate(["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"], 1)}
_NAME = re.compile(r"^(M0[1-9])_([A-Z][a-z]{2})_(\d{4})_(OP\d{2})_(\d{3})\.h5$")


@dataclass(frozen=True)
class RunRef:
    run_id: str
    machine_id: str
    process_id: str
    timeframe: str
    period_start: date
    label: str
    path: Path


def parse_run(path: Path) -> RunRef:
    """RunRef from a file path; the label comes from the parent folder (good | bad)."""
    m = _NAME.match(path.name)
    if not m:
        raise ValueError(f"not a CNC_Machining run file: {path.name}")
    machine, mon, year, process, _ = m.groups()
    if mon not in MONTHS:
        raise ValueError(f"unknown month {mon!r} in {path.name}")
    label = path.parent.name
    if label not in ("good", "bad"):
        raise ValueError(f"label folder must be good or bad, got {label!r} for {path.name}")
    if path.parent.parent.name != process or path.parent.parent.parent.name != machine:
        raise ValueError(f"folder does not match file name: {path}")
    return RunRef(path.stem, machine, process, f"{mon}_{year}", date(int(year), MONTHS[mon], 1), label, path)
