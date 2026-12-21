"""Mock external system: a tiny inventory REST API (stands in for a SaaS/ERP web service)."""
import json
from pathlib import Path
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel


class Patch(BaseModel):
    stock_qty: int | None = None
    list_price_usd: float | None = None


def create_app(json_path) -> FastAPI:
    items = {r["product_id"]: r for r in json.loads(Path(json_path).read_text())}
    app = FastAPI(title="mock inventory API")

    @app.get("/inventory")
    def list_inventory():
        return list(items.values())

    @app.patch("/inventory/{product_id}")
    def patch(product_id: str, body: Patch):
        if product_id not in items:
            raise HTTPException(404, "unknown product")
        items[product_id].update(body.model_dump(exclude_none=True))
        return items[product_id]

    return app
