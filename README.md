# logical-data-layer

A small, runnable demo of **data virtualization** concepts: one logical layer that combines a relational database, CSV/Parquet files, a REST API, an XML feed and JSON documents **without copying them**, publishes the result as a REST/JSON web service with a result cache, and measures it against a classic ETL copy of the same data mart. It also holds a text-to-SQL layer over the logical views; its harness is tested, but it has **not been run against a model yet** (see below). It mirrors ideas used by data virtualization platforms such as Denodo (logical data warehouse, base and derived views, virtual data marts, caching, publishing views as web services). It is **not** Denodo, uses none of its code, and has no affiliation with it. The engine here is DuckDB, embedded in one Python process.

Everything is synthetic, runs on one machine, and every number below comes from the raw files in `results/`.

**What the measurements say:** an uncached federated query takes 20-36 ms and always reflects the sources. The precomputed ETL table answers in about 1 ms but is stale until the ETL is rerun. With the 60 s result cache on, the virtual layer is exactly as stale as the ETL table until the entry expires.

## Run it (3 commands)

```bash
pip install -r requirements.txt
python data/generate.py                      # synthetic sources into data/raw (fixed seed 42)
LDL_API_KEY=demo-key python -m ldl.serve     # inventory mock on :8001, published views on :8000
# then:  curl -H "X-API-Key: demo-key" "http://127.0.0.1:8000/views/mart.customer_360?region=Korea&limit=5"
```
In PowerShell the third line is `$env:LDL_API_KEY="demo-key"; python -m ldl.serve`.
Tests: `pytest -q`. Experiment: `python experiments/virtual_vs_etl.py`. AI eval: `ANTHROPIC_API_KEY=... python -m ldl.ai.eval`.

## Architecture

