import sqlite3
import pytest
from ldl.etl import run_etl


def vq(layer, sql): return layer.query(sql)[1]
def eq(con, sql): return con.execute(sql).fetchall()


def test_etl_equals_virtual_at_build_time(sources, layer, tmp_path):
    etl = run_etl(sources, tmp_path / "etl.duckdb")
    for v in ("mart.customer_360", "mart.revenue_by_region_usd", "mart.product_performance"):
        assert eq(etl, f"SELECT * FROM {v} ORDER BY ALL") == vq(layer, f"SELECT * FROM {v} ORDER BY ALL")


def test_new_order_visible_immediately_in_virtual_but_not_etl(sources, layer, tmp_path, data_dir):
    etl = run_etl(sources, tmp_path / "etl.duckdb")
    q = "SELECT order_count FROM mart.customer_360 WHERE customer_id = 1"
    before = vq(layer, q)[0][0]
    db = sqlite3.connect(data_dir / "shop.sqlite")
    db.execute("INSERT INTO orders VALUES (999999, 1, 'P0001', 1, '2026-06-30', 'USD', 10.0)"); db.commit(); db.close()
    assert vq(layer, q)[0][0] == before + 1            # virtual: immediate
    assert eq(etl, q)[0][0] == before                  # ETL: stale
    etl.close(); etl = run_etl(sources, tmp_path / "etl.duckdb")
    assert eq(etl, q)[0][0] == before + 1              # ETL: fresh after rerun


def test_api_price_change(sources, layer, tmp_path, inv_client):
    etl = run_etl(sources, tmp_path / "etl.duckdb")
    q = "SELECT list_price_usd FROM mart.product_performance WHERE product_id = 'P0002'"
    old = vq(layer, q)[0][0]
    inv_client.patch("/inventory/P0002", json={"list_price_usd": old + 1})
    assert vq(layer, q)[0][0] == pytest.approx(old + 1)
    assert eq(etl, q)[0][0] == pytest.approx(old)


def test_xml_rate_change(sources, layer, tmp_path, data_dir):
    etl = run_etl(sources, tmp_path / "etl.duckdb")
    q = "SELECT revenue_usd FROM mart.revenue_by_region_usd WHERE region = 'Europe' ORDER BY order_month LIMIT 1"
    old = vq(layer, q)[0][0]
    xml = data_dir / "reference.xml"
    xml.write_text(xml.read_text().replace('currency="EUR" per_usd="0.92"', 'currency="EUR" per_usd="0.46"'))
    assert vq(layer, q)[0][0] == pytest.approx(old * 2, rel=1e-3)   # EUR amounts now worth twice as many USD
    assert eq(etl, q)[0][0] == pytest.approx(old)
