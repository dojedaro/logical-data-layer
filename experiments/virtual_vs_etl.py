"""The key experiment: virtual (federated views) vs classic ETL copy of the same marts.

  python experiments/virtual_vs_etl.py            # writes results/experiment.json, results/work/ is scratch
All numbers printed here are measured on this run, on this machine, on synthetic data.
"""
import json, os, platform, shutil, socket, statistics, sys, time
from pathlib import Path
import duckdb, httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from data.generate import generate
from ldl import views
from ldl.api import create_app
from ldl.etl import run_etl
from ldl.inventory_api import create_app as inventory_app
from ldl.serve import start_background
from ldl.service import TTLCache, ViewService
from ldl.sources import Sources, make_client
from ldl.virtual import VirtualLayer

WORK = ROOT / "results" / "work"
N = 30


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0)); return s.getsockname()[1]


def timed(fn, n=N, warm=3):
    for _ in range(warm): fn()
    xs = []
    for _ in range(n):
        t = time.perf_counter(); fn(); xs.append((time.perf_counter() - t) * 1000)
    xs.sort()
    return {"median_ms": round(statistics.median(xs), 3), "p95_ms": round(xs[int(0.95 * (len(xs) - 1))], 3)}


def loc(*files):
    n = 0
    for f in files:
        for line in (ROOT / f).read_text(encoding="utf-8").splitlines():
            s = line.strip()
            if s and not s.startswith("#") and not s.startswith('"""'):
                n += 1
    return n


def main():
    shutil.rmtree(WORK, ignore_errors=True)
    data = generate(WORK / "raw", seed=42)
    inv_port, api_port = free_port(), free_port()
    start_background(inventory_app(data / "inventory.json"), inv_port)
    src = Sources(data, make_client(f"http://127.0.0.1:{inv_port}"))
    layer = VirtualLayer(src)
    cache = TTLCache(ttl=60)
    service = ViewService(layer, cache)
    start_background(create_app(service, api_key="k"), api_port)
    out = {"machine": f"{platform.system()} {platform.machine()}, Python {platform.python_version()}, DuckDB {duckdb.__version__}",
           "rows": {t: layer.query(f"SELECT COUNT(*) FROM {t}")[1][0][0] for t in ("base.customers", "base.orders", "base.reviews", "base.products", "base.inventory")}}

    t = time.perf_counter(); etl = run_etl(src, WORK / "etl.duckdb"); out["etl_build_seconds"] = round(time.perf_counter() - t, 2)
    etl_bytes = (WORK / "etl.duckdb").stat().st_size   # measured now: the rerun below rewrites the same file and leaves dead blocks

    # ---- 1. latency
    probes = {"customer_360 (sqlite+file+xml), region=Korea": ("mart.customer_360", "region", "Korea"),
              "revenue_by_region_usd (sqlite+xml), region=Europe": ("mart.revenue_by_region_usd", "region", "Europe"),
              "product_performance (sqlite+file+REST+xml), category=Electronics": ("mart.product_performance", "category", "Electronics")}
    lat = {}
    for label, (v, col, val) in probes.items():
        sql = f'SELECT * FROM {v} WHERE "{col}" = ? ORDER BY ALL LIMIT 100'
        service.select(v, {col: val})  # fill cache
        base = f"http://127.0.0.1:{api_port}/views/{v}?{col}={val}&limit=100"
        h = {"X-API-Key": "k"}
        with httpx.Client(timeout=30) as hc:
            lat[label] = {
                "virtual_uncached_engine": timed(lambda: layer.query(sql, [val])),
                "virtual_cached_engine": timed(lambda: service.select(v, {col: val})),
                "etl_table_engine": timed(lambda: etl.execute(sql, [val]).fetchall()),
                "virtual_uncached_http": timed(lambda: hc.get(base + "&nocache=true", headers=h).raise_for_status()),
                "virtual_cached_http": timed(lambda: hc.get(base, headers=h).raise_for_status()),
            }
    out["latency"] = lat

    # ---- 2. freshness: same cell read three ways (engine uncached, TTL-cached service, ETL table)
    def cell(view, filters, col):
        where = " AND ".join(f'"{k}" = {v!r}' for k, v in filters.items())
        return f"SELECT {col} FROM {view} WHERE {where}"
    checks = {
        "new orders: customer 1 order_count (+100 orders inserted)": ("mart.customer_360", {"customer_id": 1}, "order_count"),
        "API price: P0001 list_price_usd (+10 via PATCH)": ("mart.product_performance", {"product_id": "P0001"}, "list_price_usd"),
        "XML rate: Europe revenue_usd 2026-06 (EUR per_usd 0.92 -> 0.90)": (
            "mart.revenue_by_region_usd", {"region": "Europe", "order_month": "2026-06-01"}, "revenue_usd"),
    }

    def snap(spec):
        view, filters, col = spec
        return {"virtual_uncached": layer.query(cell(view, filters, col))[1][0][0],
                "virtual_cached_ttl60": service.select(view, {k: str(v) for k, v in filters.items()})[0]["rows"][0][col],
                "etl": etl.execute(cell(view, filters, col)).fetchall()[0][0]}

    before = {k: snap(v) for k, v in checks.items()}
    import sqlite3
    db = sqlite3.connect(data / "shop.sqlite")
    db.executemany("INSERT INTO orders VALUES (?,?,?,?,?,?,?)",
                   [(900000 + i, 1, "P0001", 1, "2026-06-15", "USD", 100.0) for i in range(100)]); db.commit(); db.close()
    price = layer.query("SELECT list_price_usd FROM mart.product_performance WHERE product_id = 'P0001'")[1][0][0]
    httpx.patch(f"http://127.0.0.1:{inv_port}/inventory/P0001", json={"list_price_usd": round(price + 10, 2)}).raise_for_status()
    xml = data / "reference.xml"
    xml.write_text(xml.read_text().replace('currency="EUR" per_usd="0.92"', 'currency="EUR" per_usd="0.9"'))
    after_change = {k: snap(v) for k, v in checks.items()}
    etl.close()
    t = time.perf_counter(); etl = run_etl(src, WORK / "etl.duckdb"); rerun = round(time.perf_counter() - t, 2)
    after_rerun = {k: etl.execute(cell(*v)).fetchall()[0][0] for k, v in checks.items()}
    out["freshness"] = {"before_change": before, "after_source_change": after_change,
                        "etl_after_rerun": after_rerun, "etl_rerun_seconds": rerun}

    # ---- 3. storage and code
    sizes = {p.name: p.stat().st_size for p in data.iterdir() if p.is_file()}
    out["storage_bytes"] = {"source_files": sizes, "source_total": sum(sizes.values()),
                            "etl_duckdb_file": etl_bytes,
                            "etl_duckdb_file_after_rerun_into_same_file": (WORK / "etl.duckdb").stat().st_size,
                            "virtual_persisted": 0,
                            "virtual_result_cache_json_bytes": len(json.dumps(list(cache._d.values()), default=str))}
    out["pipeline_code_lines"] = {"shared_view_sql_definitions(views.py)": loc("ldl/views.py"),
                                  "shared_connectors(sources.py)": loc("ldl/sources.py"),
                                  "virtual_specific(virtual.py)": loc("ldl/virtual.py"),
                                  "etl_specific(etl.py)": loc("ldl/etl.py")}
    (ROOT / "results").mkdir(exist_ok=True)
    (ROOT / "results" / "experiment.json").write_text(json.dumps(out, indent=1, default=str), encoding="utf-8")
    print(json.dumps(out, indent=1, default=str))


if __name__ == "__main__":
    main()
