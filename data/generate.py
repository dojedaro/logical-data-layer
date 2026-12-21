"""Generate the synthetic retail dataset (fixed seed) for every source system.

Writes into <out>/:
  shop.sqlite        relational source (customers, orders)
  products.csv/.parquet   file source
  inventory.json     backing data for the mock REST inventory API
  reference.xml      FX rates + supplier unit costs (XML feed)
  reviews.jsonl      JSON documents (NOT MongoDB; a stand-in for a document store)
"""
import argparse, json, random, sqlite3
from datetime import date, timedelta
from pathlib import Path
from xml.sax.saxutils import quoteattr

REGIONS = {"Korea": "KRW", "Japan": "JPY", "Europe": "EUR", "UK": "GBP", "North America": "USD"}
RATES = {"KRW": 1350.0, "JPY": 150.0, "EUR": 0.92, "GBP": 0.79, "USD": 1.0}  # units per 1 USD
CATEGORIES = ["Electronics", "Home", "Apparel", "Sports", "Beauty", "Toys"]
SEGMENTS = ["consumer", "small_business", "enterprise"]


def generate(out, seed=42, n_customers=2000, n_orders=50000, n_products=200):
    out = Path(out); out.mkdir(parents=True, exist_ok=True)
    rnd = random.Random(seed)
    start = date(2025, 1, 1)

    products = []
    for i in range(1, n_products + 1):
        cat = rnd.choice(CATEGORIES)
        price = round(rnd.uniform(5, 400), 2)
        products.append({"product_id": f"P{i:04d}", "product_name": f"{cat} item {i}", "category": cat,
                         "launch_date": str(start + timedelta(days=rnd.randint(-300, 300))), "base_price_usd": price})
    pd_ = {p["product_id"]: p for p in products}

    # --- relational source
    db = out / "shop.sqlite"
    db.unlink(missing_ok=True)
    con = sqlite3.connect(db)
    con.executescript("""
    CREATE TABLE customers(customer_id INTEGER PRIMARY KEY, name TEXT, email TEXT, region TEXT, segment TEXT, signup_date TEXT);
    CREATE TABLE orders(order_id INTEGER PRIMARY KEY, customer_id INTEGER REFERENCES customers, product_id TEXT,
                        quantity INTEGER, order_date TEXT, currency TEXT, amount_local REAL);
    CREATE INDEX ix_orders_customer ON orders(customer_id);""")
    customers = []
    for i in range(1, n_customers + 1):
        region = rnd.choice(list(REGIONS))
        customers.append((i, f"Customer {i}", f"user{i}@example.com", region, rnd.choice(SEGMENTS),
                          str(start - timedelta(days=rnd.randint(0, 700)))))
    con.executemany("INSERT INTO customers VALUES (?,?,?,?,?,?)", customers)
    reg = {c[0]: c[3] for c in customers}
    orders = []
    for i in range(1, n_orders + 1):
        cid = rnd.randint(1, n_customers); p = pd_[f"P{rnd.randint(1, n_products):04d}"]
        qty = rnd.randint(1, 5); cur = REGIONS[reg[cid]]
        amount = round(qty * p["base_price_usd"] * RATES[cur] * rnd.choice([1, 1, 1, 0.9, 0.8]), 2)
        orders.append((i, cid, p["product_id"], qty, str(start + timedelta(days=rnd.randint(0, 545))), cur, amount))
    con.executemany("INSERT INTO orders VALUES (?,?,?,?,?,?,?)", orders)
    con.commit(); con.close()

    # --- file sources
    import pyarrow as pa, pyarrow.csv as pacsv, pyarrow.parquet as pq
    tbl = pa.Table.from_pylist(products)
    pacsv.write_csv(tbl, out / "products.csv")
    pq.write_table(tbl, out / "products.parquet")

    # --- REST backing data
    inv = [{"product_id": p["product_id"], "stock_qty": rnd.randint(0, 300), "list_price_usd": p["base_price_usd"],
            "warehouse": rnd.choice(["ICN", "NRT", "FRA"])} for p in products]
    (out / "inventory.json").write_text(json.dumps(inv))

    # --- XML feed
    lines = ['<?xml version="1.0" encoding="UTF-8"?>', "<feed>", '  <rates base="USD">']
    lines += [f'    <rate currency="{c}" per_usd="{v}"/>' for c, v in RATES.items()]
    lines += ["  </rates>", "  <supplier_costs>"]
    for p in products:
        sup = quoteattr(rnd.choice(["Acme Supply", "Globex", "Initech"]))
        lines.append(f'    <item product_id="{p["product_id"]}" supplier={sup} unit_cost_usd="{round(p["base_price_usd"] * rnd.uniform(0.4, 0.8), 2)}"/>')
    lines += ["  </supplier_costs>", "</feed>"]
    (out / "reference.xml").write_text("\n".join(lines), encoding="utf-8")

    # --- JSON documents
    with open(out / "reviews.jsonl", "w", encoding="utf-8") as f:
        for i in range(1, 6001):
            f.write(json.dumps({"review_id": i, "customer_id": rnd.randint(1, n_customers),
                                "product_id": f"P{rnd.randint(1, n_products):04d}", "rating": rnd.randint(1, 5),
                                "text": rnd.choice(["great", "ok", "late delivery", "broken", "love it"]),
                                "created": str(start + timedelta(days=rnd.randint(0, 545)))}) + "\n")
    return out


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="data/raw"); ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--orders", type=int, default=50000)
    a = ap.parse_args()
    print("wrote", generate(a.out, a.seed, n_orders=a.orders))
