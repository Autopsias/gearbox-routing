"""API spend collector for the fleet snapshot (plan first-mate-fleet-dashboard, col-03).

Reads real API spend per project and per model from every configured Phoenix
host, and flags every repo that spends API money with no Phoenix watching it.

Rules that are easy to break:

* The network is OPT-IN. Without --network nothing is probed: the section shows
  the last cached result (status 'cached') or nothing (status 'skipped'), and one
  info alert says so. An unreachable host is an info alert naming it, never an
  empty-but-healthy section.
* A Phoenix host is a URL reachable from THIS machine. example-project production is an
  SSH tunnel the operator opens himself. This collector never shells out, never writes
  an SSH recipe, never reads a credential store and never opens a .env file.
* Phoenix 14.6.0 schema, read at tag arize-phoenix-v14.6.0:
  - Project.topModelsByCost(timeRange: TimeRange!) -> [GenerativeModel], and each
    GenerativeModel.costSummary(projectId:, timeRange:) answers from a cache the
    parent filled, so BOTH arguments must be passed and must match the parent's
    exactly — otherwise Phoenix raises "not yet implemented" (GenerativeModel.py).
  - timeRange.start is REQUIRED on topModelsByCost; end is right-exclusive.
  - Span has NO model field: the fallback parses llm.model_name out of the
    Span.attributes JSON string (Span.py, OpenInference semconv).
  The probe introspects Project's fields and picks the shape it finds; a host
  that exposes no cost field at all aborts the collector rather than reporting 0.
* Ids and timestamps are inlined as JSON literals, not GraphQL variables, so the
  collector never has to guess a server-side type name (ID vs GlobalID).
* Coverage reads manifests only, never source and never a .env; the scan itself
  lives in scan_clients.py, which answers with a repo's client list AND the inputs
  it could not read. Both are reported: an empty client list on its own cannot say
  whether a repo declares nothing or whether nothing could be parsed.
"""

import json
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from phoenix_api import (
    KEY_FILES,
    PROJECT_PAGE,
    PROJECT_PAGES_MAX,
    SPAN_PAGE,
    SPAN_PAGES_MAX,
    TIMEOUT_S,
    WINDOWS,
    PhoenixError,
    probe_host,
    spend_of,
)
from phoenix_pricing import (
    PRICED_BUDGET_S,
    PRICED_MAX_AGE_H,
    PRICED_TIMEOUT_S,
    price_host,
)
from scan_clients import clients_of

HERE = Path(__file__).resolve().parent
CACHE_PATH = Path.home() / ".gearbox-state" / "fleet" / "cache" / "api_spend.json"
# Bumped to 2, when a host stopped meaning a repo. A v1 entry holds
# ONE host-merged total per window; a v2 entry holds one per Phoenix project. Both
# are "window -> dict", so a v1 cache read by this code files a whole host's spend
# under one project's name and reports it as that project's money. Version it and
# drop what this code cannot read: a stale cache costs a re-probe, a misread one
# costs a wrong number that looks right.
CACHE_VERSION = 2



# --------------------------------------------------------------------------
# Coverage
# --------------------------------------------------------------------------
# --------------------------------------------------------------------------
# Collector
# --------------------------------------------------------------------------
def read_cache(path):
    """-> the cached hosts, or {} when the file is unreadable OR an older shape."""
    try:
        blob = json.loads(Path(path).read_text())
        return blob["hosts"] if blob.get("version") == CACHE_VERSION else {}
    except (OSError, ValueError, KeyError, TypeError):
        return {}


def alert(severity, text, fix_command, repo=None):
    out = {"source": "phoenix", "severity": severity, "text": text, "fix_command": fix_command}
    if repo:
        out["repo"] = repo
    return out


RERUN = "python3 scripts/fleet/snapshot.py --network"
STATUS_TEXT = {
    "unreachable": ("did not answer, so its API spend is the last cached figure or empty: {error}",
                    "open the tunnel, then: " + RERUN),
    "skipped": ("was not probed and has no cached result, so its API spend reads as empty", RERUN),
    "cached": ("shows the result cached at {checked_at}, not a fresh probe", RERUN),
}


