"""Mock ERP/PLM REST API with SYNTHETIC data (data/demo/erp/seed.json).

It behaves like the APIs a real plant system offers for integration: paging, `updated_since` for
incremental sync, soft deletes, and an optional API key. PATCH and DELETE exist so a change can be made
live and then watched arriving in the raw store with `python -m spindl.ingest run --source erp_plm`.

    python -m services.mock_erp            # http://127.0.0.1:8070/docs
"""
from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path

from fastapi import Body, Depends, FastAPI, Header, HTTPException, Query

SEED = Path(__file__).resolve().parents[2] / "data" / "demo" / "erp" / "seed.json"
COLLECTIONS = {"assets": "assets", "work-orders": "work_orders"}


def now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def create_app(seed: Path = SEED, api_key: str | None = None) -> FastAPI:
    data = json.loads(seed.read_text(encoding="utf-8"))
    store = {name: {r["id"]: dict(r) for r in data[key]} for name, key in COLLECTIONS.items()}
    key = api_key if api_key is not None else os.getenv("SPINDL_ERP_KEY", "")

    app = FastAPI(title="Mock ERP/PLM (synthetic demo data)", version="1.0",
                  description="Synthetic data for the Spindl portfolio project. Not a real plant system.")
    app.state.store = store

    def check_key(x_api_key: str | None = Header(default=None)):
        if key and x_api_key != key:
            raise HTTPException(401, "missing or invalid X-API-Key")

    def collection(name: str) -> dict:
        if name not in store:
            raise HTTPException(404, f"unknown collection {name}")
        return store[name]

    @app.get("/health")
    def health():
        return {"status": "ok", "synthetic": True}

    @app.get("/api/v1/{name}", dependencies=[Depends(check_key)])
    def list_items(name: str, page: int = Query(1, ge=1), page_size: int = Query(50, ge=1, le=500),
                   updated_since: str | None = None):
        rows = sorted(collection(name).values(), key=lambda r: (r["updated_at"], r["id"]))
        if updated_since:
            rows = [r for r in rows if r["updated_at"] > updated_since]
        else:
            rows = [r for r in rows if not r.get("deleted")]  # a full listing shows current records only
        start = (page - 1) * page_size
        return {"items": rows[start:start + page_size], "page": page,
                "next_page": page + 1 if start + page_size < len(rows) else None, "total": len(rows)}

    @app.get("/api/v1/{name}/{item_id}", dependencies=[Depends(check_key)])
    def get_item(name: str, item_id: str):
        rec = collection(name).get(item_id)
        if rec is None or rec.get("deleted"):
            raise HTTPException(404, "not found")
        return rec

    @app.patch("/api/v1/{name}/{item_id}", dependencies=[Depends(check_key)])
    def update_item(name: str, item_id: str, changes: dict = Body(...)):
        rec = collection(name).get(item_id)
        if rec is None or rec.get("deleted"):
            raise HTTPException(404, "not found")
        rec.update({k: v for k, v in changes.items() if k not in ("id", "updated_at")})
        rec["updated_at"] = now_iso()
        return rec

    @app.delete("/api/v1/{name}/{item_id}", dependencies=[Depends(check_key)])
    def delete_item(name: str, item_id: str):
        rec = collection(name).get(item_id)
        if rec is None or rec.get("deleted"):
            raise HTTPException(404, "not found")
        rec.update(deleted=True, updated_at=now_iso())  # soft delete, so incremental sync can see it
        return {"deleted": item_id}

    return app


app = create_app()
