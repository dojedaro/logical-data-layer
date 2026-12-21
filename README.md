# logical-data-layer

A small, runnable demo of **data virtualization** concepts: one logical layer that combines a relational database, CSV/Parquet files, a REST API, an XML feed and JSON documents **without copying them**, publishes the result as a REST/JSON web service with caching, adds a text-to-SQL layer over the logical views, and measures it against a classic ETL copy of the same data mart. It mirrors ideas used by data virtualization platforms such as Denodo (logical data warehouse, virtual data marts, caching, publishing views as web services). It is **not** Denodo, uses none of its code, and has no affiliation with it. The engine here is DuckDB.

Everything is synthetic, runs on one machine, and every number below comes from the raw files in `results/`.

## Run it (3 commands)

```bash
pip install -r requirements.txt
python data/generate.py                      # synthetic sources into data/raw (fixed seed 42)
LDL_API_KEY=demo-key python -m ldl.serve     # inventory mock on :8001, published views on :8000
# then:  curl -H "X-API-Key: demo-key" "http://127.0.0.1:8000/views/mart.customer_360?region=Korea&limit=5"
```
Tests: `pytest -q`. Experiment: `python experiments/virtual_vs_etl.py`. AI eval: `ANTHROPIC_API_KEY=... python -m ldl.ai.eval`.

## Architecture

```mermaid
flowchart LR
  subgraph Sources
    A[(SQLite shop.sqlite\ncustomers, orders)]
    B[products.csv / .parquet]
    C[Inventory REST API\nFastAPI mock]
    D[reference.xml\nFX rates, supplier costs]
    E[reviews.jsonl\nJSON documents]
  end
  subgraph "Virtual layer (DuckDB, in-memory)"
    BV[base.* views] --> MV["mart.* views\ncustomer_360, revenue_by_region_usd, product_performance"]
  end
  A -- ATTACH, live link --> BV
  B -- read_csv / read_parquet --> BV
  E -- read_json --> BV
  C -- fetched per query --> BV
  D -- parsed per query --> BV
  MV --> S[ViewService + TTL cache]
  S --> API["REST /views/{name}?filters\nAPI-key auth"]
  MV --> AI[Text-to-SQL agent\nlogical views only]
  BI[BI tool via JDBC/ODBC] -.-> MV
```

## Which steps copy data (be exact)

| Source | How it is read | Copy? |
|---|---|---|
| SQLite (customers, orders) | DuckDB `ATTACH ... READ_ONLY`, queried in place | No |
| CSV / Parquet, JSONL | `read_csv` / `read_parquet` / `read_json` inside the view | No (files are scanned per query) |
| REST inventory API | Python fetches the JSON on **every uncached query** that touches it and registers it as an in-memory Arrow table | Transient, in memory only, never persisted |
| XML feed | Python parses the file on every uncached query that touches it, same as above | Transient, in memory only |
| Result cache | Query results kept in RAM for a TTL | Yes, deliberately, and it can be stale (see below) |
| ETL baseline (`ldl/etl.py`) | Full copy of every source into `etl.duckdb`, marts built as tables | Yes, by design |

Only the live sources a query actually depends on are fetched (a query on `mart.revenue_by_region_usd` never calls the REST API; there is a test for this).

## Results (this run: Windows, Python 3.14.2, DuckDB 2.0.1; 50,000 orders, 2,000 customers, 200 products, 6,000 reviews)

Raw output: `results/experiment_raw.txt` / `results/experiment.json`. Latency is the median of 30 runs after 3 warm-ups (ms); "HTTP" goes through the real published FastAPI service on localhost, with the mock inventory API served by uvicorn in the same process (so the REST call is real HTTP but shares the Python GIL, which probably inflates it a little).

| Query (rows capped at 100) | Virtual, cold (engine) | Virtual, cached (engine) | ETL table | Virtual cold (HTTP) | Virtual cached (HTTP) |
|---|---|---|---|---|---|
| customer_360 by region (SQLite + file + XML) | 28.1 | 2.1 | 1.0 | 33.2 | 7.9 |
| revenue_by_region_usd (SQLite + XML) | 21.6 | 1.2 | 0.7 | 23.7 | 3.1 |
| product_performance (SQLite + file + REST + XML) | 26.4 | 7.2 | 0.9 | 37.5 | 9.7 |

The cache turns a 22-37 ms federated query into 1-10 ms. **ETL wins on per-query latency** (about 1 ms) because the marts are precomputed tables; the virtual layer recomputes joins and aggregates over 50,000 orders every uncached call.

