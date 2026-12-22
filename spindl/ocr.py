"""OCR for scanned pages with Tesseract (Phase 0.8).

A page needs OCR when it has (almost) no text layer but an image covering most of it: that is what a scan
looks like. Drawing pages with vector graphics, or a blank page, are not sent to OCR. On the 1,968 pages of
the real manuals this rule triggers for none (all have a text layer), and for every page of a scanned PDF.

Tesseract is optional. Without it, such pages are reported as "needs OCR" and the quality gate quarantines the
document instead of letting it pass silently with no text. With it, each page is rendered at 300 dpi, read
with German and English, and Tesseract's word confidences are averaged into a page confidence (0-1).

The Tesseract binary is found on PATH, in SPINDL_TESSERACT, or in the default Windows install folders.
SPINDL_OCR=off switches OCR off (to see how the gate treats scans without it).
"""
from __future__ import annotations

import csv
import io
import os
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

MIN_TEXT_CHARS = 50          # fewer characters than this on a page counts as "little text"
SCAN_IMAGE_COVERAGE = 0.5    # images covering at least half the page: a scan
DPI = 300
WINDOWS_PATHS = [Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Tesseract-OCR" / "tesseract.exe",
                 Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "Tesseract-OCR" / "tesseract.exe"]


@dataclass
class OcrPage:
    text: str
    confidence: float        # mean word confidence, 0-1
    words: int


@lru_cache(maxsize=1)
def find_tesseract() -> str | None:
    env = os.getenv("SPINDL_TESSERACT")
    if env:
        return env if Path(env).exists() else None
    found = shutil.which("tesseract")
    if found:
        return found
    return next((str(p) for p in WINDOWS_PATHS if p.exists()), None)


class Ocr:
    """Thin wrapper around the tesseract command line (no extra Python package needed)."""

    def __init__(self, binary: str | None = None, languages: tuple[str, ...] = ("deu", "eng"),
                 enabled: bool | None = None):
        if enabled is None:
            enabled = os.getenv("SPINDL_OCR", "on").lower() not in ("off", "0", "false", "no")
        self.binary = (binary or find_tesseract()) if enabled else None
        self.languages = languages
        self.available = bool(self.binary)
        self.version = self._version() if self.available else None
        if self.available:
            have = self._langs()
            self.languages = tuple(lang for lang in languages if lang in have) or ("eng",)

    def _run(self, *args: str, input_path: str | None = None) -> str:
        cmd = [self.binary] + ([input_path] if input_path else []) + list(args)
        return subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                              check=True).stdout

    def _version(self) -> str:
        out = subprocess.run([self.binary, "--version"], capture_output=True, text=True).stdout or ""
        return (out.splitlines() or ["tesseract"])[0].strip()

    def _langs(self) -> set[str]:
        out = subprocess.run([self.binary, "--list-langs"], capture_output=True, text=True).stdout
        return {ln.strip() for ln in out.splitlines()[1:] if ln.strip()}

    def describe(self) -> str:
        return f"{self.version} ({'+'.join(self.languages)})" if self.available else "none"

    def read_png(self, png: bytes) -> OcrPage:
        """OCR one page image; returns text (lines in reading order) and the mean word confidence."""
        with tempfile.TemporaryDirectory() as tmp:
            img = Path(tmp) / "page.png"
            img.write_bytes(png)
            tsv = self._run("stdout", "-l", "+".join(self.languages), "--psm", "3", "tsv", input_path=str(img))
        lines: dict[tuple, list[str]] = {}
        confs = []
        for row in csv.DictReader(io.StringIO(tsv), delimiter="\t", quoting=csv.QUOTE_NONE):
            word = (row.get("text") or "").strip()
            try:
                conf = float(row.get("conf", -1))
            except ValueError:
                conf = -1
            if word and conf >= 0:
                lines.setdefault((row["block_num"], row["par_num"], row["line_num"]), []).append(word)
                confs.append(conf)
        text = "\n".join(" ".join(ws) for ws in lines.values())
        return OcrPage(text, round(sum(confs) / len(confs) / 100, 3) if confs else 0.0, len(confs))


def page_needs_ocr(page, text: str) -> tuple[bool, bool]:
    """(needs_ocr, blank) for a pypdfium2 page whose text layer is `text`. Only pages with little text
    are inspected further, because walking the page objects is slow."""
    if len(text.strip()) >= MIN_TEXT_CHARS:
        return False, False
    import pypdfium2.raw as raw
    w, h = page.get_size()
    area, coverage, images = (w * h) or 1, 0.0, 0
    for obj in page.get_objects(max_depth=2):
        if obj.type == raw.FPDF_PAGEOBJ_IMAGE:
            images += 1
            left, bottom, right, top = (getattr(obj, "get_bounds", None) or obj.get_pos)()  # pypdfium2 5 / 4
            coverage += max(0.0, right - left) * max(0.0, top - bottom) / area
    blank = not text.strip() and images == 0
    return coverage >= SCAN_IMAGE_COVERAGE, blank


def render_png(page, dpi: int = DPI) -> bytes:
    img = page.render(scale=dpi / 72).to_pil()
    buf = io.BytesIO()
    img.convert("L").save(buf, format="PNG")
    return buf.getvalue()
