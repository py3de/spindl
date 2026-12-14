"""Deduplication (Phase 0.9).

Exact duplicates need no extra work: the raw store is content-addressed, so identical bytes are stored
once and the `exact_duplicates` view lists every item that shares them.

Near-duplicates are the harder, more useful case: a document saved again with one changed sentence,
a revision B next to revision A, the same table exported twice. For those we extract plain text,
cut it into word 5-grams (shingles) and compare MinHash signatures, which estimate the Jaccard similarity
of the shingle sets. Pairs above the threshold are recorded, never deleted: whether a pair is a
redundant copy or two versions of one document is decided later, by versioning (Phase 0.5).
"""
from __future__ import annotations

import csv
import hashlib
import io
import re
from html.parser import HTMLParser

import numpy as np

from .bronze import RawStore, utcnow

N_PERM = 128
SHINGLE = 5
_PRIME = (1 << 31) - 1  # Mersenne prime; a*h + b stays below 2^63, so uint64 arithmetic is exact
_rng = np.random.default_rng(20261214)  # fixed seed: signatures are comparable across runs
_A = _rng.integers(1, _PRIME, N_PERM, dtype=np.uint64)[:, None]
_B = _rng.integers(0, _PRIME, N_PERM, dtype=np.uint64)[:, None]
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


def extract_text(data: bytes, media: str, max_pdf_pages: int = 40) -> str:
    """Plain text good enough for fingerprinting (not the document-intelligence parsing of Phase 1)."""
    if media == "pdf":
        import pypdfium2 as pdfium  # ~25x faster than pypdf on these manuals
        pdf = pdfium.PdfDocument(data)
        try:
            return "\n".join(pdf[i].get_textpage().get_text_range() for i in range(min(max_pdf_pages, len(pdf))))
        finally:
            pdf.close()
    if media == "docx":
        from docx import Document
        doc = Document(io.BytesIO(data))
        cells = [c.text for t in doc.tables for row in t.rows for c in row.cells]
        return "\n".join([p.text for p in doc.paragraphs] + cells)
    if media == "xlsx":
        from openpyxl import load_workbook
        wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
        return "\n".join(" ".join("" if v is None else str(v) for v in row)
                         for ws in wb.worksheets for row in ws.iter_rows(values_only=True))
    if media == "html":
        p = _HTMLText()
        p.feed(data.decode("utf-8", errors="replace"))
        return " ".join(p.parts)
    if media == "csv":
        return "\n".join(" ".join(r) for r in csv.reader(io.StringIO(data.decode("utf-8", errors="replace"))))
    if media == "json":
        return data.decode("utf-8", errors="replace")
    return ""


def shingles(text: str, k: int = SHINGLE) -> set[str]:
    words = re.findall(r"\w+", text.lower())
    if len(words) < k:
        return {" ".join(words)} if words else set()
    return {" ".join(words[i:i + k]) for i in range(len(words) - k + 1)}


def minhash(sh: set[str]) -> np.ndarray:
    """128 independent hash permutations; per permutation keep the minimum over all shingles.
    The share of equal positions in two signatures estimates the Jaccard similarity of the two sets."""
    if not sh:
        return np.full(N_PERM, _PRIME, dtype=np.uint64)
    h = np.fromiter((int.from_bytes(hashlib.blake2b(s.encode(), digest_size=8).digest(), "little") % _PRIME
                     for s in sh), dtype=np.uint64, count=len(sh))
    return ((_A * h[None, :] + _B) % _PRIME).min(axis=1)


def similarity(sig_a: np.ndarray, sig_b: np.ndarray) -> float:
    return float(np.mean(sig_a == sig_b))


def fingerprint_all(store: RawStore) -> int:
    """Fingerprint every stored text object that has none yet. Returns how many were added."""
    todo = store.db.execute("""SELECT o.sha256, o.media_type FROM raw_objects o
                               LEFT JOIN fingerprints f USING (sha256)
                               WHERE f.sha256 IS NULL AND o.storage = 'copy'""").fetchall()
    added = 0
    for sha, media in todo:
        if media not in TEXT_TYPES:
            continue
        try:
            text = extract_text(store.read(sha), media)
        except Exception:  # noqa: BLE001 - an unreadable file simply gets no fingerprint here
            text = ""
        sh = shingles(text)
        store.db.execute("INSERT INTO fingerprints VALUES (?,?,?,?,?)",
                         [sha, media, len(text), len(sh), [int(x) for x in minhash(sh)]])
        added += 1
    return added


def find_near_duplicates(store: RawStore, threshold: float = 0.7, min_shingles: int = 20) -> list[tuple]:
    """Compare all fingerprints of active items pairwise (fine for thousands of documents; LSH banding
    would take over beyond that). Returns and stores pairs with similarity >= threshold."""
    rows = store.db.execute("""SELECT f.sha256, f.minhash FROM fingerprints f
                               WHERE f.shingles >= ? AND f.sha256 IN
                               (SELECT sha256 FROM source_items WHERE status = 'active')
                               ORDER BY 1""", [min_shingles]).fetchall()
    sigs = [(sha, np.array(m, dtype=np.uint64)) for sha, m in rows]
    pairs, now = [], utcnow()
    for i in range(len(sigs)):
        for j in range(i + 1, len(sigs)):
            s = similarity(sigs[i][1], sigs[j][1])
            if s >= threshold:
                pairs.append((sigs[i][0], sigs[j][0], s))
    store.db.execute("DELETE FROM near_duplicates")
    for a, b, s in pairs:
        store.db.execute("INSERT INTO near_duplicates VALUES (?,?,?,?)", [a, b, s, now])
    return pairs


def report(store: RawStore) -> dict:
    exact = store.db.execute("SELECT sha256, copies, items FROM exact_duplicates ORDER BY copies DESC, 1").fetchall()
    near = store.db.execute("""
        SELECT n.similarity,
               (SELECT string_agg(source_id || ':' || item_key, ', ') FROM source_items
                 WHERE sha256 = n.sha256_a AND status = 'active') AS a,
               (SELECT string_agg(source_id || ':' || item_key, ', ') FROM source_items
                 WHERE sha256 = n.sha256_b AND status = 'active') AS b
        FROM near_duplicates n ORDER BY n.similarity DESC""").fetchall()
    return {"exact": exact, "near": near}
