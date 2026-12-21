"""Text-to-SQL over the LOGICAL views only. The view catalog (names, descriptions, columns) is the semantic layer."""
import os, re
from .. import views

DEFAULT_MODEL = os.environ.get("LDL_MODEL", "claude-haiku-5-5")
SYSTEM = ("You translate business questions into one DuckDB SQL SELECT statement. "
          "Use ONLY the views listed in the catalog, referenced with their schema prefix (e.g. mart.customer_360). "
          "Return only the SQL inside a ```sql fenced block. Select only the columns the question asks for. "
          "Round money to 2 decimals. Break ties deterministically.")


def build_catalog(layer):
    out = []
    for name, (_, desc, _) in views.ALL.items():
        cols = ", ".join(f"{c} {t}" for c, t in layer.columns(name))
        out.append(f"- {name}: {desc}\n  columns: {cols}")
    return "\n".join(out)


def extract_sql(text):
    m = re.search(r"```(?:sql)?\s*(.*?)```", text, flags=re.S | re.I)
    return (m.group(1) if m else text).strip().rstrip(";")


class Agent:
    def __init__(self, layer, client=None, model=DEFAULT_MODEL):
        if client is None:
            import anthropic
            client = anthropic.Anthropic()
        self.layer, self.client, self.model = layer, client, model
        self.catalog = build_catalog(layer)

    def _complete(self, messages):
        # No temperature: current Claude models reject non-default sampling parameters with a 400.
        # max_tokens leaves room for the model's default thinking, which counts toward the cap.
        r = self.client.messages.create(model=self.model, max_tokens=4096,
                                        system=f"{SYSTEM}\n\nCatalog:\n{self.catalog}", messages=messages)
        return "".join(b.text for b in r.content if getattr(b, "type", "") == "text")

    def ask(self, question, retries=1):
        """Returns dict(sql, columns, rows, error, attempts). One repair attempt if the SQL fails to run."""
        messages = [{"role": "user", "content": question}]
        sql = err = None
        for attempt in range(1, retries + 2):
            text = self._complete(messages)
            sql = extract_sql(text)
            try:
                cols, rows = self.layer.query_readonly(sql)
                return {"sql": sql, "columns": cols, "rows": rows, "error": None, "attempts": attempt}
            except Exception as e:  # SQL error or guard violation: feed back once
                err = f"{type(e).__name__}: {e}"
                messages += [{"role": "assistant", "content": text},
                             {"role": "user", "content": f"That failed with: {err}\nReturn a corrected SQL."}]
        return {"sql": sql, "columns": [], "rows": [], "error": err, "attempts": retries + 1}