### Freshness (same cell read three ways, before and after changing the sources)

Changes made after the first read: 100 orders inserted into SQLite for customer 1; P0001 price +10 via `PATCH` on the REST API; EUR rate in the XML 0.92 to 0.90.

| Cell | Before | Virtual (uncached) | Virtual (cached, TTL 60 s) | ETL (not rerun) | ETL after rerun |
|---|---|---|---|---|---|
| customer 1 `order_count` | 21 | **121** | 21 (stale) | 21 (stale) | 121 |
| P0001 `list_price_usd` | 48.98 | **58.98** | 48.98 (stale) | 48.98 (stale) | 58.98 |
| Europe `revenue_usd`, 2026-06 | 299,751.18 | **306,412.32** | 299,751.18 (stale) | 299,751.18 (stale) | 306,412.32 |

The virtual layer reflects source changes immediately **only when the cache is bypassed or expired**. With the TTL cache on, it is as stale as the ETL mart for up to the TTL. ETL rerun took 0.22 s here; that is a tiny dataset, and a full reload does not scale the same way.

### Storage and code

| | Bytes |
|---|---|
| Source files on disk (includes both `products.csv` and `.parquet`; only one is read) | 3,601,522 |
| ETL copy (`etl.duckdb`, includes the staging `base.*` copies and the marts) | 6,041,600 |
| Virtual layer persisted to disk | 0 (in-memory DuckDB) |
| Virtual result cache in RAM after the experiment (JSON size, approximate) | 37,140 |

Non-blank, non-comment lines: shared view SQL 53, shared connectors 45, virtual-layer-specific 64, ETL-specific **18**. The ETL pipeline is *smaller* here because it reuses the same view SQL and connectors; a real ETL would add scheduling, incremental loads, retries and monitoring, none of which is built or counted. Do not read this as "virtual needs more code".

## Text-to-SQL layer

`ldl/ai/agent.py` gives the model a catalog of the **logical views only** (names, descriptions, typed columns = the semantic layer). Generated SQL runs through `VirtualLayer.query_readonly`: a single `SELECT`, only `base.*`/`mart.*` views, no direct source access, 1,000-row cap; one repair retry if the SQL fails. The guard is a regex/parse check, not a security boundary proven against a determined attacker.

**Eval: NOT YET RUN.** No `ANTHROPIC_API_KEY` was available when this was built, so there is no model accuracy number. What exists: 20 questions with gold SQL in `ldl/ai/eval_questions.json`, frozen in git commit `8b8473a` before any model run; a scorer that compares result sets (rounded to 2 decimals, order-insensitive unless the gold SQL has `ORDER BY`); tests proving every gold query runs and returns rows, and that the harness scores correctly using a scripted stub (these say nothing about model quality). To run: set the key, `python -m ldl.ai.eval` (default model `claude-haiku-5-5`, override with `--model`; I did not verify that model id against the API).

## Publishing and BI tools

`GET /views` (catalog), `GET /views/{name}?col=value&limit=&offset=&nocache=true` return JSON; all but `/health` need an `X-API-Key` header. Filters are equality-only, validated against the view's columns and passed as bound parameters. A BI tool would normally connect over JDBC/ODBC to the engine; DuckDB ships a JDBC driver, but **this was not tested**: Java is not installed on the build machine. Only the REST path is tested.

## Tests

`pytest -q`: 46 tests (output in `results/pytest.txt`) covering each connector, views (including an independent Python recomputation of revenue and a check that no table is materialized), cache TTL/eviction, the REST API (auth, filters, errors, injection attempts, source outage -> 502), the text-to-SQL guard and harness, and the freshness behavior of virtual vs ETL. The GitHub Actions workflow (`.github/workflows/ci.yml`, Ubuntu, SQLite) has **not been run** yet; tests were run locally on Windows only.

## Limitations

- Synthetic data, generated with a fixed seed; no real-world skew, dirty data or concurrency.
- One machine, in-process. No query optimizer pushdown tuning, no cost model, no distributed execution, no row/column-level security, no lineage UI, no cache invalidation beyond TTL. Those are things real platforms provide and this does not.
- The relational source is **SQLite**, not PostgreSQL. Docker is installed on the build machine but a Postgres source was not built; DuckDB's postgres scanner would be the equivalent connector.
- REST and XML sources are re-read in full on each uncached query; fine for 200 rows, not for large APIs.
- The mock inventory API lives in the same process during the experiment, so its latency is optimistic compared with a remote system.
- The "documents" source is a `.jsonl` file, not MongoDB.
- Timings are single-machine, small-N medians, not a benchmark.
