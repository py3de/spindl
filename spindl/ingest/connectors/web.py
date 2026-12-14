"""Public web pages. Polite by design: identifies itself, honours robots.txt, and uses conditional
requests (ETag / Last-Modified) so an unchanged page costs the publisher a 304, not a full download."""
from __future__ import annotations

import json
from urllib.parse import urljoin, urlparse
from urllib.robotparser import RobotFileParser

import httpx

from .base import Connector, FetchResult, ItemRef, ScanResult


class WebConnector(Connector):
    def __init__(self, source, client: httpx.Client | None = None):
        super().__init__(source)
        cfg = source.config
        self.agent = cfg.get("user_agent", "Spindl")
        self.client = client or httpx.Client(timeout=cfg.get("timeout_s", 20), follow_redirects=True,
                                             headers={"User-Agent": self.agent})
        self._robots: dict[str, RobotFileParser | None] = {}

    def scan(self, cursor: str | None = None) -> ScanResult:
        # The URL list is the inventory; whether a page changed is only known by asking the server.
        return ScanResult(refs=[ItemRef(key=u, origin=u) for u in self.source.config["urls"]], complete=True)

    def allowed(self, url: str) -> bool:
        host = urlparse(url)
        base = f"{host.scheme}://{host.netloc}"
        if base not in self._robots:
            rp = RobotFileParser()
            try:
                r = self.client.get(urljoin(base, "/robots.txt"))
                rp.parse(r.text.splitlines() if r.status_code == 200 else [])
            except httpx.HTTPError:
                rp.parse([])
            self._robots[base] = rp
        return self._robots[base].can_fetch(self.agent, url)

    def fetch(self, ref: ItemRef, previous_hint: str | None = None) -> FetchResult:
        if not self.allowed(ref.key):
            raise PermissionError("disallowed by robots.txt")
        headers = {}
        prev = json.loads(previous_hint) if previous_hint else {}
        if prev.get("etag"):
            headers["If-None-Match"] = prev["etag"]
        if prev.get("last_modified"):
            headers["If-Modified-Since"] = prev["last_modified"]
        r = self.client.get(ref.key, headers=headers)
        if r.status_code == 304:
            return FetchResult(not_modified=True, version_hint=previous_hint)
        r.raise_for_status()
        hint = {k: v for k, v in [("etag", r.headers.get("etag")), ("last_modified", r.headers.get("last-modified"))]
                if v}
        return FetchResult(content=r.content, version_hint=json.dumps(hint, sort_keys=True) if hint else None,
                           meta={"final_url": str(r.url), "content_type": r.headers.get("content-type")})

    def close(self) -> None:
        self.client.close()
