"""REST/JSON APIs such as an ERP or PLM system. Each record becomes one item, stored as canonical JSON
(sorted keys) so the checksum changes only when the data does.

Incremental sync: the connector remembers the newest `updated_at` per collection (the cursor) and next
time asks only for records changed since then. Deletions arrive as records with `"deleted": true`.
A full sync (`--full`) lists everything again and also catches records that vanished without a trace.
"""
from __future__ import annotations

import json
import os

import httpx

from .base import Connector, ItemRef, ScanResult, SourceUnavailable


def canonical(record: dict) -> bytes:
    return json.dumps(record, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


class RestConnector(Connector):
    def __init__(self, source, client: httpx.Client | None = None):
        super().__init__(source)
        cfg = source.config
        self.base = os.getenv(cfg.get("base_url_env", ""), "") or cfg.get("base_url_default", "")
        headers = {}
        key = os.getenv(cfg.get("api_key_env", ""), "")
        if key:
            headers["X-API-Key"] = key  # from the environment only, never from the catalog
        self.client = client or httpx.Client(base_url=self.base, timeout=cfg.get("timeout_s", 20), headers=headers)
        if client is not None and headers:
            self.client.headers.update(headers)

    def _pages(self, collection: str, since: str | None):
        page = 1
        while page:
            params = {"page": page, "page_size": self.source.config.get("page_size", 50)}
            if since:
                params["updated_since"] = since
            r = self.client.get(f"/api/v1/{collection}", params=params)
            r.raise_for_status()
            body = r.json()
            yield from body["items"]
            page = body.get("next_page")

    def scan(self, cursor: str | None = None) -> ScanResult:
        since = json.loads(cursor) if cursor else {}
        refs, newest = [], dict(since)
        try:
            for coll in self.source.config["collections"]:
                for rec in self._pages(coll, since.get(coll)):
                    ts = rec.get("updated_at")
                    refs.append(ItemRef(key=f"{coll}/{rec['id']}", origin=f"{self.base}/api/v1/{coll}/{rec['id']}",
                                        version_hint=ts, content=canonical(rec), deleted=bool(rec.get("deleted"))))
                    if ts and ts > newest.get(coll, ""):
                        newest[coll] = ts
        except httpx.ConnectError as e:
            raise SourceUnavailable(f"API not reachable at {self.base}: {e}") from e
        return ScanResult(refs=refs, complete=not since, cursor=json.dumps(newest, sort_keys=True) if newest else None)

    def close(self) -> None:
        self.client.close()
