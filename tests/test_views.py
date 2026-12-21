import sqlite3
import pytest
from ldl import views


def test_no_table_is_materialized(layer):
    layer.query("SELECT * FROM mart.customer_360")
    assert layer.query("SELECT COUNT(*) FROM duckdb_tables() WHERE database_name = 'memory'")[1] == [(0,)]
    assert layer.query("SELECT COUNT(*) FROM duckdb_views() WHERE NOT internal AND schema_name IN ('base','mart')")[1] == [(len(views.ALL),)]


def test_customer_360_one_row_per_customer(layer):
    assert layer.query("SELECT COUNT(*), COUNT(DISTINCT customer_id) FROM mart.customer_360")[1] == [(200, 200)]


def test_revenue_matches_independent_python_calculation(layer, data_dir):
    rates = {"KRW": 1350.0, "JPY": 150.0, "EUR": 0.92, "GBP": 0.79, "USD": 1.0}
    rows = sqlite3.connect(data_dir / "shop.sqlite").execute("SELECT currency, amount_local FROM orders").fetchall()
    expected = sum(a / rates[c] for c, a in rows)
    got = layer.query("SELECT SUM(revenue_usd) FROM mart.revenue_by_region_usd")[1][0][0]
    assert got == pytest.approx(expected, abs=2.0)  # per-group rounding to cents


def test_marts_agree_with_each_other(layer):
    a = layer.query("SELECT SUM(lifetime_revenue_usd) FROM mart.customer_360")[1][0][0]
    b = layer.query("SELECT SUM(revenue_usd) FROM mart.revenue_by_region_usd")[1][0][0]
    c = layer.query("SELECT SUM(revenue_usd) FROM mart.product_performance")[1][0][0]
    assert a == pytest.approx(b, abs=5.0) and b == pytest.approx(c, abs=5.0)


def test_product_margin_formula(layer):
    for price, cost, margin in layer.query("SELECT list_price_usd, unit_cost_usd, margin_pct FROM mart.product_performance")[1]:
        assert margin == pytest.approx((price - cost) / price * 100, abs=0.01)


def test_only_needed_live_sources_are_fetched(layer):
    class Boom:
        def get(self, *a, **k): raise AssertionError("REST must not be called")
    layer.src.inventory_client = Boom()
    layer.query("SELECT COUNT(*) FROM mart.revenue_by_region_usd")  # sqlite + xml only
    assert layer.kinds_for("SELECT * FROM mart.product_performance") == {"derived", "sqlite", "file", "rest", "xml"}


def test_live_sources_are_refreshed_however_the_view_is_spelled(layer):
    # Regression: dependencies were found with a case-sensitive regex over the SQL text, so on a new layer these
    # read the empty start-up tables (0 revenue rows, NULL stock) and raised nothing.
    assert layer.query("SELECT COUNT(*) FROM MART.REVENUE_BY_REGION_USD")[1][0][0] > 0
    assert layer.query('SELECT COUNT(stock_qty) FROM "mart" . "product_performance"')[1] == [(50,)]
    assert layer.kinds_for("WITH base AS (SELECT 1 AS x) SELECT x FROM base") == set()   # a CTE is not a view
    # A statement DuckDB cannot serialize is treated as touching every live source: slower, never stale.
    assert layer.kinds_for("PIVOT base.orders ON currency USING SUM(amount_local)") == {"rest", "xml"}
