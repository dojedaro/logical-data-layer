from ldl.service import TTLCache, ViewService


class Clock:
    t = 0.0
    def __call__(self): return self.t


def test_ttl_hit_then_expiry():
    clk = Clock(); c = TTLCache(ttl=10, clock=clk)
    c.put("k", 1)
    assert c.get("k") == 1
    clk.t = 9.9; assert c.get("k") == 1
    clk.t = 10.0; assert c.get("k") is None          # expired exactly at ttl
    assert (c.hits, c.misses) == (2, 1)


def test_max_entries_evicts_oldest():
    c = TTLCache(ttl=100, max_entries=2)
    for i in range(3): c.put(i, i)
    assert c.get(0) is None and c.get(2) == 2


def test_service_serves_second_call_from_cache(layer):
    s = ViewService(layer, TTLCache(ttl=60))
    r1, cached1 = s.select("mart.revenue_by_region_usd", {"region": "Korea"})
    r2, cached2 = s.select("mart.revenue_by_region_usd", {"region": "Korea"})
    assert (cached1, cached2) == (False, True) and r1 == r2 and r1["row_count"] > 0
    assert s.select("mart.revenue_by_region_usd", {"region": "Korea"}, use_cache=False)[1] is False
    assert s.select("mart.revenue_by_region_usd", {"region": "Japan"})[1] is False  # different key


def test_cached_result_is_stale_until_ttl_but_uncached_is_fresh(layer, inv_client):
    clk = Clock(); s = ViewService(layer, TTLCache(ttl=30, clock=clk))
    pid = "P0001"
    price = lambda **kw: s.select("mart.product_performance", {"product_id": pid}, **kw)[0]["rows"][0]["list_price_usd"]
    before = price()
    inv_client.patch(f"/inventory/{pid}", json={"list_price_usd": before + 100})
    assert price() == before                      # stale, served from cache
    assert price(use_cache=False) == before + 100  # bypass sees the change
    clk.t = 31
    assert price() == before + 100                # TTL expired


def test_cache_hit_does_not_touch_the_engine_and_keys_keep_the_value_type(layer):
    s = ViewService(layer, TTLCache(ttl=60))
    first = s.select("base.customers", {"customer_id": "3"})[0]
    def boom(*a, **k): raise AssertionError("the engine must not be called on a cache hit")
    real = layer.columns, layer.query
    layer.columns = layer.query = boom
    assert s.select("base.customers", {"customer_id": "3"}) == (first, True)
    layer.columns, layer.query = real
    assert s.select("base.customers", {"name": 1})[1] is False
    assert s.select("base.customers", {"name": True})[1] is False   # 1 == True in Python; they must not share a key
