"""The connector contract. A connector knows how to list and fetch items from one kind of source system;
everything else (change detection, raw storage, deduplication, audit) is done once, in the sync engine.

Adding SharePoint, Confluence or an S3 bucket means writing one class with `scan` and `fetch`.
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path

from ..catalog import Source


class SourceUnavailable(RuntimeError):
    """The source cannot be reached at all (folder missing, server down). The run is recorded, not crashed."""


@dataclass
class ItemRef:
    """One item as listed by a connector, before its content is fetched.

    key           stable ID of the item inside its source (relative path, URL, "work-orders/WO-0001")
    version_hint  cheap change marker from the source system (size+mtime, git blob ID, ETag, updated_at);
                  if it equals the stored one, the item is unchanged and is not fetched again
    content/path  set when listing already delivered the content (REST records) or it is a local file
    """
    key: str
    origin: str
    version_hint: str | None = None
    content: bytes | None = None
    path: Path | None = None
    deleted: bool = False
    meta: dict = field(default_factory=dict)


@dataclass
class FetchResult:
    content: bytes | None = None
    path: Path | None = None
    not_modified: bool = False
    version_hint: str | None = None
    meta: dict = field(default_factory=dict)


@dataclass
class ScanResult:
    """complete=True means every current item was listed, so items not listed have been deleted.
    An incremental scan (only changes since `cursor`) is not complete."""
    refs: list[ItemRef]
    complete: bool = True
    cursor: str | None = None


class Connector(ABC):
    def __init__(self, source: Source):
        self.source = source

    @abstractmethod
    def scan(self, cursor: str | None = None) -> ScanResult: ...

    def fetch(self, ref: ItemRef, previous_hint: str | None = None) -> FetchResult:
        """Default: the reference already carries its content or a local path."""
        return FetchResult(content=ref.content, path=ref.path, version_hint=ref.version_hint)

    def close(self) -> None:
        pass
