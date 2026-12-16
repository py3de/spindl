"""Document identity and versioning (Phase 0.5).

A content hash identifies bytes; a document ID identifies "WI-003" or "MS2N operating instructions",
whichever revision is valid. Identity is resolved from the strongest evidence available:

    manifest           checksum listed in data/manifests/manuals.yaml (doc number, edition, language twin)
    document_property  the title property of an Office file, e.g. "WI-003 rev B - ..."
    file_name          a document number in the file name
    record_id          the record ID of an API item
    url                the URL of a web page
    location           nothing better: the item's own location; a copy of known content joins that document

Versions of one document are ordered by their labels where every version has one (rev A < rev B,
edition 07 < 08), otherwise by when each version first arrived. An edit saved under the same revision
label sorts after it as A.1, A.2. The newest version that still exists
in a source is current; older ones are superseded; a document that exists nowhere any more is withdrawn.
"""
from __future__ import annotations

import io
import re
from dataclasses import dataclass, replace
from pathlib import PurePosixPath

import yaml

from .. import paths

DOC_NUMBER = re.compile(r"\b(R9\d{8}|R4\d{8})\b")                       # Rexroth / AVENTICS document numbers
DOC_TITLE = re.compile(r"^\s*(?P<id>[A-Z]{2,4}-\d{3,4}(?:-\d{2,4})?)\s+rev\.?\s+(?P<rev>[A-Za-z0-9]+)\b")
DOC_FILE = re.compile(r"^(?P<id>[A-Z]{2,4}-\d{3,4}(?:-\d{2,4})?)(?:[_ -]+.*?rev(?P<rev>[A-Za-z0-9]+))?", re.I)


@dataclass(frozen=True)
class Identity:
    doc_id: str
    title: str
    work_id: str
    language: str | None
    label: str | None          # explicit version label, if the evidence carries one
    resolved_by: str


def load_manifest() -> dict[str, dict]:
    docs = yaml.safe_load(open(paths.MANIFESTS / "manuals.yaml", encoding="utf-8"))["documents"]
    return {d["sha256"]: d for d in docs if d.get("sha256")}


def _docx_title(data: bytes) -> str:
    from docx import Document
    return Document(io.BytesIO(data)).core_properties.title or ""


def resolve(source_id: str, item_key: str, media: str, origin: str, sha: str, load, manifest: dict) -> Identity:
    """`load()` returns the item's bytes; it is only called when the content is needed."""
    name = PurePosixPath(item_key).name
    if media == "pdf":
        m = manifest.get(sha)
        if m:
            twin = m.get("twin_doc_id")
            work = "+".join(sorted([m["doc_id"], twin])) if twin else m["doc_id"]
            return Identity(m["doc_id"], m["title"], work, m.get("language"), _label(m.get("edition")), "manifest")
        n = DOC_NUMBER.search(name)
        if n:
            return Identity(n.group(1), name, n.group(1), None, None, "file_name")
    if media == "docx":
        title = _docx_title(load())
        t = DOC_TITLE.match(title)
        if t:
            return Identity(t["id"].upper(), title.split(" - ", 1)[-1].strip() or title, t["id"].upper(), None,
                            t["rev"].upper(), "document_property")
    if media in ("docx", "xlsx", "pdf"):
        f = DOC_FILE.match(name)
        if f:
            return Identity(f["id"].upper(), name, f["id"].upper(), None, (f["rev"] or "").upper() or None,
                            "file_name")
    if media == "json":
        return Identity(f"{source_id}:{item_key}", item_key, f"{source_id}:{item_key}", None, None, "record_id")
    if media == "html":
        return Identity(item_key, item_key, item_key, None, None, "url")
    if media == "hdf5":
        # Run numbers restart in each good/ and bad/ folder, so the same file name can be two different
        # recordings: the identity of a run is its full path (machine/operation/label/run).
        commit = origin.split("@", 1)[1].split(":", 1)[0][:7] if "@" in origin else None
        path = PurePosixPath(item_key).with_suffix("")
        rel = PurePosixPath(*path.parts[1:]) if path.parts and path.parts[0] == "data" else path
        return Identity(f"cnc:{rel.as_posix()}", rel.name, f"cnc:{rel.as_posix()}", None, commit, "file_name")
    return Identity(f"{source_id}:{item_key}", name, f"{source_id}:{item_key}", None, None, "location")


def _label(v) -> str | None:
    return None if v in (None, "") else str(v)


def as_copy(identity: Identity, of: Identity) -> Identity:
    """A copy of known content found elsewhere joins the document it is a copy of."""
    return replace(of, resolved_by=f"copy ({identity.resolved_by})")


def label_key(label: str):
    """Natural order: editions numerically (07 < 08 < 10), revisions alphabetically (A < B < AA)."""
    return (0, int(label), "") if label.isdigit() else (1, len(label), label)
