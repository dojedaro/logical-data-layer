"""The logical layer: base views (one per source) and derived views (the virtual data mart).

Each entry: name -> (kind, description, SQL). `kind` says where the data lives.
SQL may use {placeholders} for file paths. Descriptions double as the semantic layer for the AI agent.
"""
BASE = {
 "base.customers": ("sqlite", "Customers from the relational shop DB. One row per customer.",
   "SELECT customer_id, name, email, region, segment, CAST(signup_date AS DATE) AS signup_date FROM shop.customers"),
 "base.orders": ("sqlite", "Orders from the relational shop DB. amount_local is in the order currency (see currency).",
   "SELECT order_id, customer_id, product_id, quantity, CAST(order_date AS DATE) AS order_date, currency, amount_local FROM shop.orders"),
 "base.products": ("file", "Product catalogue read from a CSV/Parquet file.",
   "SELECT product_id, product_name, category, CAST(launch_date AS DATE) AS launch_date FROM {products_scan}"),
 "base.reviews": ("file", "Customer reviews, JSON documents read from a .jsonl file (rating 1-5).",
   "SELECT review_id, customer_id, product_id, rating, text, CAST(created AS DATE) AS created "
   "FROM read_json('{reviews}', format='newline_delimited', columns={{review_id:'INTEGER', customer_id:'INTEGER', "
   "product_id:'VARCHAR', rating:'INTEGER', text:'VARCHAR', created:'VARCHAR'}})"),
 "base.inventory": ("rest", "Live stock level and current list price per product from the inventory REST API.",
   "SELECT product_id, stock_qty, list_price_usd, warehouse FROM live_inventory"),
 "base.fx_rates": ("xml", "Exchange rates from the XML feed: per_usd = units of currency per 1 USD.",
   "SELECT currency, per_usd FROM live_fx"),
 "base.supplier_costs": ("xml", "Supplier unit cost in USD per product from the XML feed.",
   "SELECT product_id, supplier, unit_cost_usd FROM live_costs"),
}

MART = {
 "mart.customer_360": ("derived",
   "One row per customer: region, segment, order_count, lifetime_revenue_usd (all orders converted to USD), "
   "last_order_date, avg_rating and review_count from reviews.",
   """SELECT c.customer_id, c.name, c.region, c.segment, c.signup_date,
       COALESCE(oa.order_count, 0) AS order_count,
       COALESCE(oa.lifetime_revenue_usd, 0) AS lifetime_revenue_usd,
       oa.last_order_date, rv.avg_rating, COALESCE(rv.review_count, 0) AS review_count
FROM base.customers c
LEFT JOIN (SELECT o.customer_id, COUNT(*) AS order_count,
                  ROUND(SUM(o.amount_local / f.per_usd), 2) AS lifetime_revenue_usd, MAX(o.order_date) AS last_order_date
           FROM base.orders o JOIN base.fx_rates f ON o.currency = f.currency GROUP BY o.customer_id) oa
  ON oa.customer_id = c.customer_id
LEFT JOIN (SELECT customer_id, ROUND(AVG(rating), 2) AS avg_rating, COUNT(*) AS review_count
           FROM base.reviews GROUP BY customer_id) rv ON rv.customer_id = c.customer_id"""),
 "mart.revenue_by_region_usd": ("derived",
   "Revenue in USD by customer region and calendar month (order_month = first day of month): orders, units, revenue_usd.",
   """SELECT c.region, DATE_TRUNC('month', o.order_date)::DATE AS order_month, COUNT(*) AS orders,
       SUM(o.quantity) AS units, ROUND(SUM(o.amount_local / f.per_usd), 2) AS revenue_usd
FROM base.orders o JOIN base.customers c ON c.customer_id = o.customer_id
JOIN base.fx_rates f ON f.currency = o.currency
GROUP BY c.region, DATE_TRUNC('month', o.order_date)"""),
 "mart.product_performance": ("derived",
   "One row per product: units_sold, revenue_usd, live stock_qty and list_price_usd, supplier unit_cost_usd, "
   "margin_pct = (list price - cost) / list price * 100, low_stock = stock_qty < 20.",
   """SELECT p.product_id, p.product_name, p.category, COALESCE(s.units_sold, 0) AS units_sold,
       COALESCE(s.revenue_usd, 0) AS revenue_usd, i.stock_qty, i.list_price_usd, sc.unit_cost_usd,
       ROUND((i.list_price_usd - sc.unit_cost_usd) / i.list_price_usd * 100, 2) AS margin_pct,
       i.stock_qty < 20 AS low_stock
FROM base.products p
LEFT JOIN (SELECT o.product_id, SUM(o.quantity) AS units_sold, ROUND(SUM(o.amount_local / f.per_usd), 2) AS revenue_usd
           FROM base.orders o JOIN base.fx_rates f ON o.currency = f.currency GROUP BY o.product_id) s ON s.product_id = p.product_id
LEFT JOIN base.inventory i ON i.product_id = p.product_id
LEFT JOIN base.supplier_costs sc ON sc.product_id = p.product_id"""),
}

ALL = {**BASE, **MART}
# For ETL: the same mart SQL is reused, so any change to a definition applies to both architectures.
