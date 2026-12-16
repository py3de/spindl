"""Plain-text extraction per page (PDF) or per part (sheet, document), shared by deduplication and governance.

This is deliberately simple text, not the layout-aware document intelligence of Phase 1: enough to
fingerprint documents, find classification stamps and detect personal data, with page numbers kept.
"""
from __future__ import annotations

import csv
import io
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