def priced_for(url, entry, cached, now, config, phoenix=None):
    """-> the computed-spend block for this host: a fresh one, or the last one again.

    Pricing a large host can cost more than a minute, and a 30-day total does not move in an
    hour, so it runs a few times a day and every snapshot in between copies the answer
    forward. The host row carries `priced_at` so the age of the figure stays readable.
    A failure here is NOT a failed probe: the measured spend is still good,
    and the page loses one line rather than the whole host.
    """
    previous = (cached or {}).get("priced_from_tokens") or {}
    was = (cached or {}).get("priced_at")
    if previous and was and now - datetime.fromisoformat(was) < timedelta(hours=PRICED_MAX_AGE_H):
        return {"at": was, "totals": previous,
                "windows": _priced_rows_of(cached)}
    kept = {"at": was, "totals": previous, "windows": _priced_rows_of(cached)}
    # A host may set its own `priced_budget`/`priced_timeout`, for the same reason it
    # may set its own probe `timeout`: the cost of pricing is a property of the HOST,
    # not of the fleet. One filtered token scan of a large host can take more than the whole 120s global budget, so that
    # host can never finish while every other host prices in seconds. Raising the
    # GLOBAL budget to suit it would make every slow or dead host cost that much more.
    # The `time budget` alert names this key, so it has to be a key that exists.
    host = phoenix or {}
    try:
        fresh = price_host(url, now, entry.get("project_ids") or {},
                           host.get("priced_timeout") or config.get("priced_timeout")
                           or PRICED_TIMEOUT_S,
                           host.get("priced_budget") or config.get("priced_budget")
                           or PRICED_BUDGET_S)
    except (OSError, PhoenixError, KeyError, TypeError, ValueError):
        return kept
    # A pass that ran out of time priced FEWER projects than the complete one it would
    # replace, so taking it would make a 30-day total fall for no reason the reader can
    # see. The older complete figure stands and `priced_at` shows how old it is.
    return kept if fresh.get("partial") and previous else fresh


def fold_priced(entry, priced):
    """Put a computed block onto a measured entry, in place. -> the entry.

    A model Phoenix already costed keeps its MEASURED row and its token count; it
    gains the computed figure beside it. Adding the tokens would count the same call
    twice, because both passes read the same spans.
    """
    entry["priced_from_tokens"] = priced.get("totals") or {}
    entry["priced_at"] = priced.get("at")
    for window, projects in (priced.get("windows") or {}).items():
        for project, rows in projects.items():
            models = entry.setdefault("windows", {}).setdefault(window, {}).setdefault(project, {})
            for model, row in rows.items():
                if model in models:
                    models[model]["usd_from_tokens"] = row.get("usd_from_tokens")
                else:
                    models[model] = row
    return entry


def _priced_rows_of(cached):
    """-> the computed model rows of a cached entry, as price_host would have built them."""
    out = {}
    for window, projects in ((cached or {}).get("windows") or {}).items():
        for project, models in projects.items():
            rows = {m: r for m, r in models.items() if r.get("usd_from_tokens") is not None}
            if rows:
                out.setdefault(window, {})[project] = rows
    return out


def probe_one(repo, cache, config, now, probed=None):
    """-> (cache entry or None, host row) for one configured Phoenix host.

    `cache` is updated in place on a successful probe; SchemaError is left to rise.
    `probed` memoises this RUN by url: four repos sharing one Phoenix must probe it
    once, or the collector pays four times for the same answer and reads four
    different moments as if they were one.
    """
    phoenix = repo["phoenix"]
    url = phoenix["url"]
    if phoenix.get("key_file"):
        KEY_FILES[url] = phoenix["key_file"]
    probed = {} if probed is None else probed
    if url in probed:
        entry, status, error = probed[url]
    else:
        entry, error, status = cache.get(url), None, None
        if not config.get("network"):
            status = "cached" if entry else "skipped"
        else:
            try:
                # A host may set its own `timeout`. A cold probe can take almost
                # the whole global bound, so the first run of the day was a coin flip and the
                # repo flapped between `covered` and `configured-unreachable`. Raising
                # the GLOBAL bound instead would make every genuinely dead host take
                # that much longer to say so.
                seconds = (phoenix.get("timeout") or config.get("timeout") or TIMEOUT_S)
                entry = {"checked_at": now.isoformat(timespec="seconds"),
                         **probe_host(url, now, seconds)}
                fold_priced(entry, priced_for(url, entry, cache.get(url), now, config,
                                              phoenix))
                cache[url] = entry
                status = "ok"
            except (OSError, PhoenixError, KeyError, TypeError, ValueError) as e:
                status, error = "unreachable", f"{type(e).__name__}: {e}"
        probed[url] = (entry, status, error)
    host = {"repo": repo["name"], "url": url, "reach": phoenix.get("reach", "direct"),
            "status": status, "checked_at": (entry or {}).get("checked_at"),
            "project": phoenix.get("project"),
            "projects": (entry or {}).get("projects", []),
            "unattributed_tokens": (entry or {}).get("unattributed_tokens", {}),
            "priced_from_tokens": (entry or {}).get("priced_from_tokens", {}),
            # WHEN the computed figure was worked out, which is not when the host was
            # checked: it runs on a slower clock, so the two timestamps differ on
            # purpose and a reader must be able to see which one a figure belongs to.
            "priced_at": (entry or {}).get("priced_at"),
            "truncated_projects": (entry or {}).get("truncated_projects", []),
            "projects_truncated": (entry or {}).get("projects_truncated", False),
            "error": error}
    return entry, host


