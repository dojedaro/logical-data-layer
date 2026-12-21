import pytest
from fastapi.testclient import TestClient
from ldl.api import create_app
from ldl.service import TTLCache, ViewService

H = {"X-API-Key": "secret"}


@pytest.fixture
def client(layer):
    return TestClient(create_app(ViewService(layer, TTLCache(60)), api_key="secret"))


def test_health_is_open_everything_else_needs_key(client):
    assert client.get("/health").status_code == 200
    assert client.get("/views").status_code == 401
    assert client.get("/views", headers={"X-API-Key": "wrong"}).status_code == 401
    assert client.get("/views/mart.customer_360").status_code == 401


def test_catalog(client):
    names = {v["name"] for v in client.get("/views", headers=H).json()}
    assert {"mart.customer_360", "base.orders", "mart.product_performance"} <= names


def test_filter_limit_and_cache_flag(client):
    r = client.get("/views/mart.customer_360?region=Korea&limit=5", headers=H).json()
    assert r["row_count"] == 5 and all(x["region"] == "Korea" for x in r["rows"]) and r["cached"] is False
    assert client.get("/views/mart.customer_360?region=Korea&limit=5", headers=H).json()["cached"] is True
    assert client.get("/views/mart.customer_360?region=Korea&limit=5&nocache=true", headers=H).json()["cached"] is False


def test_typed_filters(client):
    r = client.get("/views/base.customers?customer_id=3", headers=H).json()
    assert [x["customer_id"] for x in r["rows"]] == [3]
    assert client.get("/views/base.customers?customer_id=abc", headers=H).json()["row_count"] == 0


def test_errors(client):
    assert client.get("/views/mart.nope", headers=H).status_code == 404
    assert client.get("/views/mart.customer_360?nope=1", headers=H).status_code == 400
    assert client.get("/views/mart.customer_360?limit=0", headers=H).status_code == 400
    assert client.get("/views/mart.customer_360?limit=999999", headers=H).status_code == 400


def test_sql_injection_attempts_are_inert(client):
    assert client.get("/views/mart.customer_360?region=Korea%27%20OR%20%271%27=%271", headers=H).json()["row_count"] == 0
    assert client.get('/views/mart.customer_360?"region"%20or%201=1--=x', headers=H).status_code == 400
    assert client.get("/views/mart.customer_360;DROP%20TABLE%20x", headers=H).status_code == 404


def test_source_outage_gives_502(layer):
    class Down:
        def get(self, *a, **k): raise ConnectionError("refused")
    layer.src.inventory_client = Down()
    c = TestClient(create_app(ViewService(layer), api_key="secret"))
    assert c.get("/views/mart.product_performance", headers=H).status_code == 502
    assert c.get("/views/mart.customer_360", headers=H).status_code == 200   # unaffected views still work


def test_missing_key_config_fails_fast(layer, monkeypatch):
    monkeypatch.delenv("LDL_API_KEY", raising=False)
    with pytest.raises(RuntimeError):
        create_app(ViewService(layer))


def test_cache_hit_needs_no_source_and_file_outage_is_502(layer, data_dir):
    c = TestClient(create_app(ViewService(layer, TTLCache(60)), api_key="secret"))
    url = "/views/mart.product_performance?limit=3"
    assert c.get(url, headers=H).json()["cached"] is False
    class Down:
        def get(self, *a, **k): raise ConnectionError("refused")
    layer.src.inventory_client = Down()
    (data_dir / "products.csv").rename(data_dir / "products.csv.gone")
    assert c.get(url, headers=H).json()["cached"] is True                  # served from RAM with two sources down
    assert c.get(url + "&nocache=true", headers=H).status_code == 502
    assert c.get("/views/base.products?nocache=true", headers=H).status_code == 502   # file source: 502, not 500
    (data_dir / "reference.xml").write_text("<feed><rates>")
    assert c.get("/views/base.fx_rates?nocache=true", headers=H).status_code == 502   # malformed XML feed
