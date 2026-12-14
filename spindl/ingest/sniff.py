"""Detect what a file really is from its bytes, not from its name.

A connector reports what it delivered; the sync engine compares that with the formats the catalog allows.
That is how a video saved as "EDGE Edition.pdf" (it happened in this project's manual collection) is
rejected at the door instead of breaking a PDF parser three stages later.
"""
from __future__ import annotations

import io
import json
import zipfile

HDF5_MAGIC = b"\x89HDF\r\n\x1a\n"


def sniff(head: bytes, zip_names: list[str] | None = None) -> str:
    """Media type of a file from its first bytes. For ZIP containers pass the member names (or the full
    bytes as `head`). Returns one of pdf, docx, xlsx, zip, hdf5, html, json, csv, text, video, unknown."""
    if head.startswith(b"%PDF-"):
        return "pdf"
    if head.startswith(HDF5_MAGIC):
        return "hdf5"
    if len(head) >= 12 and head[4:8] == b"ftyp":
        return "video"
    if head.startswith(b"PK\x03\x04"):
        names = zip_names
        if names is None:
            try:
                names = zipfile.ZipFile(io.BytesIO(head)).namelist()
            except zipfile.BadZipFile:
                return "zip"
        if "word/document.xml" in names:
            return "docx"
        if "xl/workbook.xml" in names:
            return "xlsx"
        return "zip"
    text = None
    for cut in range(4):  # the sample may end in the middle of a multi-byte character
        try:
            text = head[:len(head) - cut].decode("utf-8-sig")
            break
        except UnicodeDecodeError:
            continue
    if text is None:
        return "unknown"
    lead = text.lstrip()[:2048].lower()
    if lead.startswith("<!doctype html") or lead.startswith("<html") or "<html" in lead[:512]:
        return "html"
    if lead[:1] in "{[":
        try:
            json.loads(text)
            return "json"
        except ValueError:
            pass
    lines = [ln for ln in text.splitlines()[:20] if ln.strip() and not ln.startswith("#")]
    if len(lines) >= 2 and all("," in ln or ";" in ln for ln in lines):
        return "csv"
    return "text"


def sniff_file(path) -> str:
    with open(path, "rb") as f:
        head = f.read(65536)
    if head.startswith(b"PK\x03\x04"):
        try:
            return sniff(head, zipfile.ZipFile(path).namelist())
        except zipfile.BadZipFile:
            return "zip"
    return sniff(head)
