"""Plain-text extraction per page (PDF) or per part (sheet, document), shared by deduplication and governance.

This is deliberately simple text, not the layout-aware document intelligence of Phase 1: enough to
fingerprint documents, find classification stamps and detect personal data, with page numbers kept.
"""
from __future__ import annotations

import csv
import io
import re
from dataclasses import dataclass, field
from html.parser import HTMLParser

TEXT_TYPES = {"pdf", "docx", "xlsx", "html", "csv", "json"}


class _HTMLText(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts, self._skip = [], 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style", "noscript"):
            self._skip += 1

    def handle_endtag(self, tag):
        if tag in ("script", "style", "noscript") and self._skip:
            self._skip -= 1

    def handle_data(self, data):
        if not self._skip:
            self.parts.append(data)


def extract_pages(data: bytes, media: str, max_pages: int | None = None) -> list[str]:
    """Text per page for PDFs; one entry per sheet for XLSX; a single entry otherwise.
    Line breaks are normalised to \\n, so offsets and line-based rules behave the same for every format."""
    if media == "pdf":
        import pypdfium2 as pdfium  # ~25x faster than pypdf on these manuals
        pdf = pdfium.PdfDocument(data)
        try:
            n = len(pdf) if max_pages is None else min(max_pages, len(pdf))
            pages = [pdf[i].get_textpage().get_text_range() for i in range(n)]
        finally:
            pdf.close()
    elif media == "docx":
        from docx import Document
        doc = Document(io.BytesIO(data))
        cells = ["\t".join(c.text for c in row.cells) for t in doc.tables for row in t.rows]
        pages = ["\n".join([p.text for p in doc.paragraphs] + cells)]
    elif media == "xlsx":
        from openpyxl import load_workbook
        wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
        pages = ["\n".join("\t".join("" if v is None else str(v) for v in row)
                           for row in ws.iter_rows(values_only=True)) for ws in wb.worksheets]
        wb.close()
    elif media == "html":
        p = _HTMLText()
        p.feed(data.decode("utf-8", errors="replace"))
        pages = [" ".join(p.parts)]
    elif media == "csv":
        pages = [data.decode("utf-8-sig", errors="replace")]
    elif media == "json":
        pages = [data.decode("utf-8", errors="replace")]
    else:
        return []
    return [pg.replace("\r\n", "\n").replace("\r", "\n") for pg in pages]


def extract_text(data: bytes, media: str, max_pages: int | None = None) -> str:
    return "\n".join(extract_pages(data, media, max_pages))


def read_csv_rows(data: bytes) -> list[dict]:
    """CSV rows as dicts; comment lines (# ...) before the header are skipped."""
    lines = [ln for ln in data.decode("utf-8-sig", errors="replace").splitlines() if not ln.startswith("#")]
    return list(csv.DictReader(io.StringIO("\n".join(lines))))


def extract_tables(data: bytes, media: str) -> list[list[list[str]]]:
    """Rows of cells, one list per sheet (XLSX) or one for the file (CSV); empty for other formats.
    Leading comment lines (# ...) in CSV files are kept as one-cell rows, so row numbers match the file."""
    if media == "xlsx":
        from openpyxl import load_workbook
        wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
        sheets = [[["" if v is None else str(v) for v in row] for row in ws.iter_rows(values_only=True)]
                  for ws in wb.worksheets]
        wb.close()
        return sheets
    if media == "csv":
        lines = data.decode("utf-8-sig", errors="replace").splitlines()
        n = 0
        while n < len(lines) and lines[n].startswith("#"):
            n += 1
        return [[[ln] for ln in lines[:n]] + list(csv.reader(io.StringIO("\n".join(lines[n:]))))]
    return []


# --- page-aware extraction with OCR and quality facts (Phase 0.8) --------------------------------------
GARBLED = re.compile(r"[\ufffd\ue000-\uf8ff\x00-\x08\x0b\x0e-\x1f]")  # replacement, private-use, control chars


@dataclass
class PageInfo:
    chars: int
    blank: bool = False
    needs_ocr: bool = False      # a scan: little text, mostly image
    ocr: bool = False            # text came from OCR
    ocr_confidence: float | None = None


@dataclass
class Extraction:
    pages: list[str] = field(default_factory=list)
    info: list[PageInfo] = field(default_factory=list)
    error: str | None = None     # the file could not be parsed at all

    @property
    def garbled_ratio(self) -> float:
        total = sum(len(p) for p in self.pages)
        return round(sum(len(GARBLED.findall(p)) for p in self.pages) / total, 5) if total else 0.0


def extract_document(data: bytes, media: str, ocr=None, cache=None, sha: str | None = None) -> Extraction:
    """Text per page plus the facts the quality gate needs. Scanned PDF pages are read with OCR when an
    engine is given (results cached per object and page); otherwise they are flagged as needing OCR.
    A file that cannot be parsed returns an Extraction with `error` set instead of raising."""
    try:
        if media != "pdf":
            pages = extract_pages(data, media)
            return Extraction(pages, [PageInfo(len(p.strip()), blank=not p.strip()) for p in pages])
        import pypdfium2 as pdfium
        from ..ocr import page_needs_ocr, render_png
        pdf = pdfium.PdfDocument(data)
        out = Extraction()
        try:
            for i in range(len(pdf)):
                page = pdf[i]
                text = page.get_textpage().get_text_range().replace("\r\n", "\n").replace("\r", "\n")
                needs, blank = page_needs_ocr(page, text)
                info = PageInfo(len(text.strip()), blank=blank, needs_ocr=needs)
                if needs and ocr is not None and ocr.available:
                    hit = cache.get(sha, i + 1) if cache is not None and sha else None
                    if hit is None:
                        hit = ocr.read_png(render_png(page))
                        if cache is not None and sha:
                            cache.put(sha, i + 1, hit)
                    text = (text + "\n" + hit.text).strip()
                    info = PageInfo(len(text.strip()), needs_ocr=True, ocr=True, ocr_confidence=hit.confidence)
                out.pages.append(text)
                out.info.append(info)
        finally:
            pdf.close()
        return out
    except Exception as e:  # noqa: BLE001 - a broken file is a quality finding, not a crash
        return Extraction(error=f"{type(e).__name__}: {e}"[:300])