def host_alerts(host):
    """Every alert one host owes: what its status means, and what it cannot see."""
    where = f"Phoenix at {host['url']} ({host['repo']})"
    out = []
    claimed = host.get("project")
    if host["status"] in ("ok", "cached") and (host_is_empty(host)
                                               or not (host["projects"] or [])):
        out.append(alert("warn", f"{where} has received no traces yet: this repo's API spend "
                                 "reads as $0.00 because nothing has reported, not because "
                                 "nothing ran — no cost observability",
                         f"run {host['repo']} once with its tracing on, then: " + RERUN,
                         host["repo"]))
    elif claimed and host["status"] in ("ok", "cached") and claimed not in (host["projects"] or []):
        out.append(alert("warn", f"{where} has no project named {claimed!r}: this repo's API "
                                 "spend reads as $0.00 because nothing matched, not because "
                                 "nothing ran",
                         f"set PHOENIX_PROJECT={claimed} where {host['repo']} starts its "
                         "tracing, then: " + RERUN, host["repo"]))
    if any(w.get("partial") for w in (host.get("priced_from_tokens") or {}).values()):
        out.append(alert("warn", f"{where} did not finish pricing inside its time budget "
                                 f"({PRICED_BUDGET_S}s): the computed spend below covers "
                                 "only the projects it reached, so it is a FLOOR",
                         "raise priced_budget for this host in "
                         "scripts/fleet/fleet.config.json, or find out why that Phoenix "
                         "answers slowly", host["repo"]))
    if host["status"] == "ok" and not host.get("priced_at"):
        # The pass failed and priced_for swallowed it, or the host holds no price rows.
        # Either way its computed spend is missing and the page would otherwise show
        # the gap as a plain absence -- which is how $0.00 came to mean four different
        # things before 2026-09-17. example-project read this way the same day: it answered,
        # its measured spend was there, and its computed spend was silently empty.
        out.append(alert("warn", f"{where} answered, but its computed spend could not be "
                                 "worked out this run: the tokens Phoenix does not cost "
                                 "itself are missing from this repo's total",
                         f"check that {host['url']} lists price rows under "
                         "Settings -> Models, then: " + RERUN, host["repo"]))
    spare = (host["unattributed_tokens"] or {}).get("30d") or 0
    if spare:
        out.append(alert("info", f"{where} counts {spare:,} tokens in 30d that no model row "
                                 "accounts for: it lists only models it has a price for, so "
                                 "that spend is invisible here",
                         "add the missing model's pricing in the Phoenix UI "
                         "(Settings -> Models)", host["repo"]))
    cut_short = host["truncated_projects"] or []
    if cut_short:
        out.append(alert("warn", f"{where} returned more spans than the collector reads "
                                 f"({SPAN_PAGES_MAX} pages of {SPAN_PAGE}) for "
                                 f"{', '.join(cut_short)}: its API spend is a FLOOR, not a total",
                         "raise SPAN_PAGES_MAX in scripts/fleet/collect_api_spend.py, or give "
                         "this Phoenix a version that exposes topModelsByCost", host["repo"]))
    if host["projects_truncated"]:
        out.append(alert("warn", f"{where} has more projects than the collector lists "
                                 f"({PROJECT_PAGES_MAX} pages of {PROJECT_PAGE}): the projects "
                                 "past that contribute nothing, so its API spend is a FLOOR",
                         "raise PROJECT_PAGES_MAX in scripts/fleet/collect_api_spend.py",
                         host["repo"]))
    said = STATUS_TEXT.get(host["status"])
    if said:
        text, fix = said
        out.append(alert("info", f"{where} " + text.format(error=host["error"],
                                                           checked_at=host["checked_at"]),
                         fix, host["repo"]))
    return out


