"""The Phoenix GraphQL client: everything that speaks to a Phoenix host.

Split out of collect_api_spend.py, when that file reached the
500-line production limit — the same cut that produced scan_clients.py. The seam
is the one the file already drew with its own banner: this module knows Phoenix
(HTTP, GraphQL, the 14.6.0 cost schema, the span fallback) and knows nothing
about the fleet config. collect_api_spend.py reads the config and the cache and
builds the snapshot section; it imports from here, never the other way.

The Phoenix 14.6.0 schema rules that are easy to break — the paired timeRange
arguments, the required start, the missing Span.model field — are written out in
collect_api_spend.py's header, which explains the collector as a whole.
"""

import json
import re
import urllib.error
import urllib.request
from datetime import timedelta
from pathlib import Path

WINDOWS = (7, 30)
TIMEOUT_S = 10
SPAN_PAGE = 500
SPAN_PAGES_MAX = 20  # ponytail: a cap, not a promise — a busier project reports truncated
PROJECT_PAGE = 100
PROJECT_PAGES_MAX = 50  # 5,000 projects; past that the host reports truncated too
COST_FIELDS = ("topModelsByCost", "costSummary", "spans")


class PhoenixError(Exception):
    """This host answered, but not with what the collector needs."""


class SchemaError(Exception):
    """This Phoenix exposes no cost at all — an empty section here would be a lie."""


# --------------------------------------------------------------------------
# GraphQL
# --------------------------------------------------------------------------
KEY_FILES = {}  # url -> file holding that host's Phoenix API key, from the fleet config


def add_key(request, url):
    """Add the host's key. A key file that cannot be used is an error, never an open host.

    Unredirected, so a redirect cannot carry the key to another address.
    """
    if url not in KEY_FILES:
        return
    path = Path(KEY_FILES[url]).expanduser()
    try:
        key = path.read_text().strip()
    except OSError as e:
        raise PhoenixError(f"cannot read its API key file {path}: {e.strerror}") from e
    # Checked here because http.client quotes a bad header value, the key, in its error.
    if not re.fullmatch(r"[!-~]+", key):
        raise PhoenixError(f"its API key file {path} does not hold exactly one key")
    request.add_unredirected_header("Authorization", f"Bearer {key}")


def post(url, query, timeout=TIMEOUT_S):
    """-> data. Raises PhoenixError on a GraphQL error, OSError when unreachable."""
    request = urllib.request.Request(
        url.rstrip("/") + "/graphql", data=json.dumps({"query": query}).encode(),
        headers={"Content-Type": "application/json"})
    add_key(request, url)
    with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310 — http(s) only
        payload = json.loads(response.read())
    if not isinstance(payload, dict):
        # Valid JSON that is not an object — an array, a bare number. Guard the
        # PARSE, not the type: payload.get raised AttributeError, which is not one
        # of the exceptions probe_one catches, so one odd answer aborted the whole
        # collection instead of marking that host unreachable.
        raise PhoenixError(f"GraphQL answered with {type(payload).__name__}, not an object")
    if payload.get("errors"):
        raise PhoenixError(payload["errors"][0].get("message", "unknown GraphQL error"))
    data = payload.get("data")
    if data is None:
        raise PhoenixError("GraphQL answered with no data")
    return data


def time_range(days, now):
    """Phoenix TimeRange literal for the last `days`, end right-exclusive."""
    end = now.replace(microsecond=0)
    start = end - timedelta(days=days)
    return (f'{{start: {json.dumps(start.isoformat())}, '
            f'end: {json.dumps(end.isoformat())}}}')


def project_fields(url, timeout=TIMEOUT_S):
    """The field names Project exposes on this host."""
    data = post(url, '{ __type(name: "Project") { fields { name } } }', timeout)
    node = data.get("__type") or {}
    return {f["name"] for f in (node.get("fields") or [])}


def list_projects(url, timeout=TIMEOUT_S):
    """-> (every project on the host, truncated).

    projects is a Relay connection, so asking for one page and stopping is a silent
    cap: on a host with more projects than the page holds, the ones past the cap
    contribute nothing and the total still reads as complete. Same defect as reading
    one page of spans, so it gets the same answer — page to the end, and when the
    page budget runs out first, say so instead of returning a partial list quietly.
    """
    out, cursor = [], None
    for _ in range(PROJECT_PAGES_MAX):
        after = f", after: {json.dumps(cursor)}" if cursor else ""
        data = post(url, f"{{ projects(first: {PROJECT_PAGE}{after}) {{ "
                         f"pageInfo {{ hasNextPage endCursor }} "
                         f"edges {{ node {{ id name }} }} }} }}", timeout)
        connection = data.get("projects") or {}
        out += [edge["node"] for edge in connection.get("edges") or []]
        page = connection.get("pageInfo") or {}
        cursor = page.get("endCursor")
        if not page.get("hasNextPage"):
            return out, False
        if not cursor:
            return out, True  # more pages, and no cursor to ask for them: say so
    return out, True  # the page budget ran out while Phoenix still had more


