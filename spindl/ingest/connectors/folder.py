"""Local folders and git checkouts: file shares, exported folders, a cloned dataset repository."""
from __future__ import annotations

import subprocess
from pathlib import Path

from .base import Connector, ItemRef, ScanResult, SourceUnavailable


class FolderConnector(Connector):
    """Lists files under `config.path` that match `config.include` (glob patterns, ** allowed).
    The version hint is size + modification time, so unchanged files are not even read."""

    def root(self) -> Path:
        return self.source.resolve(self.source.config["path"])

    def files(self) -> list[Path]:
        root = self.root()
        if not root.is_dir():
            raise SourceUnavailable(f"folder not found: {root}")
        found: set[Path] = set()
        for pattern in self.source.config.get("include", ["*"]):
            found.update(p for p in root.glob(pattern) if p.is_file())
        return sorted(found)

    def hint(self, path: Path) -> str:
        st = path.stat()
        return f"{st.st_size}:{st.st_mtime_ns}"

    def scan(self, cursor: str | None = None) -> ScanResult:
        root = self.root()
        refs = [ItemRef(key=p.relative_to(root).as_posix(), origin=p.resolve().as_uri(), version_hint=self.hint(p),
                        path=p) for p in self.files()]
        return ScanResult(refs=refs, complete=True)


class GitFilesConnector(FolderConnector):
    """Files in a git checkout pinned to one commit. The version hint is the commit plus git's own blob ID,
    which git already knows, so a 952 MB dataset is checked for changes without reading it."""

    def _git(self, *args: str) -> str:
        return subprocess.run(["git", "-C", str(self.root()), *args], check=True, capture_output=True,
                              text=True).stdout

    def scan(self, cursor: str | None = None) -> ScanResult:
        result = super().scan(cursor)
        try:
            commit = self._git("rev-parse", "HEAD").strip()
            blobs = {}
            for line in self._git("ls-files", "-s").splitlines():  # "<mode> <blob> <stage>\t<path>"
                meta, path = line.split("\t", 1)
                blobs[path] = meta.split()[1]
        except (subprocess.CalledProcessError, FileNotFoundError):
            return result  # not a git checkout: fall back to size + mtime
        for ref in result.refs:
            if ref.key in blobs:
                ref.version_hint = f"git:{blobs[ref.key]}"
                ref.meta["commit"] = commit
                ref.origin = f"{self.source.config.get('repository', 'git')}@{commit}:{ref.key}"
        return result
