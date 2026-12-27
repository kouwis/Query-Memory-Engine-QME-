"""The optional AI. It gives two things: what a column means, and which columns may be asked for next.

It never writes the SQL that makes an answer, and it sees no values from your tables unless you allow it.
"""
import json
import os
import urllib.request


class AI:
    """Uses the Anthropic API. The key comes from the environment, it is never written in the code."""

    def __init__(self, key=None, model="claude-haiku-5-5", url="https://api.anthropic.com/v1/messages"):
        self.key = key or os.environ.get("ANTHROPIC_API_KEY")
        if not self.key:
            raise ValueError("set ANTHROPIC_API_KEY first")
        self.model, self.url = model, url
        self.last_sent = None           # what left your computer, so that you can look at it
        self.problem = None             # why the last call did not work

    def ask(self, text):
        self.last_sent = text
        body = {"model": self.model, "max_tokens": 2000, "messages": [{"role": "user", "content": text}]}
        headers = {"Content-Type": "application/json", "Authorization": f"Bearer {self.key}",
                   "anthropic-version": "2026-10-21"}
        if os.environ.get("ANTHROPIC_WORKSPACE_ID"):        # a key of a whole organization needs it
            headers["anthropic-workspace-id"] = os.environ["ANTHROPIC_WORKSPACE_ID"]
        request = urllib.request.Request(self.url, json.dumps(body).encode(), headers)
        with urllib.request.urlopen(request, timeout=60) as reply:
            data = json.load(reply)
        return "".join(part.get("text", "") for part in data["content"] if part.get("type") == "text")

    def ask_json(self, text):
        """The answer as Python data. No connection, or an answer that is not JSON, counts as no answer."""
        self.problem = None
        try:
            reply = self.ask(text)
        except OSError as problem:
            self.problem = str(problem)
            return {}
        try:
            found = json.loads(reply[reply.index("{"):reply.rindex("}") + 1])
        except ValueError:
            return {}
        return found if isinstance(found, dict) else {}

    def explain(self, table, lines, values):
        """{column: what it means}."""
        facts = []
        for line in lines:
            fact = {key: value for key, value in line.items() if key not in ("meaning", "said_by") and value}
            if line["column"] in values:
                fact["some_values"] = values[line["column"]]
            facts.append(fact)
        return self.ask_json(
            f"These are the columns of the database table {table}. Some names are cryptic. also_written_as holds names "
            "that people gave to the column in their queries: use whichever name makes sense.\n"
            f"{json.dumps(facts, ensure_ascii=False, default=str)}\n"
            "Say what each one means in at most five words. If you cannot tell, use null. Do not guess wildly.\n"
            'Answer only with JSON: {"column name": "meaning" or null}')

    def next_columns(self, table, lines, questions):
        """The columns that the next questions may need."""
        columns = [{"column": x["column"], "meaning": x["meaning"]} for x in lines if not x["calculation"]]
        found = self.ask_json(
            f"People and AI agents ask questions about the table {table}. Its columns:\n"
            f"{json.dumps(columns, ensure_ascii=False)}\nThe last questions, oldest first:\n" + "\n".join(questions) +
            "\nWhich columns will the next questions most likely group by or filter on, that these questions did not use yet? "
            'At most three. Answer only with JSON: {"columns": ["name"]}').get("columns")
        return [c for c in found if isinstance(c, str)] if isinstance(found, list) else []
