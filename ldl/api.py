"""Publish the logical views as a REST/JSON web service with API-key auth."""
import hmac, os
import duckdb
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.encoders import jsonable_encoder
from fastapi.security import APIKeyHeader
from .service import BadRequest, ViewService
from .sources import SourceError

RESERVED = {"limit", "offset", "nocache"}


def create_app(service: ViewService, api_key: str | None = None) -> FastAPI:
    key = api_key or os.environ.get("LDL_API_KEY")
    if not key:
        raise RuntimeError("set LDL_API_KEY (or pass api_key)")
    header = APIKeyHeader(name="X-API-Key", auto_error=False)

    def auth(provided: str | None = Depends(header)):
        if not provided or not hmac.compare_digest(provided, key):
            raise HTTPException(401, "missing or invalid API key")

    app = FastAPI(title="Logical data layer")

    @app.get("/health")
    def health():
        return {"status": "ok"}

    @app.get("/views", dependencies=[Depends(auth)])
    def list_views():
        return service.catalog()

    @app.get("/views/{name:path}", dependencies=[Depends(auth)])
    def get_view(name: str, request: Request, limit: int = 100, offset: int = 0, nocache: bool = False):
        filters = {k: v for k, v in request.query_params.items() if k not in RESERVED}
        try:
            result, cached = service.select(name, filters, limit, offset, use_cache=not nocache)
        except KeyError:
            raise HTTPException(404, f"unknown view {name!r}")
        except BadRequest as e:
            raise HTTPException(400, str(e))
        except SourceError as e:
            raise HTTPException(502, str(e))
        except duckdb.IOException:   # a file or SQLite source could not be read; the engine message holds local paths
            raise HTTPException(502, "a file or database source is unavailable")
        return jsonable_encoder({**result, "cached": cached})

    return app
