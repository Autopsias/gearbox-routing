"""Computing spend from raw token counts, when Phoenix will not cost it itself.

Split out of phoenix_api.py, when that file reached the 500-line
production limit. The seam is a real one and the two halves answer different
questions. phoenix_api reads what Phoenix ALREADY measured — its own cost rows,
on its own clock, in one cheap trip. This module answers "what did the last 30
days actually cost" for spans Phoenix will never price, by reading its list
prices and the token counts and doing the arithmetic here.

It is also the expensive half. Phoenix prices LLM-kind spans only, so the tokens
on chain, tool and evaluator spans are real money it will never bill for — and
finding them costs one filtered scan per model per window. That is why
everything here runs under its own timeout and its own wall-clock budget, and
why a partial answer is a first-class result rather than an error.

This module imports from phoenix_api, never the other way.
"""

import json
import re
import time

from phoenix_api import (
    PhoenixError,
    TIMEOUT_S,
    WINDOWS,
    blank_row,
    model_name_of,
    post,
    time_range,
)

# Discovery only: enough spans to NAME the models, never to total them. A filtered
# aggregate costs Phoenix a full scan of the window, so the collector buys a short
# name list cheaply and then pays for one scan per name it found. 50 names at once
# on a large host took minutes and left Phoenix refusing a bare projects query
# afterwards — hence both caps. The model cap has
# room above the names a host really uses on purpose: landing exactly ON the cap
# is indistinguishable from overflowing it, so a tight cap reports every complete
# list as possibly truncated.
SAMPLE_SPANS = 25
PRICED_MODELS_MAX = 12
# The pricing pass runs on its OWN clock, and these two numbers are why. On a
# large host the measured half of a probe costs about a second and the pricing half
# more than a minute: it names the models, then does one filtered scan per model per
# window. A single scan alone blows the 10s probe timeout. A 30-day
# total does not move in an hour, so it is computed a few times a day and copied
# forward in between, under its own `priced_at` stamp.
PRICED_TIMEOUT_S = 300
PRICED_MAX_AGE_H = 6
# And this is what bounds the pass as a WHOLE. Three snapshot runs on 2026-09-17
# cost about 33 minutes of wall clock between them: every call above carries its own
# 300s timeout, and a slow host multiplies them with nothing to stop it.
PRICED_BUDGET_S = 120

def token_prices(url, timeout=TIMEOUT_S):
    """-> [(compiled namePattern, {tokenType: USD per million})], Phoenix's own rows.

    The collector never carries a price table. Phoenix already holds one — the rows
    under Settings -> Models — and it is the same table that produced every figure
    it DOES cost, so reading it keeps the computed line and the measured line on one
    set of prices. A host with no rows gives [], and nothing is priced from tokens.
    """
    query = ("{ generativeModels { edges { node { namePattern "
             "tokenPrices { tokenType costPerMillionTokens } } } } }")
    out = []
    connection = post(url, query, timeout).get("generativeModels") or {}
    for edge in connection.get("edges") or []:
        node = edge.get("node") or {}
        try:
            pattern = re.compile(node.get("namePattern") or "")
        except re.error:
            continue  # a row Phoenix can use and re does not: skip it, never guess
        costs = {price.get("tokenType"): price.get("costPerMillionTokens")
                 for price in node.get("tokenPrices") or []}
        if costs:
            out.append((pattern, costs))
    return out


def _sample_names(url, pid, window, condition, timeout):
    """-> the distinct llm.model_name values on ONE page of matching spans."""
    query = (f"{{ node(id: {json.dumps(pid)}) {{ ... on Project {{ "
             f"spans(timeRange: {window}, "
             f"filterCondition: {json.dumps(condition)}, "
             f"first: {SAMPLE_SPANS}) {{ edges {{ node {{ attributes }} }} }} }} }} }}")
    spans = ((post(url, query, timeout).get("node") or {}).get("spans") or {})
    names = set()
    for edge in spans.get("edges") or []:
        name = model_name_of((edge.get("node") or {}).get("attributes"))
        if name:
            names.add(name)
    return names


def models_in_spans(url, pid, window, timeout=TIMEOUT_S):
    """-> (every llm.model_name that spends in the window, whether the cap was hit).

    Each round asks for a page of spans whose model is NOT one already found, so a
    round that returns nothing new proves no span is left outside the set. That is a
    proof, where one page is only a sample: a host can write the same model under two
    spellings, and a single page found one spelling in the 30-day window and the
    other in the 7-day one, so the 30-day total came out SMALLER than the 7-day one.
    """
    base = "llm.token_count.total > 0 and llm.model_name is not None"
    found = []
    while len(found) < PRICED_MODELS_MAX:
        condition = base + "".join(f" and llm.model_name != '{n}'" for n in found)
        new = sorted(n for n in _sample_names(url, pid, window, condition, timeout)
                     if n not in found)
        if not new:
            return sorted(found), False  # nothing outside the set: the list is complete
        found.extend(new)
    return sorted(found)[:PRICED_MODELS_MAX], True


