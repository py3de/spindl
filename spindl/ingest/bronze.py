"""The raw / bronze layer: immutable, content-addressed storage of everything that was ingested.

- Content-addressed: an object's name is its SHA-256, so identical content is stored once, whoever
  delivers it and under whatever name, and a stored object can always be checked against its name.
- Immutable: objects are written once (temp file, then atomic rename) and made read-only. A changed
  source file becomes a new object; the old version stays, so every past answer stays traceable.
- Large pinned sources (storage: reference) are registered by checksum and location, not copied.
"""
from __future__ import annotations

import hashlib
import os
import stat
import tempfile
from datetime import datetime, timezone
from pathlib import Path

import duckdb

from .. import paths

SCHEMA = Path(__file__).with_name("bronze_schema.sql")


def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_path(path: Path, chunk: int = 1 << 20) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while block := f.read(chunk):
            h.update(block)
    return h.hexdigest()


class RawStore:
    def __init__(self, root: Path | None = None):
        self.root = root or paths.BRONZE
        self.objects = self.root / "objects"
        self.objects.mkdir(parents=True, exist_ok=True)
        self.db = duckdb.connect(str(self.root / "catalog.duckdb"))
        self.db.execute(SCHEMA.read_text(encoding="utf-8"))

    def close(self) -> None:
        self.db.close()

    # -- objects -------------------------------------------------------------------------------------
    def object_path(self, sha: str) -> Path:
        return self.objects / sha[:2] / sha

    def _register(self, sha: str, size: int, media: str, storage: str, location: str) -> None:
        self.db.execute("INSERT INTO raw_objects VALUES (?,?,?,?,?,?) ON CONFLICT DO NOTHING",
                        [sha, size, media, storage, location, utcnow()])

    def _write_once(self, sha: str, write) -> Path:
        target = self.object_path(sha)
        if target.exists():
            return target  # same content already stored: nothing to do, and never overwrite
        target.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=target.parent, prefix=".tmp-")
        try:
            with os.fdopen(fd, "wb") as f:
                write(f)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, target)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise
        os.chmod(target, stat.S_IREAD | stat.S_IRGRP | stat.S_IROTH)
        return target

    def put_bytes(self, data: bytes, media: str) -> str:
        sha = sha256_bytes(data)
        target = self._write_once(sha, lambda f: f.write(data))
        self._register(sha, len(data), media, "copy", target.relative_to(self.root).as_posix())
        return sha

    def put_file(self, path: Path, media: str) -> str:
        sha = sha256_path(path)

        def copy(f):
            with open(path, "rb") as src:
                while block := src.read(1 << 20):
                    f.write(block)
        target = self._write_once(sha, copy)
        if sha256_path(target) != sha:  # the source changed while we copied it
            raise IOError(f"{path} changed during ingestion")
        self._register(sha, path.stat().st_size, media, "copy", target.relative_to(self.root).as_posix())
        return sha

    def put_reference(self, path: Path, media: str, location: str) -> str:
        sha = sha256_path(path)
        self._register(sha, path.stat().st_size, media, "reference", location)
        return sha

    def read(self, sha: str) -> bytes:
        return self.object_path(sha).read_bytes()

    def verify(self) -> dict[str, list[str]]:
        """Re-hash every stored copy: ok, missing or corrupted (content no longer matches its name)."""
        out: dict[str, list[str]] = {"ok": [], "missing": [], "corrupted": []}
        for (sha,) in self.db.execute("SELECT sha256 FROM raw_objects WHERE storage = 'copy' ORDER BY 1").fetchall():
            p = self.object_path(sha)
            if not p.exists():
                out["missing"].append(sha)
            elif sha256_path(p) != sha:
                out["corrupted"].append(sha)
            else:
                out["ok"].append(sha)
        return out
