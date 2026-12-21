import json
import pytest
from ldl.ai import agent as ag
from ldl.ai.eval import QUESTIONS, same_result, score

QS = json.loads(QUESTIONS.read_text(encoding="utf-8"))


def test_eval_set_has_20_unique_questions():
    assert len(QS) == 20 and len({q["id"] for q in QS}) == 20 and len({q["question"] for q in QS}) == 20


def test_every_gold_query_runs_and_is_non_empty(layer):
    for q in QS:
        cols, rows = layer.query_readonly(q["sql"])
        assert rows, q["id"]


@pytest.mark.parametrize("sql", [
    "DROP VIEW mart.customer_360", "SELECT 1; DROP VIEW mart.customer_360",
    "SELECT * FROM shop.orders", "SELECT * FROM read_csv('x.csv')", "SELECT * FROM live_fx",
    "SELECT * FROM information_schema.tables", "COPY (SELECT 1) TO 'x.csv'", "ATTACH 'a.db'",
])
def test_guard_blocks_unsafe_sql(layer, sql):
    with pytest.raises(Exception):
        layer.query_readonly(sql)


def test_guard_allows_cte_and_caps_rows(layer):
    cols, rows = layer.query_readonly("WITH t AS (SELECT * FROM base.orders) SELECT order_id FROM t", max_rows=7)
    assert len(rows) == 7


def test_catalog_lists_only_logical_views(layer):
    cat = ag.build_catalog(layer)
    assert "mart.customer_360" in cat and "lifetime_revenue_usd" in cat and "shop." not in cat


def test_extract_sql():
    assert ag.extract_sql("Sure:\n```sql\nSELECT 1;\n```") == "SELECT 1"
    assert ag.extract_sql("SELECT 2") == "SELECT 2"


def test_same_result_rules():
    assert same_result([(1.001, "a")], [(1.0, "a")], ordered=True)
    assert same_result([(1,), (2,)], [(2,), (1,)], ordered=False)
    assert not same_result([(1,), (2,)], [(2,), (1,)], ordered=True)
    assert not same_result([(1,)], [(1,), (1,)], ordered=False)


# The next tests use a scripted STUB in place of the model. They test the harness only; they say nothing about model quality.
class Stub:
    def __init__(self, replies): self.replies = list(replies); self.messages = self
    def create(self, **kw):
        text = self.replies.pop(0)
        return type("R", (), {"content": [type("B", (), {"type": "text", "text": text})()]})()


def test_harness_scores_stubbed_model_and_retries_once(layer):
    qs = QS[:2]
    replies = ["```sql\nSELECT COUNT(*) FROM nope\n```", f"```sql\n{qs[0]['sql']}\n```", "```sql\nSELECT 1\n```"]
    a = ag.Agent(layer, client=Stub(replies), model="stub")
    res = score(layer, a.ask, qs)
    assert [r["correct"] for r in res] == [True, False]
    assert res[0]["attempts"] == 2 and res[1]["attempts"] == 1


def test_agent_gives_up_after_retry(layer):
    a = ag.Agent(layer, client=Stub(["```sql\nDROP VIEW x\n```", "```sql\nSELECT * FROM shop.orders\n```"]), model="stub")
    out = a.ask("anything")
    assert out["error"] and out["attempts"] == 2 and out["rows"] == []


def test_guard_reads_the_parse_tree_not_the_sql_text(layer, data_dir):
    # The first five got past the earlier regex guard and returned rows; the rest are CTE-scope and DESCRIBE tricks.
    csv, pq = (str(data_dir / f).replace("\\", "/") for f in ("products.csv", "products.parquet"))
    for sql in [f"SELECT * FROM '{csv}'",
                f"SELECT x.* FROM mart.customer_360 c, parquet_scan('{pq}') x",
                'SELECT table_name FROM "information_schema"."tables"',
                "SELECT s.name FROM base.products p, duckdb_settings() s",
                "SELECT (SELECT COUNT(*) FROM sqlite_master)",
                "WITH live_fx AS (SELECT * FROM live_fx) SELECT * FROM live_fx",
                "SELECT * FROM (WITH live_fx AS (SELECT 1 AS c) SELECT * FROM live_fx) a, live_fx b",
                "SELECT * FROM (DESCRIBE mart.customer_360)"]:
        with pytest.raises(PermissionError):
            layer.query_readonly(sql)


def test_guard_accepts_any_spelling_of_a_logical_view(layer):
    n = layer.query("SELECT COUNT(*) FROM mart.customer_360")[1]
    assert layer.query_readonly('SELECT COUNT(*) FROM "mart"."customer_360"')[1] == n
    assert layer.query_readonly("SELECT COUNT(*) FROM MART.CUSTOMER_360")[1] == n
    # words the old text blocklist rejected are harmless inside a string literal
    assert layer.query_readonly("SELECT COUNT(*) FROM base.reviews WHERE text = 'load shop copy'")[1] == [(0,)]
    assert len(layer.query_readonly("SELECT r FROM range(3) t(r)")[1]) == 3
