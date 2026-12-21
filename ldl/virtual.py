"""The virtual layer: a DuckDB connection that federates the sources through views. No data is materialized."""
import json, threading
import duckdb
from . import views
from .sources import INVENTORY_SCHEMA, Sources, fetch_inventory, parse_reference_xml

LIVE = {"rest", "xml"}                                   # source kinds that are re-read by every query that touches them
SAFE_TABLE_FUNCTIONS = {"unnest()", "range()", "generate_series()"}   # the only table functions untrusted SQL may call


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
        # Source kinds behind each view. views.ALL lists base views first, so a derived view finds its parents.
        self.deps = {}
        for name, (kind, _, sql) in views.ALL.items():
            self.deps[name] = {kind} if kind != "derived" else {kind}.union(
                *(self.deps[f"{s}.{t}"] for _, s, t in self._refs(sql)[0]))

    def _refs(self, sql):
        """What a SELECT reads, taken from DuckDB's own parse tree (not from regex over the SQL text).

        Returns (tables, other). tables: {(catalog, schema, name)}, lower-cased, without names that resolve to a
        CTE in scope. other: table functions and SHOW/DESCRIBE references. None if DuckDB cannot serialize the
        statement (not a SELECT, a syntax error, or syntax json_serialize_sql does not support, e.g. PIVOT).
        """
        with self.lock:
            tree = json.loads(self.con.execute("SELECT json_serialize_sql(?::VARCHAR)", [sql]).fetchall()[0][0])
        if tree.get("error"):
            return None
        tables, other = set(), set()

        def walk(node, ctes):
            if isinstance(node, list):
                for child in node:
                    walk(child, ctes)
            elif isinstance(node, dict):
                for cte in (node.get("cte_map") or {}).get("map", []):
                    walk(cte["value"], ctes)            # a CTE body sees earlier CTEs, not itself
                    ctes = ctes | {cte["key"].lower()}
                kind = node.get("type")
                if kind == "BASE_TABLE":
                    ref = tuple(str(node.get(k, "")).lower() for k in ("catalog_name", "schema_name", "table_name"))
                    if ref[:2] != ("", "") or ref[2] not in ctes:
                        tables.add(ref)
                elif kind == "TABLE_FUNCTION":
                    other.add(str((node.get("function") or {}).get("function_name", "?")).lower() + "()")
                elif kind == "SHOW_REF":
                    other.add("show/describe")
                for key, child in node.items():
                    if key != "cte_map":
                        walk(child, ctes)

        walk(tree, frozenset())
        return tables, other

    # -- freshness: live (REST/XML) sources are re-read whenever a query touches them
    def kinds_for(self, sql):
        """Source kinds a query depends on. If the statement cannot be analysed, assume every live source."""
        refs = self._refs(sql)
        if refs is None:
            return set(LIVE)
        return set().union(*(self.deps.get(f"{s}.{t}", set()) for _, s, t in refs[0]))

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
        """For untrusted SQL (the AI agent): one SELECT whose every table reference is a logical view or a CTE."""
        with self.lock:
            stmts = self.con.extract_statements(sql)
        if len(stmts) != 1 or stmts[0].type != duckdb.StatementType.SELECT:
            raise PermissionError("only a single SELECT statement is allowed")
        refs = self._refs(sql)
        if refs is None:
            raise PermissionError("the statement could not be analysed, so it is not allowed")
        tables, other = refs
        bad = sorted(".".join(p for p in r if p) for r in tables if r[0] or f"{r[1]}.{r[2]}" not in views.ALL)
        bad += sorted(other - SAFE_TABLE_FUNCTIONS)
        if bad:
            raise PermissionError(f"only logical views may be queried, got: {bad}")
        return self.query(f"SELECT * FROM ({sql.rstrip().rstrip(';')}) LIMIT {int(max_rows)}")

    def columns(self, view):
        with self.lock:
            return [(r[0], r[1]) for r in self.con.execute(f"DESCRIBE {view}").fetchall()]
