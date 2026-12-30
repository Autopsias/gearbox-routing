"""The loopback Phoenix the fleet tests run against, and the config they plant.

The responder speaks HTTP on a loopback port, so post() is exercised end to end,
and it can wear either of the two schema shapes the collector must handle: a
Phoenix with Project.topModelsByCost (14.6.0) and one with only spans.

Split out of test_collect_api_spend.py, when that file reached its
800-line bound. The tests split on the same seam the source did: the collector on
one side, the pricing pass on the other. This is what both sides stand on.
"""

import json
import re
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import pytest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))


PID = "UHJvamVjdDox"
PID2 = "UHJvamVjdDoy"
SHAPES = {"models": ["name", "costSummary", "topModelsByCost", "spans"],
          "spans": ["name", "costSummary", "spans"],
          "bare": ["name", "recordCount"]}


def cost(total, prompt=0, completion=0):
    return {"total": {"tokens": total[0], "cost": total[1]},
            "prompt": {"tokens": prompt}, "completion": {"tokens": completion}}


def priced_answer(query):
    """The three queries the token-pricing pass asks, or None for anything else."""
    if "generativeModels" in query:
        # Phoenix's own price rows. gpt-4o has one; mystery-1 deliberately does not,
        # so the collector must report its tokens with NO computed figure.
        return {"generativeModels": {"edges": [
            {"node": {"namePattern": r"^gpt-4o$", "tokenPrices": [
                {"tokenType": "input", "costPerMillionTokens": 2.5},
                {"tokenType": "output", "costPerMillionTokens": 10.0}]}},
            {"node": {"namePattern": "([", "tokenPrices": [  # not a regex: must be skipped
                {"tokenType": "input", "costPerMillionTokens": 999.0}]}},
        ]}}
    if "tokenCountPrompt" in query:
        # One aliased pair per model the discovery pass named, in that order.
        out = {}
        for alias, model in re.findall(r"p(\d+): tokenCountPrompt.*?model_name == .([^']+)",
                                       query):
            prompt, completion = phoenix_knobs.model_tokens.get(model, (0, 0))
            out[f"p{alias}"], out[f"c{alias}"] = prompt, completion
        out["total"] = phoenix_knobs.window_tokens
        return {"node": out}
    if "llm.token_count.total > 0" in query:  # the discovery sample, not a paged read
        # A page shows only what fits on it, and it honours the names the query has
        # already ruled out. `phoenix_knobs.span_page` is how many fit, so a fixture can hide
        # a model behind the first page exactly as example-project hides a second spelling.
        pool = ["gpt-4o"] + (["mystery-1"] if phoenix_knobs.span_unpriced else [])
        ruled_out = set(re.findall(r"model_name != .([^\']+)", query))
        page = [n for n in pool if n not in ruled_out][:phoenix_knobs.span_page]
        return {"node": {"spans": {"edges": [
            {"node": {"attributes": json.dumps({"llm.model_name": n})}} for n in page]}}}
    return None


# The fake Phoenix's knobs and counters; every `phoenix` fixture start resets them.
phoenix_knobs = SimpleNamespace()


class FakePhoenixServer(ThreadingHTTPServer):
    url: str
    queries: list[str]


