"""Run the frozen 20-question eval. Needs ANTHROPIC_API_KEY; never fabricates results.

  python -m ldl.ai.eval --out results/ai_eval.json
"""
import argparse, datetime, decimal, json, os, sys, tempfile
from pathlib import Path

QUESTIONS = Path(__file__).with_name("eval_questions.json")


def norm(v):
    if isinstance(v, (float, decimal.Decimal)):
        return round(float(v), 2)
    if isinstance(v, (datetime.date, datetime.datetime)):
        return v.isoformat()
    return v


def same_result(gold_rows, got_rows, ordered):
    g = [tuple(norm(x) for x in r) for r in gold_rows]
    a = [tuple(norm(x) for x in r) for r in got_rows]
    return (g == a) if ordered else (sorted(g, key=repr) == sorted(a, key=repr))


def score(layer, agent_ask, questions):
    results = []
    for q in questions:
        _, gold = layer.query(q["sql"])
        ordered = "order by" in q["sql"].lower()
        out = agent_ask(q["question"])
        ok = out["error"] is None and same_result(gold, out["rows"], ordered)
        results.append({"id": q["id"], "question": q["question"], "correct": ok, "attempts": out["attempts"],
                        "error": out["error"], "model_sql": out["sql"], "gold_sql": q["sql"],
                        "gold_rows": [list(map(norm, r)) for r in gold[:5]],
                        "model_rows": [list(map(norm, r)) for r in out["rows"][:5]]})
    return results


def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--out", default="results/ai_eval.json")
    ap.add_argument("--data", default="data/raw"); ap.add_argument("--model", default=None)
    a = ap.parse_args()
    if not os.environ.get("ANTHROPIC_API_KEY"):
        sys.exit("ANTHROPIC_API_KEY is not set: the eval was NOT run and no results were written.")
    from fastapi.testclient import TestClient
    from ..inventory_api import create_app
    from ..sources import Sources
    from ..virtual import VirtualLayer
    from .agent import DEFAULT_MODEL, Agent
    data = Path(a.data)
    layer = VirtualLayer(Sources(data, TestClient(create_app(data / "inventory.json"))))
    agent = Agent(layer, model=a.model or DEFAULT_MODEL)
    res = score(layer, agent.ask, json.loads(QUESTIONS.read_text(encoding="utf-8")))
    summary = {"model": agent.model, "correct": sum(r["correct"] for r in res), "total": len(res),
               "date": datetime.date.today().isoformat(), "results": res}
    Path(a.out).parent.mkdir(parents=True, exist_ok=True)
    Path(a.out).write_text(json.dumps(summary, indent=1, default=str), encoding="utf-8")
    print(f"{summary['correct']}/{summary['total']} correct with {agent.model} -> {a.out}")


if __name__ == "__main__":
    main()
