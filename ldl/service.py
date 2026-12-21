"""Serving logic: view queries with validated filters and a TTL result cache."""
import threading, time
from collections import OrderedDict
from . import views


class TTLCache:
    def __init__(self, ttl=60.0, max_entries=256, clock=time.monotonic):
        self.ttl, self.max, self.clock = ttl, max_entries, clock
        self._d = OrderedDict(); self.hits = self.misses = 0
        self._lock = threading.Lock()   # the API serves requests from a thread pool

    def get(self, key):
        with self._lock:
            item = self._d.get(key)
            if item and self.clock() - item[0] < self.ttl:
                self.hits += 1; self._d.move_to_end(key); return item[1]
            self._d.pop(key, None); self.misses += 1
            return None

    def put(self, key, value):
        with self._lock:
            self._d[key] = (self.clock(), value); self._d.move_to_end(key)
            while len(self._d) > self.max:
                self._d.popitem(last=False)

    def clear(self):
        with self._lock:
            self._d.clear()


class BadRequest(ValueError):
    pass


class ViewService:
    def __init__(self, layer, cache: TTLCache | None = None):
        self.layer, self.cache = layer, cache

    def catalog(self):
        return [{"name": n, "kind": k, "description": d} for n, (k, d, _) in views.ALL.items()]

    def select(self, view, filters=None, limit=100, offset=0, use_cache=True):
        """Return (result dict, cached flag). Filters are equality-only, validated against the view's columns."""
        if view not in views.ALL:
            raise KeyError(view)
        filters = filters or {}
        if not (0 < limit <= 10000) or offset < 0:
            raise BadRequest("limit must be 1..10000 and offset >= 0")
        # The cache is checked before the engine is touched: a hit is a dictionary lookup that needs no source.
        key = (view, tuple((c, repr(v)) for c, v in filters.items()), limit, offset)
        if use_cache and self.cache:
            hit = self.cache.get(key)
            if hit is not None:
                return hit, True
        cols = dict(self.layer.columns(view))
        bad = [c for c in filters if c not in cols]
        if bad:
            raise BadRequest(f"unknown column(s): {bad}")
        where = " AND ".join(f'"{c}" = TRY_CAST(? AS {cols[c]})' for c in filters)
        sql = f"SELECT * FROM {view}" + (f" WHERE {where}" if where else "") + f" ORDER BY ALL LIMIT {limit} OFFSET {offset}"
        names, rows = self.layer.query(sql, list(filters.values()))
        result = {"view": view, "columns": names, "rows": [dict(zip(names, r)) for r in rows], "row_count": len(rows)}
        if use_cache and self.cache:
            self.cache.put(key, result)
        return result, False
