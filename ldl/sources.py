"""Connectors for the sources DuckDB cannot read natively (REST, XML).

These are fetched on every uncached query and handed to DuckDB as in-memory Arrow
tables. Nothing is persisted: this is pull-through, not a copy.
"""
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path
import pyarrow as pa

INVENTORY_SCHEMA = pa.schema([("product_id", pa.string()), ("stock_qty", pa.int64()),
                              ("list_price_usd", pa.float64()), ("warehouse", pa.string())])


@dataclass
class Sources:
    data_dir: Path
    inventory_client: object          # httpx.Client (or FastAPI TestClient) pointed at the inventory API
    products_format: str = "csv"      # "csv" or "parquet"

    @property
    def sqlite(self): return Path(self.data_dir) / "shop.sqlite"
    @property
    def products(self): return Path(self.data_dir) / f"products.{self.products_format}"
    @property
    def reviews(self): return Path(self.data_dir) / "reviews.jsonl"
    @property
    def xml(self): return Path(self.data_dir) / "reference.xml"


class SourceError(RuntimeError):
    pass


def fetch_inventory(client) -> pa.Table:
    try:
        r = client.get("/inventory")
        r.raise_for_status()
        rows = r.json()
    except Exception as e:  # network error, HTTP error, bad JSON
        raise SourceError(f"inventory API unavailable: {e}") from e
    return pa.Table.from_pylist(rows, schema=INVENTORY_SCHEMA)


def parse_reference_xml(path):
    """Return (fx_rates, supplier_costs) Arrow tables parsed from the XML feed."""
    try:
        root = ET.parse(path).getroot()
    except (OSError, ET.ParseError) as e:
        raise SourceError(f"reference XML unreadable: {e}") from e
    fx = [{"currency": r.get("currency"), "per_usd": float(r.get("per_usd"))} for r in root.iter("rate")]
    costs = [{"product_id": i.get("product_id"), "supplier": i.get("supplier"),
              "unit_cost_usd": float(i.get("unit_cost_usd"))} for i in root.iter("item")]
    return (pa.Table.from_pylist(fx, schema=pa.schema([("currency", pa.string()), ("per_usd", pa.float64())])),
            pa.Table.from_pylist(costs, schema=pa.schema([("product_id", pa.string()), ("supplier", pa.string()),
                                                          ("unit_cost_usd", pa.float64())])))


def make_client(base_url):
    """HTTP client for the inventory API with a bounded timeout."""
    import httpx
    return httpx.Client(base_url=base_url, timeout=10)
