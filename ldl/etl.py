"""Classic ETL: copy every source into a separate DuckDB file, then build the same marts as tables."""
import duckdb
from . import views
from .sources import Sources, fetch_inventory, parse_reference_xml
from .virtual import _q, products_scan


def run_etl(src: Sources, target):
    con = duckdb.connect(str(target))
    con.execute("INSTALL sqlite; LOAD sqlite; CREATE SCHEMA IF NOT EXISTS base; CREATE SCHEMA IF NOT EXISTS mart;")
    con.execute(f"ATTACH '{_q(src.sqlite)}' AS shop (TYPE sqlite, READ_ONLY)")
    con.register("live_inventory", fetch_inventory(src.inventory_client))
    fx, costs = parse_reference_xml(src.xml)
    con.register("live_fx", fx); con.register("live_costs", costs)
    for name, (_, _, sql) in views.BASE.items():          # extract + load (full copy)
        con.execute(f"CREATE OR REPLACE TABLE {name} AS " + sql.format(products_scan=products_scan(src),
                                                                       reviews=_q(src.reviews)))
    for name, (_, _, sql) in views.MART.items():          # transform
        con.execute(f"CREATE OR REPLACE TABLE {name} AS " + sql)
    con.execute("DETACH shop; CHECKPOINT")
    return con