def models_by_cost(url, pid, window, timeout=TIMEOUT_S):
    """-> (per-model rows, the project's own token total).

    projectId and timeRange must match the parent's exactly or Phoenix refuses.
    The project total comes back in the same round trip because topModelsByCost
    lists only models Phoenix has a price for: a model it cannot price is missing
    from the rows while its tokens still count in costSummary (measured against a
    real Phoenix 14.6.0: 1800 per-model vs 2150 project tokens).
    """
    pid_literal = json.dumps(pid)
    query = (f"{{ node(id: {pid_literal}) {{ ... on Project {{ "
             f"costSummary(timeRange: {window}) {{ total {{ tokens }} }} "
             f"topModelsByCost(timeRange: {window}) {{ name "
             f"costSummary(projectId: {pid_literal}, timeRange: {window}) {{ "
             f"total {{ tokens cost }} prompt {{ tokens }} completion {{ tokens }} }} }} }} }} }}")
    node = post(url, query, timeout).get("node") or {}
    rows = {}
    for model in node.get("topModelsByCost") or []:
        rows[model.get("name") or "unknown"] = row_of(model.get("costSummary") or {})
    total = ((node.get("costSummary") or {}).get("total") or {}).get("tokens")
    return rows, int(total or 0), False  # one query per project: nothing is ever truncated


def row_of(summary):
    total = summary.get("total") or {}
    return {"tokens": int(total.get("tokens") or 0),
            "usd": total.get("cost"),
            "prompt_tokens": int((summary.get("prompt") or {}).get("tokens") or 0),
            "completion_tokens": int((summary.get("completion") or {}).get("tokens") or 0)}


def model_name_of(attributes):
    """llm.model_name out of a Span.attributes JSON string, flat or nested."""
    try:
        attrs = json.loads(attributes or "{}")
    except ValueError:
        return None
    if not isinstance(attrs, dict):
        return None
    flat = attrs.get("llm.model_name")
    nested = (attrs.get("llm") or {}) if isinstance(attrs.get("llm"), dict) else {}
    name = flat or nested.get("model_name")
    return name if isinstance(name, str) and name else None


def blank_row():
    return {"tokens": 0, "usd": 0.0, "prompt_tokens": 0, "completion_tokens": 0}


def models_by_span(url, pid, window, timeout=TIMEOUT_S):
    """Fallback for a schema with no topModelsByCost: sum spans by llm.model_name.

    -> (per-model rows, tokens seen across ALL spans, truncated).

    Two things a naive sum would hide, and both are money:

    * A span with no llm.model_name gets no model row, but its tokens still count
      toward the project total returned here, so probe_host can report the gap
      instead of losing it. Phoenix answers costSummary null for a span whose model
      it cannot identify, so those tokens are read from Span.tokenCountTotal.
    * Phoenix returns a null cost for a model it has no price for. A null is
      UNKNOWN, not zero: any model whose spans carry one keeps usd null, the same
      way the subscription collector treats an unpriced model.
    """
    rows, unknown_cost, cursor = {}, set(), None
    seen_tokens, truncated = 0, False
    for _ in range(SPAN_PAGES_MAX):
        after = f", after: {json.dumps(cursor)}" if cursor else ""
        query = (f"{{ node(id: {json.dumps(pid)}) {{ ... on Project {{ "
                 f"spans(timeRange: {window}, first: {SPAN_PAGE}{after}) {{ "
                 f"pageInfo {{ hasNextPage endCursor }} edges {{ node {{ attributes "
                 f"tokenCountTotal costSummary {{ total {{ tokens cost }} prompt {{ tokens }} "
                 f"completion {{ tokens }} }} }} }} }} }} }} }}")
        spans = ((post(url, query, timeout).get("node") or {}).get("spans") or {})
        for edge in spans.get("edges") or []:
            span = edge.get("node") or {}
            one = row_of(span.get("costSummary") or {})
            seen_tokens += one["tokens"] or int(span.get("tokenCountTotal") or 0)
            name = model_name_of(span.get("attributes"))
            if not name:
                continue  # its tokens stay in seen_tokens, so the gap is reported
            row = rows.setdefault(name, blank_row())
            for field in ("tokens", "prompt_tokens", "completion_tokens"):
                row[field] += one[field]
            if one["usd"] is None:
                unknown_cost.add(name)
            else:
                row["usd"] += one["usd"]
        page = spans.get("pageInfo") or {}
        cursor = page.get("endCursor")
        if not page.get("hasNextPage"):
            break
        if not cursor:
            truncated = True  # more pages, and no cursor to ask for them: say so
            break
    else:
        truncated = True  # the page budget ran out while Phoenix still had more
    for name in unknown_cost:
        rows[name]["usd"] = None  # never invent a price: unknown stays unknown
    return rows, seen_tokens, truncated