def spend_expectation(repo, clients):
    """-> what this repo's API spend SHOULD look like: 'traced', 'untraced' or 'none'.

    The config records where to look for a repo's spend. Until 2026-09-17 it recorded
    nothing about whether there should be any, so four different facts all rendered as
    $0.00: a dormant repo, a repo wired to a Phoenix that had not run yet, a repo that
    pays a provider nothing here can see, and a repo that makes no API call at all.

    A repo may say so itself with a `spend` field. `untraced` carries the providers
    after a colon ("untraced:orcarouter, anthropic"). Without the field the old
    inference stands, so every config written before this field keeps working.
    """
    declared = (repo.get("spend") or "").strip()
    if declared:
        kind, _, providers = declared.partition(":")
        return kind.strip(), providers.strip()
    return ("traced" if repo.get("phoenix") or clients else "none"), ""


def host_is_empty(host):
    """-> True when this Phoenix holds no tokens at all, in any window we measured.

    False when it holds some, and False when nothing measured them — an unknown must
    never read as an emptiness, or a host we simply did not price reports as idle.
    """
    windows = (host.get("priced_from_tokens") or {}).values()
    # A window the pricing pass never finished counted no tokens because it stopped,
    # not because there are none — reading it as an emptiness would tell the reader
    # this repo never ran when the truth is that the collector ran out of time.
    counts = [w.get("tokens_present") for w in windows
              if w.get("tokens_present") is not None and not w.get("partial")]
    return bool(counts) and not any(counts)


def coverage_state(host):
    """-> what a configured Phoenix can actually see for its repo, and why.

    'Covered' used to mean only that a url was configured and the host answered. It
    never asked whether that Phoenix holds this repo's traces. example-audio reads that
    way: its Phoenix answers, holds no project of that name and no
    traces at all, and the repo still counted as covered — so the session-start line
    said '0 projects without cost observability' while the page said $0.00.
    """
    if host is None:
        return "uncovered", "no Phoenix is configured for it"
    if host.get("status") not in ("ok", "cached"):
        return "configured-unreachable", "its Phoenix did not answer"
    if host_is_empty(host):
        # An empty Phoenix is the shape of one nothing has reported to yet, and
        # "no project named X" would send the reader to fix a config that is already
        # right. Measured: the fleet Phoenix was one day old, held 0 tokens
        # at every window, and each repo aimed at it named exactly the project its own
        # tracing sets. Its project LIST was not empty — Phoenix creates 'default' by
        # itself — so only the token count can tell the two apart.
        return "uncovered", "its Phoenix has received no traces yet"
    # `uncovered`, not a new state name: snapshot_schema.json freezes this enum at
    # three values, and the repo IS uncovered — a configured url that cannot see the
    # repo buys no cost observability. `why` carries which of the two it was.
    claimed = host.get("project")
    seen = host.get("projects") or []
    if not seen:
        return "uncovered", "its Phoenix has received no traces yet"
    if claimed and claimed not in seen:
        return "uncovered", "its Phoenix has no project named " + claimed
    return "covered", ""