```mermaid
flowchart LR
  subgraph Sources
    A[(SQLite shop.sqlite<br/>customers, orders)]
    B[products.csv / .parquet]
    C[Inventory REST API<br/>FastAPI mock]
    D[reference.xml<br/>FX rates, supplier costs]
    E[reviews.jsonl<br/>JSON documents]
  end
  subgraph "Virtual layer (DuckDB, in-memory)"
    BV[base.* views] --> MV["mart.* derived views<br/>customer_360, revenue_by_region_usd, product_performance"]
  end
  A -- ATTACH, live link --> BV
  B -- read_csv / read_parquet --> BV
  E -- read_json --> BV
  C -- fetched per query --> BV
  D -- parsed per query --> BV
  MV --> S[ViewService + TTL result cache]
  S --> API["REST /views/{name}?filters<br/>API-key auth"]
  MV --> AI["Text-to-SQL agent<br/>logical views only, eval not run"]
  MV -.-> BI["BI tool via JDBC/ODBC<br/>not possible as built"]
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

Only the live sources a query actually depends on are fetched (a query on `mart.revenue_by_region_usd` never calls the REST API; there is a test for this). The dependencies are read from DuckDB's parse tree of the query, so quoting or upper-casing a view name does not change them.

## Results (this run: Windows, Python 3.14.2, DuckDB 2.0.1; 50,000 orders, 2,000 customers, 200 products, 6,000 reviews)

Raw output: `results/experiment_raw.txt` / `results/experiment.json`. Latency is the median of 30 runs after 3 warm-ups, in ms. "Uncached" means the result cache is bypassed; the process, the DuckDB connection and the OS file cache are warm, so this is not a cold-start number. "HTTP" goes through the real published FastAPI service on localhost, with the mock inventory API served by uvicorn in the same process (so the REST call is real HTTP but shares the Python GIL, which probably inflates it a little).

| Query (rows capped at 100) | Virtual, uncached (engine) | Virtual, cached (engine) | ETL table (engine) | Virtual, uncached (HTTP) | Virtual, cached (HTTP) |
|---|---|---|---|---|---|
| customer_360 by region (SQLite + file + XML) | 27.2 | 0.001 | 1.0 | 31.7 | 3.3 |
| revenue_by_region_usd (SQLite + XML) | 19.9 | 0.001 | 0.7 | 23.5 | 1.3 |
| product_performance (SQLite + file + REST + XML) | 27.0 | 0.001 | 0.9 | 35.7 | 1.8 |

A cache hit is a dictionary lookup (0.001 ms in the engine; through HTTP it is 1-3 ms, the rest being the HTTP round trip and JSON encoding). It only helps a repeated identical request: same view, filters, limit and offset. **For anything not already cached, ETL wins on per-query latency** (about 1 ms against 20-36 ms), because the marts are precomputed tables, while the virtual layer recomputes joins and aggregates over 50,000 orders on every uncached call. The ETL table was not measured through HTTP.

### Freshness (same cell read three ways, before and after changing the sources)

Changes made after the first read: 100 orders inserted into SQLite for customer 1; P0001 price +10 via `PATCH` on the REST API; EUR rate in the XML 0.92 to 0.90.

| Cell | Before | Virtual (uncached) | Virtual (cached, TTL 60 s) | ETL (not rerun) | ETL after rerun |
|---|---|---|---|---|---|
| customer 1 `order_count` | 21 | **121** | 21 (stale) | 21 (stale) | 121 |
| P0001 `list_price_usd` | 48.98 | **58.98** | 48.98 (stale) | 48.98 (stale) | 58.98 |
| Europe `revenue_usd`, 2026-06 | 299,751.18 | **306,412.32** | 299,751.18 (stale) | 299,751.18 (stale) | 306,412.32 |

The virtual layer reflects source changes immediately **only when the cache is bypassed or expired**. With the TTL cache on, it is as stale as the ETL mart for up to the TTL. ETL rerun took 0.21 s here; that is a tiny dataset, and a full reload does not scale the same way.

### Storage and code

| | Bytes |
|---|---|
| Source files on disk (includes both `products.csv` and `.parquet`; only one is read) | 3,601,522 |
| ETL copy (`etl.duckdb`: the staging `base.*` copies and the marts), after one build | 3,158,016 |
| The same file right after the experiment rebuilds it in place | 6,041,600 |
| Virtual layer persisted to disk | 0 (in-memory DuckDB; true by construction, not measured) |
| Virtual result cache in RAM after the experiment (JSON size, approximate) | 37,140 |

The ETL copy is extra storage on top of the sources, which still have to exist. It is smaller than the sources here (DuckDB's compressed columnar format against a SQLite file with an index and line-delimited JSON). A rebuild into the same file left it about twice as large, most likely because the new tables are written before the old blocks are freed.

Non-blank, non-comment lines: shared view SQL 53, shared connectors 54, virtual-layer-specific 95, ETL-specific **18**. The ETL pipeline is *smaller* here because it reuses the same view SQL and connectors; a real ETL would add scheduling, incremental loads, retries and monitoring, none of which is built or counted. Do not read this as "virtual needs more code".

## Text-to-SQL layer

`ldl/ai/agent.py` gives the model a catalog of the **logical views only** (names, descriptions, typed columns = the semantic layer). Generated SQL runs through `VirtualLayer.query_readonly`, which checks DuckDB's own parse tree of the statement (`json_serialize_sql`), not the SQL text: one `SELECT`; every table reference must be a `base.*`/`mart.*` view or a CTE that is in scope; table functions other than `unnest`, `range` and `generate_series` are rejected (so no `read_csv`, `parquet_scan` or `duckdb_settings()`), as are `DESCRIBE`/`SHOW`; 1,000-row cap; one repair retry if the SQL fails. The first version of this check was a regex over the text, and it let `SELECT * FROM 'file.csv'` and comma-joined table functions through; the tests now cover those cases. It is still not a security boundary: the query runs on the same connection that can see the sources, scalar functions are not restricted, and nobody has attacked it on purpose.

**Eval: NOT YET RUN.** No `ANTHROPIC_API_KEY` was available when this was built, so there is no model accuracy number, and the request code in `agent.py` has never been executed against the API. What exists: 20 questions with gold SQL in `ldl/ai/eval_questions.json`, frozen in git commit `8b8473a` before any model run; a scorer that compares result sets (rounded to 2 decimals, order-insensitive unless the gold SQL has `ORDER BY`); tests proving every gold query runs and returns rows, and that the harness scores correctly using a scripted stub (these say nothing about model quality). To run: set the key, `python -m ldl.ai.eval` (default model `claude-haiku-5-5`, override with `--model`; the id matches Anthropic's model documentation as of November 2026, but no request has been sent with it).

## Publishing and BI tools

`GET /views` (catalog), `GET /views/{name}?col=value&limit=&offset=&nocache=true` return JSON; all but `/health` need an `X-API-Key` header. Filters are equality-only, validated against the view's columns and passed as bound parameters. A value that cannot be cast to the column's type matches nothing (200 with zero rows, not a 400). A source that cannot be reached gives a 502 (tested for the REST API, a malformed XML feed and a missing file). A cached response is still served while its sources are down.

**There is no JDBC/ODBC access, and that is a design limit, not a missing test.** A BI tool cannot connect to this layer as built: DuckDB is embedded, the views live in the memory of one Python process, and the REST and XML connectors are Python code feeding that process. A data virtualization server exposes JDBC/ODBC endpoints; here the only consumer interface is the REST service.

## Tests

`pytest -q`: 59 tests (output in `results/pytest.txt`) covering each connector (including malformed REST payloads and bad FX rates, which raise an error instead of becoming NULLs or wrong totals), views (including an independent Python recomputation of revenue, a check that no table is materialized, and a check that live sources are refreshed however a view name is spelled), cache TTL/eviction, the REST API (auth, filters, errors, injection attempts, source outage -> 502, a cache hit with its sources down), the text-to-SQL guard and harness, and the freshness behavior of virtual vs ETL for each kind of source (SQLite, files, REST, XML). The GitHub Actions workflow (`.github/workflows/ci.yml`, Ubuntu, SQLite) has **not been run** yet; tests were run locally on Windows only.

## Limitations

- Synthetic data, generated with a fixed seed; no real-world skew, dirty data or concurrency.
- One machine, in-process. One DuckDB connection behind one lock, so queries run one at a time. No cost model, no distributed execution, no row/column-level security, no lineage UI. Those are things real platforms provide and this does not.
- Pushdown is whatever DuckDB's scanners do by default; I did not measure or tune it. Joins and aggregations run in DuckDB, never in the sources, and nothing is pushed to the REST API or the XML file: both are re-read in full on each uncached query, which is fine for 200 rows and not for a large API.
- The result cache is keyed on the exact request at the REST layer (view, filters, limit, offset). It is not a view-level cache: another filter on the same view, or the text-to-SQL path, does not reuse it. There is no invalidation other than the TTL.
- An order whose currency has no rate in the XML feed is dropped by the inner join in the marts, with no error (checked by removing the EUR rate: revenue and order count fall silently). There is no data-quality check for this. An empty list from the inventory API is accepted and shows up as NULL stock.
- The relational source is **SQLite**, not PostgreSQL. Docker is installed on the build machine but a Postgres source was not built; DuckDB's postgres scanner would be the equivalent connector.
- The mock inventory API lives in the same process during the experiment, so its latency is optimistic compared with a remote system.
- The "documents" source is a `.jsonl` file, not MongoDB.
- Timings are single-machine, small-N medians, not a benchmark.