def merge_row(into, row):
    """Add one project's row for a model. An unknown cost makes the merged cost unknown."""
    for field in ("tokens", "prompt_tokens", "completion_tokens"):
        into[field] += row[field]
    if row["usd"] is None:
        into["usd_unknown"] = True
    else:
        into["usd"] = (into["usd"] or 0.0) + row["usd"]
    # The computed figure adds up across projects the same way, and stays absent
    # when no project could price the model — absent means unknown, never zero.
    if row.get("usd_from_tokens") is not None:
        into["usd_from_tokens"] = (into.get("usd_from_tokens") or 0.0) + row["usd_from_tokens"]


def spend_of(by_project, project=None):
    """One repo's models for one window, out of a host's per-project rows.

    `project` names the Phoenix project this repo owns on a SHARED host. Without
    it the repo owns the whole host — what a single-tenant Phoenix means, and what
    every config said before one host could serve several repos. That default is
    why example-project's figures do not move when this lands.

    A named project that the host does not have gives {} here, NOT a zero: the
    difference is said out loud by `host_alerts`, because on the page a $0.00 from
    'nothing matched' and a $0.00 from 'nothing ran' look identical.
    """
    if project is not None:
        return {model: dict(row) for model, row in (by_project.get(project) or {}).items()}
    totals = {}
    for models in by_project.values():
        for model, row in models.items():
            into = totals.setdefault(model, {**blank_row(), "usd": None, "usd_unknown": False})
            merge_row(into, row)
    for row in totals.values():
        if row.pop("usd_unknown"):
            row["usd"] = None
    return totals


def _window_pass(url, projects, window, per_model, timeout):
    """One window across every project on the host: the rows Phoenix itself measured."""
    by_project, named, seen, truncated = {}, 0, 0, set()
    for project in projects:
        name = project.get("name") or project["id"]
        rows, project_tokens, cut = per_model(url, project["id"], window, timeout)
        seen += project_tokens
        if cut:
            truncated.add(name)
        models = by_project.setdefault(name, {})
        for model, row in rows.items():
            into = models.setdefault(model, {**blank_row(), "usd": None, "usd_unknown": False})
            merge_row(into, row)
            named += row["tokens"]
    for models in by_project.values():
        for row in models.values():
            if row.pop("usd_unknown", False):
                row["usd"] = None  # an unknown cost makes that figure unknown, never zero
    return {"by_project": by_project, "named": named, "seen": seen, "truncated": truncated}


def probe_host(url, now, timeout=TIMEOUT_S):
    """-> the cache entry for one host: windows PER PROJECT, names, gap, truncation.

    `windows` is window -> project -> model -> row. It used to merge every project
    on the host into one total, which is right for a Phoenix serving one repo and
    wrong for one serving four: the merge threw away the only thing that says whose
    money it was. `spend_of` does the merging now, for the repos that still want it.

    Raises SchemaError when Project carries no cost field at all.
    """
    fields = project_fields(url, timeout)
    if not fields & set(COST_FIELDS):
        raise SchemaError(f"{url}: Project exposes no cost field (no topModelsByCost, "
                          "costSummary or spans), so no API spend can be read from this host")
    per_model = models_by_cost if "topModelsByCost" in fields else models_by_span
    projects, projects_cut = list_projects(url, timeout)
    windows, unattributed, cut_short = {}, {}, set()
    for days in WINDOWS:
        pass_out = _window_pass(url, projects, time_range(days, now), per_model, timeout)
        cut_short |= pass_out["truncated"]
        windows[f"{days}d"] = pass_out["by_project"]
        unattributed[f"{days}d"] = max(pass_out["seen"] - pass_out["named"], 0)
    return {"windows": windows, "projects": [p.get("name") or p["id"] for p in projects],
            # The ids, so the pricing pass never re-asks: it runs on its own clock and
            # a second projects query made a shared host read as two probes, not one.
            "project_ids": {p.get("name") or p["id"]: p["id"] for p in projects},
            "unattributed_tokens": unattributed, "priced_from_tokens": {},
            "truncated_projects": sorted(cut_short), "projects_truncated": projects_cut}
