import sqlite3
import pytest
from data.generate import generate
from ldl.sources import SourceError, Sources, fetch_inventory, parse_reference_xml
from ldl.virtual import VirtualLayer


def test_generation_is_deterministic(tmp_path):
    a = generate(tmp_path / "a", seed=1, n_customers=50, n_orders=200, n_products=10)
    b = generate(tmp_path / "b", seed=1, n_customers=50, n_orders=200, n_products=10)
    q = lambda d: sqlite3.connect(d / "shop.sqlite").execute("SELECT * FROM orders ORDER BY order_id").fetchall()
    assert q(a) == q(b)
    assert (a / "reference.xml").read_text() == (b / "reference.xml").read_text()


def test_relational_source_counts(layer):
    assert layer.query("SELECT COUNT(*) FROM base.customers")[1] == [(200,)]
    assert layer.query("SELECT COUNT(*) FROM base.orders")[1] == [(3000,)]


def test_csv_and_parquet_give_same_products(data_dir, inv_client):
    csv = VirtualLayer(Sources(data_dir, inv_client, "csv")).query("SELECT * FROM base.products ORDER BY 1")
    pq = VirtualLayer(Sources(data_dir, inv_client, "parquet")).query("SELECT * FROM base.products ORDER BY 1")
    assert csv == pq and len(csv[1]) == 50


def test_json_documents(layer):
    n, avg = layer.query("SELECT COUNT(*), AVG(rating) FROM base.reviews")[1][0]
    assert n == 6000 and 1 <= avg <= 5


def test_rest_connector(inv_client):
    t = fetch_inventory(inv_client)
    assert t.num_rows == 50 and set(t.column_names) == {"product_id", "stock_qty", "list_price_usd", "warehouse"}


def test_xml_connector(data_dir):
    fx, costs = parse_reference_xml(data_dir / "reference.xml")
    assert {r["currency"] for r in fx.to_pylist()} == {"KRW", "JPY", "EUR", "GBP", "USD"}
    assert costs.num_rows == 50


def test_rest_failure_is_a_clear_error():
    class Down:
        def get(self, *a, **k): raise ConnectionError("refused")
    with pytest.raises(SourceError, match="inventory API unavailable"):
        fetch_inventory(Down())


def test_bad_xml_is_a_clear_error(tmp_path):
    bad = tmp_path / "x.xml"; bad.write_text("<feed><rates>")
    with pytest.raises(SourceError, match="XML unreadable"):
        parse_reference_xml(bad)
    with pytest.raises(SourceError):
        parse_reference_xml(tmp_path / "missing.xml")