def coverage_rows(repos, hosts):
    """-> (coverage rows, alerts). A repo with neither Phoenix nor a client is omitted.

    `unscanned` is the scan's own error bar: manifests it could not read or parse. A
    client list with one of those in it is a FLOOR, not a total, and saying so is the
    difference between 'this repo declares no client' and 'I could not tell'.
    """
    rows, alerts = [], []
    for repo in repos:
        name = repo["name"]
        clients, unscanned = clients_of(Path(repo["path"]).expanduser())
        if unscanned:
            alerts.append(alert("info" if repo.get("phoenix") else "warn",
                                f"{name}: the client scan could not read {len(unscanned)} "
                                f"input(s), so its client list is a FLOOR, not a total: "
                                + "; ".join(unscanned[:3]),
                                "fix or remove the unreadable manifest, then: " + RERUN, name))
        expect, providers = spend_expectation(repo, clients)
        if expect == "none":
            continue  # it is not expected to spend, so it owes the page nothing
        if expect == "untraced":
            # A KNOWN gap, not a fault. It still counts against coverage — the money is
            # real and nothing here measures it — but it needs no fix-it alert, because
            # the config already says this is the situation and why.
            state, why = "uncovered", "it spends through " + (providers or "an untraced route")
        elif repo.get("phoenix"):
            state, why = coverage_state(hosts.get(name))
        else:
            state, why = "uncovered", "no Phoenix is configured for it"
        # A repo whose Phoenix cannot see it has no cost observability either, so it
        # is flagged beside the repos that never configured one. Only 'covered' and a
        # host that merely failed to answer this run are left unflagged.
        blind = state == "uncovered"
        rows.append({"repo": name, "state": state, "clients": clients, "why": why,
                     "flagged": blind, "unscanned": unscanned})
        # Only where no host row exists to say it: a configured Phoenix speaks for
        # itself in host_alerts, and two warnings for one fact read as two problems.
        if blind and expect == "traced" and not repo.get("phoenix"):
            alerts.append(alert("warn", f"{name} is expected to report its API spend and {why}: "
                                        "no cost observability",
                                "add a phoenix url to scripts/fleet/fleet.config.json "
                                f"for {name}", name))
    return rows, alerts


def collect(config):
    """-> {api_spend, alerts} (a partial snapshot).

    Raises SchemaError when a host answers but exposes no cost field at all: that
    is the one failure a zero must never stand in for.
    """
    from collect_subscription import write_json  # one atomic-write helper, not two

    now = datetime.now(timezone.utc)
    cache_path = Path(config.get("cache_path") or CACHE_PATH)
    cache = read_cache(cache_path)
    repos = list(config.get("repos") or [])
    cost_repos = list(config.get("cost_repos") or [])
    windows = {f"{days}d": {} for days in WINDOWS}
    hosts, alerts, by_repo, probed = [], [], {}, {}
    # Both lists, because a cost_repo is a repo that spends money -- which is the
    # whole subject here. Probing only `repos` left example-search and example-translator
    # counted as COVERED by coverage_rows below (it reads both) while nothing ever
    # probed them, so they reported no spend and no alert said why.
    for repo in (r for r in repos + cost_repos
                 if r.get("phoenix") and spend_expectation(r, [])[0] == "traced"):
        entry, host = probe_one(repo, cache, config, now, probed)
        alerts += host_alerts(host)
        # 'cached' is a host this collector DID reach, on an earlier run whose result
        # it is showing. Counting only 'ok' made every offline snapshot report each
        # configured host as unreachable — a coverage gap that was never real. The
        # staleness is already said, once, by the host's own 'cached at' alert.
        by_repo[repo["name"]] = host
        hosts.append({k: v for k, v in host.items() if k != "error"})
        for window, by_project in ((entry or {}).get("windows") or {}).items():
            if window in windows:
                windows[window][repo["name"]] = spend_of(by_project,
                                                         repo["phoenix"].get("project"))
    coverage, coverage_alerts = coverage_rows(repos + cost_repos, by_repo)
    write_json(cache_path, {"version": CACHE_VERSION, "hosts": cache})
    return {"api_spend": {"windows": windows, "hosts": hosts, "coverage": coverage},
            "alerts": alerts + coverage_alerts}


if __name__ == "__main__":
    import argparse

    sys.path.insert(0, str(HERE))
    from snapshot import load_config

    ap = argparse.ArgumentParser(description="Print the api_spend section of the snapshot.")
    ap.add_argument("--config", default=None, help="fleet.config.json (default: beside this file)")
    ap.add_argument("--network", action="store_true", help="probe the configured Phoenix hosts")
    args = ap.parse_args()
    started = time.monotonic()
    print(json.dumps(collect({**load_config(args.config), "network": args.network}),
                     indent=2, ensure_ascii=False))
    print(f"# elapsed {time.monotonic() - started:.1f}s", file=sys.stderr)
