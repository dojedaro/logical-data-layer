"""Run everything locally: mock inventory API on :8001 and the published logical layer on :8000.

  LDL_API_KEY=demo-key python -m ldl.serve [--data data/raw]
"""
import argparse, os, threading, time
from pathlib import Path
import uvicorn
from .api import create_app
from .inventory_api import create_app as inventory_app
from .service import TTLCache, ViewService
from .sources import Sources, make_client
from .virtual import VirtualLayer


def start_background(app, port):
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    threading.Thread(target=server.run, daemon=True).start()
    for _ in range(100):
        if server.started:
            return server
        time.sleep(0.05)
    raise RuntimeError(f"server on port {port} did not start")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default="data/raw"); ap.add_argument("--ttl", type=float, default=60)
    ap.add_argument("--port", type=int, default=8000); ap.add_argument("--inventory-port", type=int, default=8001)
    a = ap.parse_args()
    data = Path(a.data)
    if not (data / "shop.sqlite").exists():
        raise SystemExit(f"{data}/shop.sqlite not found: run `python data/generate.py` first")
    start_background(inventory_app(data / "inventory.json"), a.inventory_port)
    layer = VirtualLayer(Sources(data, make_client(f"http://127.0.0.1:{a.inventory_port}")))
    app = create_app(ViewService(layer, TTLCache(a.ttl)), api_key=os.environ.get("LDL_API_KEY", "demo-key"))
    print(f"published on http://127.0.0.1:{a.port}/views  (header X-API-Key)")
    uvicorn.run(app, host="127.0.0.1", port=a.port, log_level="warning")


if __name__ == "__main__":
    main()
