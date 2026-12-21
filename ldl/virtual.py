"""The virtual layer: a DuckDB connection that federates the sources through views. No data is materialized."""
import re, threading
import duckdb
from . import views
from .sources import INVENTORY_SCHEMA, Sources, fetch_inventory, parse_reference_xml

_NAME = re.compile(r"\b(?:base|mart)\.\w+")


def _q(path):
    return str(path).replace("\\", "/").replace("'", "''")


def products_scan(src):
    p = _q(src.products)
    return f"read_parquet('{p}')" if src.products_format == "parquet" else f"read_csv('{p}', header=true)"


class VirtualLayer:
    def __init__(self, sources: Sources):
        self.src = sources
        self.con = duckdb.connect(":memory:")
        self.lock = threading.RLock()
        self.con.execute("INSTALL sqlite; LOAD sqlite;")
        # ATTACH is a live link to the file, not a copy.
        self.con.execute(f"ATTACH '{_q(sources.sqlite)}' AS shop (TYPE sqlite, READ_ONLY)")
        self.con.register("live_inventory", INVENTORY_SCHEMA.empty_table())
        fx, costs = parse_reference_xml(sources.xml)
        self.con.register("live_fx", fx.slice(0, 0)); self.con.register("live_costs", costs.slice(0, 0))
        self.con.execute("CREATE SCHEMA base; CREATE SCHEMA mart;")
        for name, (_, _, sql) in views.BASE.items():
            self.con.execute(f"CREATE VIEW {name} AS " + sql.format(products_scan=products_scan(sources),
                                                                   reviews=_q(sources.reviews)))
        for name, (_, _, sql) in views.MART.items():
            self.con.execute(f"CREATE VIEW {name} AS " + sql)

    # -- freshness: live (REST/XML) sources are re-read whenever a query touches them
    def kinds_for(self, sql):
        seen, stack, kinds = set(), _NAME.findall(sql), set()
        while stack:
            n = stack.pop()
            if n in seen or n not in views.ALL:
                continue
            seen.add(n)
            kind, _, body = views.ALL[n]
            kinds.add(kind)
            stack += _NAME.findall(body)
        return kinds

    def _refresh(self, kinds):
        if "rest" in kinds:
            self.con.register("live_inventory", fetch_inventory(self.src.inventory_client))
        if "xml" in kinds:
            fx, costs = parse_reference_xml(self.src.xml)
            self.con.register("live_fx", fx); self.con.register("live_costs", costs)

    def query(self, sql, params=None):
        """Run SQL against the logical views. Returns (columns, rows)."""
        with self.lock:
            self._refresh(self.kinds_for(sql))
            cur = self.con.execute(sql, params or [])
            return [d[0] for d in cur.description], cur.fetchall()

    def query_readonly(self, sql, max_rows=1000):
        """For untrusted SQL (the AI agent): a single SELECT that only touches logical views."""
        with self.lock:
            stmts = self.con.extract_statements(sql)
        if len(stmts) != 1 or stmts[0].type != duckdb.StatementType.SELECT:
            raise PermissionError("only a single SELECT statement is allowed")
        if re.search(r"\b(read_\w+|glob|shop|live_\w+|pragma|attach|install|load|copy)\b", sql, flags=re.I):
            raise PermissionError("direct source access is not allowed")
        refs = set(re.findall(r"\b(?:from|join)\s+([\w.]+)", sql, flags=re.I))
        ctes = set(re.findall(r"\b(\w+)\s+as\s*\(", sql, flags=re.I))
        bad = sorted(r for r in refs if r not in views.ALL and r not in ctes)
        if bad:
            raise PermissionError(f"only logical views may be queried, got: {bad}")
        return self.query(f"SELECT * FROM ({sql.rstrip().rstrip(';')}) LIMIT {int(max_rows)}")

    def columns(self, view):
        with self.lock:
            return [(r[0], r[1]) for r in self.con.execute(f"DESCRIBE {view}").fetchall()]