def tokens_of_models(url, pid, window, names, timeout=TIMEOUT_S):
    """-> ({name: (prompt, completion) tokens}, every token in the window), ONE trip.

    Phoenix prices LLM-kind spans only, so none of this can be read from costSummary:
    the tokens live on chain, tool and evaluator spans. tokenCountPrompt does take a
    filterCondition, though, and that is kind-blind — which is the whole trick.

    The unfiltered `total` rides along free, and it is the only honest denominator
    for "tokens reached": costSummary counts the PRICED tokens alone, so comparing
    against it showed more tokens seen than counted.
    """
    parts = []
    for i, name in enumerate(names):
        where = json.dumps(f"llm.model_name == '{name}'")
        parts.append(f"p{i}: tokenCountPrompt(timeRange: {window}, filterCondition: {where}) "
                     f"c{i}: tokenCountCompletion(timeRange: {window}, filterCondition: {where})")
    query = (f"{{ node(id: {json.dumps(pid)}) {{ ... on Project {{ "
             f"total: tokenCountTotal(timeRange: {window}) "
             + " ".join(parts) + " } } }")
    node = post(url, query, timeout).get("node") or {}
    return ({name: (int(node.get(f"p{i}") or 0), int(node.get(f"c{i}") or 0))
             for i, name in enumerate(names)}, int(node.get("total") or 0))


def price_of(name, prices):
    """-> (input USD per million, output USD per million) for a model, or None."""
    for pattern, costs in prices:
        if pattern.search(name) and costs.get("input") is not None:
            return costs["input"], costs.get("output") or 0.0
    return None


def priced_from_tokens(url, pid, window, prices, names, timeout=TIMEOUT_S):
    """-> ({model: row with usd_from_tokens}, tokens this pass priced, tokens present).

    This is the answer to 'what did the last 30 days cost', for a project whose spans
    carry the wrong kind. Phoenix will never cost those spans — a price row does not
    change a span's kind — so the figure is computed here and kept in its OWN field.
    `usd` stays exactly what Phoenix measured, and the page reports the two apart.
    """
    if not (prices and names):
        return {}, 0, 0
    rows, reached = {}, 0
    tokens, present = tokens_of_models(url, pid, window, names, timeout)
    for name, (prompt, completion) in tokens.items():
        if not (prompt or completion):
            continue
        reached += prompt + completion
        row = {**blank_row(), "usd": None, "tokens": prompt + completion,
               "prompt_tokens": prompt, "completion_tokens": completion}
        rate = price_of(name, prices)
        if rate:
            row["usd_from_tokens"] = prompt / 1e6 * rate[0] + completion / 1e6 * rate[1]
        rows[name] = row
    return rows, reached, present

def price_host(url, now, projects, timeout=PRICED_TIMEOUT_S, budget=PRICED_BUDGET_S):
    """-> the computed-spend block for one host, or {} when it has no price rows.

    This is the answer to 'what did the last 30 days cost', for a project whose spans
    carry the wrong kind. Phoenix prices LLM-kind spans only, so tokens on a chain,
    tool or evaluator span are real money it will never bill for — and a price row
    does not change a span's kind, so no amount of configuration makes Phoenix answer
    this. The figure is computed here, from Phoenix's OWN list prices, and it is kept
    in its own field: `usd` stays exactly what Phoenix measured.

    `budget` bounds the whole pass, and `left()` is what makes that true: checking
    the deadline between calls is not enough, because ONE call may sit on a 300s
    timeout. A snapshot with a
    120s budget still blocked for minutes on a single socket, at 0% CPU. So every call
    gets the time that is left, and the ceiling is the budget. A pass that runs out
    prices FEWER projects and says so with `partial`; it never prices one wrongly.

    Running out has TWO shapes and both must survive here. The deadline can pass
    between calls, and a call can hit it from the inside and raise: one filtered scan timed out, the TimeoutError left this function, and the caller
    swallowed the whole pass. Everything already priced went with it and the host
    reported no computed spend at all. So a timing-out call costs its own project,
    never the pass.
    """
    deadline = time.monotonic() + budget

    def left():
        return max(1, min(timeout, deadline - time.monotonic()))

    def within_budget(call, fallback):
        """Run one priced call. -> (its result, True) or (fallback, False) if time ran out."""
        if time.monotonic() >= deadline:
            return fallback, False
        try:
            return call(), True
        except (OSError, PhoenixError):
            # Only the clock is caught here. A schema or parse fault is a different
            # fault with a different fix, and must not read as slowness.
            return fallback, False

    prices = token_prices(url, left())
    if not (prices and projects):
        return {}
    projects = [{"id": pid, "name": name} for name, pid in projects.items()]
    # Names come from the WIDEST window only, once per project, and every narrower
    # window reuses them. A 7-day window sits inside the 30-day one, so it can hold
    # no model the wide pass missed — and naming the models is a third of the cost.
    widest = time_range(max(WINDOWS), now)
    catalog, partial = {}, False
    for project in projects:
        found, ok = within_budget(
            lambda p=project: models_in_spans(url, p["id"], widest, left()), ([], False))
        catalog[project["id"]] = found
        partial = partial or not ok
    windows, totals = {}, {}
    for days in WINDOWS:
        window = time_range(days, now)
        by_project, usd, reached, present, capped = {}, 0.0, 0, 0, False
        for project in projects:
            names, project_capped = catalog.get(project["id"], ([], False))
            (rows, project_reached, project_present), ok = within_budget(
                lambda p=project, n=names: priced_from_tokens(
                    url, p["id"], window, prices, n, left()), ({}, 0, 0))
            partial = partial or not ok
            reached += project_reached
            present += project_present
            capped = capped or project_capped
            usd += sum(r["usd_from_tokens"] for r in rows.values()
                       if r.get("usd_from_tokens") is not None)
            by_project[project.get("name") or project["id"]] = rows
        windows[f"{days}d"] = by_project
        totals[f"{days}d"] = {"usd": round(usd, 6), "tokens_reached": reached,
                              "tokens_present": present, "capped": capped,
                              "partial": partial}
    return {"at": now.isoformat(timespec="seconds"), "windows": windows,
            "totals": totals, "partial": partial}