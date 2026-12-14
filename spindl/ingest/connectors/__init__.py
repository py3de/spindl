"""Connector registry: catalog `connector:` name -> class."""
from __future__ import annotations

from .base import Connector, FetchResult, ItemRef, ScanResult, SourceUnavailable
from .folder import FolderConnector, GitFilesConnector
from .rest import RestConnector
from .web import WebConnector

REGISTRY: dict[str, type[Connector]] = {
    "folder": FolderConnector,
    "git_files": GitFilesConnector,
    "web": WebConnector,
    "rest": RestConnector,
}

__all__ = ["REGISTRY", "Connector", "FetchResult", "ItemRef", "ScanResult", "SourceUnavailable"]