def answer(query):
    """The fake Phoenix's reply to one query, chosen the way a real server would."""
    if "__type" in query:
        shape = phoenix_knobs.shape
        return {"__type": {"fields": [{"name": n} for n in SHAPES[shape]]}}
    if "projects(first" in query:
        phoenix_knobs.project_calls += 1
        if phoenix_knobs.no_projects:
            return {"projects": {"pageInfo": {"hasNextPage": False, "endCursor": None},
                                 "edges": []}}
        nodes = [{"id": PID, "name": "example-project-prod"}]
        if phoenix_knobs.two_projects:
            nodes.append({"id": PID2, "name": "example-project-eval"})
        if phoenix_knobs.project_pages > 1:  # one project per page, so every page has to be read
            nodes = [{"id": PID, "name": f"example-project-{phoenix_knobs.project_calls}"}]
        more = phoenix_knobs.project_calls < phoenix_knobs.project_pages
        return {"projects": {
            "pageInfo": {"hasNextPage": more, "endCursor": f"p-{phoenix_knobs.project_calls}"},
            "edges": [{"node": node} for node in nodes]}}
    if "topModelsByCost" in query:
        if json.dumps(PID2) in query:  # the second project: Phoenix has no price for it
            return {"node": {"costSummary": {"total": {"tokens": 50}},
                             "topModelsByCost": [
                                 {"name": "gpt-4o", "costSummary": cost((50, None), 40, 10)}]}}
        return {"node": {"costSummary": {"total": {"tokens": phoenix_knobs.project_tokens}},
                         "topModelsByCost": [
                             {"name": "gpt-4o", "costSummary": cost((300, 1.5), 200, 100)},
                             {"name": "claude-sonnet-4", "costSummary": cost((100, 0.25), 60, 40)}]}}
    priced = priced_answer(query)
    if priced is not None:
        return priced
    if "spans(" in query:
        phoenix_knobs.span_calls += 1
        edges = [
            {"node": {"attributes": json.dumps({"llm.model_name": "gpt-4o"}),
                      "costSummary": cost((200, 1.0), 150, 50)}},
            {"node": {"attributes": json.dumps({"llm": {"model_name": "gpt-4o"}}),
                      "costSummary": cost((100, 0.5), 50, 50)}},
            # a span Phoenix cannot attribute to a model: 999 tokens with no llm.model_name
            {"node": {"attributes": "{}", "costSummary": cost((999, 9.0))}},
        ]
        if phoenix_knobs.span_unpriced:
            # a model Phoenix has no price for: real tokens, cost null (not zero)
            edges.append({"node": {"attributes": json.dumps({"llm.model_name": "mystery-1"}),
                                   "costSummary": cost((40, None), 30, 10)}})
        more = phoenix_knobs.span_calls < phoenix_knobs.span_pages
        return {"node": {"spans": {
            "pageInfo": {"hasNextPage": more, "endCursor": f"cursor-{phoenix_knobs.span_calls}"},
            "edges": edges}}}
    raise AssertionError(f"the fake Phoenix was asked something unexpected: {query}")


@pytest.fixture
def phoenix():
    """A loopback Phoenix. `phoenix.shape` picks the schema it exposes."""
    seen = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            seen.append(body["query"])
            payload = json.dumps({"data": answer(body["query"])}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, *_):
            pass

    server = FakePhoenixServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    phoenix_knobs.shape = "models"
    phoenix_knobs.project_tokens = 400  # exactly what the two model rows add up to
    phoenix_knobs.two_projects = False
    phoenix_knobs.no_projects = False   # a Phoenix that has received nothing yet
    phoenix_knobs.project_calls = 0
    phoenix_knobs.project_pages = 1
    phoenix_knobs.span_calls = 0
    phoenix_knobs.span_pages = 1
    phoenix_knobs.span_unpriced = False
    # Big round numbers so the expected USD is readable: gpt-4o at $2.50 in / $10 out
    # is 400_000/1e6*2.5 + 200_000/1e6*10 = $3.00 exactly, and deliberately NOT the
    # $1.50 Phoenix reports for the same model, so the two can never be confused.
    phoenix_knobs.model_tokens = {"gpt-4o": (400_000, 200_000), "mystery-1": (40, 10)}
    phoenix_knobs.span_page = 25          # a whole discovery page fits, unless a test shrinks it
    phoenix_knobs.window_tokens = 900_000  # every token in the window: MORE than the models above
    server.url = f"http://127.0.0.1:{server.server_address[1]}"
    server.queries = seen
    yield server
    server.shutdown()


def config(tmp_path, url=None, extra_repos=()):
    (tmp_path / "example-project").mkdir(exist_ok=True)  # a configured path that does not exist is an alert
    repo = {"name": "example-project", "path": str(tmp_path / "example-project")}
    if url:
        repo["phoenix"] = {"url": url, "reach": "tunnel"}
    return {"repos": [repo, *extra_repos], "cost_repos": [],
            "cache_path": tmp_path / "api_spend.json", "network": True, "timeout": 5}
