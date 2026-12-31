"""Subscription usage collector for the fleet snapshot (plan first-mate-fleet-dashboard, col-02).

Counts what each project consumed on the two subscriptions — Claude Code
(~/.claude/projects/**/*.jsonl, subagent transcripts included) and Codex
(~/.codex/sessions/YYYY/MM/DD/rollout-*.jsonl) — per model, over the last 7 and
30 days, priced as if it had been API spend so it can be compared with api_spend.

Rules that are easy to break:

* One Claude request spans several lines. Dedupe by requestId (falling back to
  message.id) exactly as cost-audit's load() does, the LAST line's usage winning:
  counting lines doubles the totals.
* Subagent transcripts live in <session>/subagents/ and are counted; they price
  their cache writes at the 5-minute multiplier, main chains at the 1-hour one.
* BASE and WRITE_MULT are IMPORTED from cost-audit, never copied, so one price
  table serves both. A failed import aborts this collector rather than guessing.
* A Codex rollout DOES record a per-turn split. Each token_count event carries
  last_token_usage and its own timestamp, so day and model are summed per turn;
  the running total_token_usage is used only to spot a re-emitted event.
* BASE prices Claude models only. Nothing on this machine prices gpt-5.6-*, so
  Codex rows carry tokens with usd_equiv null and one info alert names them.
  Never invent a price.
* 30 days of Claude logs measured 4.88 GB. Only files modified
  inside the window are opened, and each file's per-day totals are cached under
  ~/.gearbox-state/fleet/cache keyed by path + size + mtime. The cache holds cwd (not the
  mapped project) and whole UTC days, so it survives a fleet.config.json edit and
  serves both windows.

Windows are whole UTC days: '7d' is today and the 6 days before it.
"""

import importlib.util
import json
import os
import sys
import tempfile
import time
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
BASELINE_REL = Path("skills") / "cost-audit" / "scripts" / "cache_effort_baseline.py"
BASELINE_DIRS = (HERE.parent.parent, Path.home() / ".claude")
CLAUDE_ROOT = Path.home() / ".claude" / "projects"
CODEX_ROOT = Path.home() / ".codex" / "sessions"
CACHE_DIR = Path.home() / ".gearbox-state" / "fleet" / "cache"
WINDOWS = (7, 30)
SPIKE_DAILY_FLOOR_USD = 50.0
SPIKE_RATIO = 2.5
CACHE_VERSION = 3  # bump whenever a cached row changes shape, or old rows crash fold()
SYNTHETIC = "<synthetic>"  # Claude Code's marker for a locally-made record, not an API request
CODEX_MARKS = (b"token_count", b"turn_context", b"session_meta")
FIELDS = ("reqs", "input", "cached", "cache_write", "output")


def baseline():
    """cost-audit's (BASE, WRITE_MULT), imported from its file. Never copy the prices."""
    for root in BASELINE_DIRS:
        path = root / BASELINE_REL
        if not path.exists():
            continue
        spec = importlib.util.spec_from_file_location("fleet_cost_audit_baseline", path)
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)  # the file guards on __main__, so nothing runs
        return module.BASE, module.WRITE_MULT
    raise FileNotFoundError(f"{BASELINE_REL} not found under {[str(d) for d in BASELINE_DIRS]}")


def day_of(timestamp):
    """'2026-09-14' in UTC, or None when the timestamp is missing or unparseable."""
    try:
        return (datetime.fromisoformat((timestamp or "").replace("Z", "+00:00"))
                .astimezone(timezone.utc).date().isoformat())
    except (ValueError, TypeError, AttributeError):
        return None


def repo_matcher(config):
    """cwd -> fleet repo name, or 'other'. A worktree under a repo is that repo."""
    repos = [(os.path.normpath(os.path.expanduser(r["path"])).rstrip(os.sep), r["name"])
             for r in list(config.get("repos") or []) + list(config.get("cost_repos") or [])]
    repos.sort(key=lambda item: -len(item[0]))

    def project_of(cwd):
        path = os.path.normpath(os.path.expanduser(cwd or ""))
        for root, name in repos:
            if path == root or path.startswith(root + os.sep):
                return name
        return "other"

    return project_of


# --------------------------------------------------------------------------
# Per-file parsing -> rows of [day, cwd, model, chain, reqs, in, cached, write, out]
# --------------------------------------------------------------------------
def parse_claude(path):
    """One transcript's per-day totals, deduplicated by request."""
    sub_file = f"{os.sep}subagents{os.sep}" in str(path)
    # Keyed like cost-audit. A None key (no requestId, no message.id) would merge
    # requests; 0 of 595,410 local records had one (measured).
    seen: dict[str | None, dict] = {}
    with open(path, "rb") as fh:
        for raw in fh:
            if b'"assistant"' not in raw:
                continue
            try:
                record = json.loads(raw)
            except ValueError:
                continue
            if record.get("type") != "assistant":
                continue
            message = record.get("message") or {}
            usage = message.get("usage") or {}
            model = message.get("model")
            if not usage or not model or model == SYNTHETIC:
                continue
            rid = record.get("requestId") or message.get("id")
            if rid in seen:
                seen[rid]["usage"] = usage  # same request, later line: cost-audit keeps the last
                continue
            seen[rid] = {
                "usage": usage, "day": day_of(record.get("timestamp")),
                "cwd": record.get("cwd") or "", "model": model,
                "chain": "sub" if sub_file or record.get("isSidechain") else "main"}
    totals = defaultdict(lambda: [0] * 5)
    for request in seen.values():
        if request["day"] is None:
            continue
        usage = request["usage"]
        row = totals[(request["day"], request["cwd"], request["model"], request["chain"])]
        row[0] += 1
        row[1] += usage.get("input_tokens") or 0
        row[2] += usage.get("cache_read_input_tokens") or 0
        row[3] += usage.get("cache_creation_input_tokens") or 0
        row[4] += usage.get("output_tokens") or 0
    # trailing 0: a Claude row is one day by construction, so it can never straddle one
    return [list(key) + row + [0] for key, row in totals.items()]


def rollout_day(path):
    """The YYYY/MM/DD directory a rollout is filed under. Local time, so a fallback only."""
    parts = path.parts[-4:-1]
    return "-".join(parts) if len(parts) == 3 and all(p.isdigit() for p in parts) else None


def turn_delta(total, prev):
    """A turn's usage read as the running total's own movement, for a writer that omits
    last_token_usage. None when the counter reset, because then it cannot be read that way."""
    moved = {key: (total.get(key) or 0) - (prev.get(key) or 0)
             for key, value in total.items() if isinstance(value, int)}
    return None if any(value < 0 for value in moved.values()) else moved


def parse_codex(path):
    """One rollout's per-day, per-model totals, summed from its per-turn token_count events.

    Every token_count event carries `last_token_usage` — that one turn's usage —
    beside the running `total_token_usage`, and its own timestamp. Summing the
    per-turn figures under the model the most recent turn_context names is a TRUE
    split by day and by model. Measured on this machine: all 41,312
    token_count events in the last 30 days carry last_token_usage.

    Two traps the real files carry:

    * Codex re-emits a token_count with UNCHANGED totals when only its rate-limit
      block moved (413 events in that window). Counting last_token_usage again
      there inflates the session, so an event whose running total did not move is
      skipped. With that skip, 799 of the 806 rollouts that carry usable counts
      sum back to their own final running total exactly.
    * A resumed or forked session opens with a running total it never spent (one
      August rollout opens at 25.2M tokens), and starting a fresh thread inside a
      session resets the total downwards. last_token_usage is right through both;
      differencing the running totals is not.

    An event carrying no usable usage, and a rollout with no token_count events at
    all, are COUNTED and reported rather than guessed at or dropped in silence. The
    two trailing row fields carry those counts to collect(): [unusable events,
    1 when the per-turn figures disagree with the session's own final total].
    """
    cwd = model = started = None
    buckets = defaultdict(lambda: [0] * 5)
    prev_total, summed, final_total, dropped = None, 0, 0, 0
    with open(path, "rb") as fh:
        for raw in fh:
            if not any(mark in raw for mark in CODEX_MARKS):
                continue
            try:
                record = json.loads(raw)
            except ValueError:
                continue
            payload = record.get("payload") or {}
            kind = record.get("type")
            if kind == "session_meta":
                cwd = cwd or payload.get("cwd")
                started = started or day_of(record.get("timestamp"))
            elif kind == "turn_context":
                cwd = payload.get("cwd") or cwd
                model = payload.get("model") or model
            elif kind == "event_msg" and payload.get("type") == "token_count":
                info = payload.get("info") or {}
                total = info.get("total_token_usage")
                if total is not None and total == prev_total:
                    continue  # re-emitted for a rate-limit refresh: no new turn, no new tokens
                turn = info.get("last_token_usage")
                if turn is None and total is not None and prev_total is not None:
                    turn = turn_delta(total, prev_total)
                if total is not None:
                    prev_total, final_total = total, total.get("total_tokens") or 0
                day = day_of(record.get("timestamp")) or rollout_day(path) or started
                if not turn or day is None:
                    dropped += 1  # no usage in this event: counted, never invented
                    continue
                inp = turn.get("input_tokens") or 0
                cached = turn.get("cached_input_tokens") or 0
                out = turn.get("output_tokens") or 0
                row = buckets[(day, cwd or "", model or "unknown")]
                row[0] += 1
                row[1] += max(inp - cached, 0)  # Codex counts cached reads inside input_tokens
                row[2] += cached
                row[3] += turn.get("cache_write_input_tokens") or 0
                row[4] += out
                summed += turn.get("total_tokens") or (inp + out)
    rows = [list(key) + ["main"] + vals + [0, 0] for key, vals in sorted(buckets.items())]
    if rows:
        rows[0][9] = dropped
        rows[0][10] = int(bool(final_total) and summed != final_total)
        return rows
    # nothing measurable in this rollout: a reqs=0 row so collect() can count and report it
    return [[started or rollout_day(path) or "", cwd or "", model or "unknown", "main",
             0, 0, 0, 0, 0, dropped, 0]]


# --------------------------------------------------------------------------
# Per-file cache
# --------------------------------------------------------------------------
def write_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w") as fh:
            json.dump(data, fh)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def cached_rows(name, files, parse, cache_dir=None):
    """Rows for every file, parsing only those the cache has not already seen.

    -> (rows, files_parsed). The cache is rewritten to exactly `files`, so a
    transcript that left the window drops out instead of growing the file forever.
    """
    path = Path(cache_dir or CACHE_DIR) / f"{name}.json"
    try:
        cached = json.loads(path.read_text())
        old = cached["files"] if cached.get("version") == CACHE_VERSION else {}
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        old = {}
    fresh, rows, parsed = {}, [], 0
    for source in files:
        stat = source.stat()
        key = f"{stat.st_size}:{stat.st_mtime_ns}"
        entry = old.get(str(source))
        if not (isinstance(entry, dict) and entry.get("key") == key):
            entry = {"key": key, "rows": parse(source)}
            parsed += 1
        fresh[str(source)] = entry
        rows.extend(entry["rows"])
    write_json(path, {"version": CACHE_VERSION, "files": fresh})
    return rows, parsed


def in_window(root, pattern, days, now):
    """Transcripts modified inside the window. A file older than it cannot hold a record in it."""
    if not root.exists():
        return []
    cutoff = now - days * 86400
    return sorted(p for p in root.rglob(pattern) if p.is_file() and p.stat().st_mtime >= cutoff)


# --------------------------------------------------------------------------
# Rows -> the snapshot section
# --------------------------------------------------------------------------
def price(model, chain, row, base, write_mult):
    """API-list-price equivalent in USD, or None when no cited price covers the model."""
    rates = base.get(model)
    if rates is None:
        return None
    dollars_in, dollars_out, dollars_read = rates[:3]
    return (row["input"] * dollars_in + row["cached"] * dollars_read
            + row["cache_write"] * dollars_in * write_mult[chain]
            + row["output"] * dollars_out) / 1e6


def fold(rows, project_of, base, write_mult, today):
    """-> (windows, hit_rate, unpriced) for one provider."""
    cuts = {f"{days}d": (today - timedelta(days=days - 1)).isoformat() for days in WINDOWS}
    totals = {window: defaultdict(lambda: defaultdict(lambda: dict.fromkeys(FIELDS, 0)))
              for window in cuts}
    usd = {window: defaultdict(lambda: defaultdict(float)) for window in cuts}
    unpriced = set()
    for day, cwd, model, chain, reqs, inp, cached, cache_write, output, *_ in rows:
        if not reqs:
            continue  # a diagnostics-only row: it reports a gap, it is not usage
        project = project_of(cwd)
        one = {"reqs": reqs, "input": inp, "cached": cached,
               "cache_write": cache_write, "output": output}
        dollars = price(model, chain, one, base, write_mult)
        if dollars is None:
            unpriced.add(model)
        for window, cut in cuts.items():
            if day < cut:
                continue
            row = totals[window][project][model]
            for field in FIELDS:
                row[field] += one[field]
            if dollars is not None:
                usd[window][project][model] += dollars
    windows, hit_rate = {}, {}
    for window in sorted(cuts):
        windows[window] = {}
        hit_rate[window] = {}
        for project in sorted(totals[window]):
            models = totals[window][project]
            windows[window][project] = {
                model: {**models[model],
                        "usd_equiv": (None if model in unpriced
                                      else round(usd[window][project][model], 6))}
                for model in sorted(models)}
            seen = sum(models[m][f] for m in models for f in ("input", "cached", "cache_write"))
            cached = sum(models[m]["cached"] for m in models)
            hit_rate[window][project] = round(cached / seen, 4) if seen else None
    return windows, hit_rate, sorted(unpriced)


def alert(severity, text, fix_command, repo=None):
    row = {"source": "subscription", "severity": severity, "text": text,
           "fix_command": fix_command}
    if repo is not None:
        row["repo"] = repo
    return row


def _project_usd(models):
    """Sum numeric usd_equiv across models, skipping None (unpriced models)."""
    total = 0.0
    for row in (models or {}).values():
        if not isinstance(row, dict):
            continue
        usd = row.get("usd_equiv")
        if isinstance(usd, (int, float)) and not isinstance(usd, bool):
            total += usd
    return total


def burn_spike_alerts(section):
    """Warn when a project's 7d daily burn rate spikes above its prior-23d baseline."""
    alerts = []
    for provider, windows in sorted(section.items()):
        if not isinstance(windows, dict):
            continue
        win_7d, win_30d = windows.get("7d"), windows.get("30d")
        if not isinstance(win_7d, dict) or not isinstance(win_30d, dict):
            continue
        for project in sorted(win_7d):
            usd_7d = _project_usd(win_7d.get(project))
            usd_30d = _project_usd(win_30d.get(project))
            usd_prior23 = max(0.0, usd_30d - usd_7d)
            rate_7d = usd_7d / 7.0
            rate_prior23 = usd_prior23 / 23.0
            if rate_7d < SPIKE_DAILY_FLOOR_USD:
                continue
            if rate_prior23 == 0.0:
                text = (f"{project} ({provider}) daily burn spike: ${rate_7d:.2f}/day (7d) "
                        f"vs $0.00/day (prior 23d) — prior-23d baseline unavailable/zero")
            elif rate_7d >= SPIKE_RATIO * rate_prior23:
                ratio = rate_7d / rate_prior23
                text = (f"{project} ({provider}) daily burn spike: ${rate_7d:.2f}/day (7d) "
                        f"vs ${rate_prior23:.2f}/day (prior 23d) ({ratio:.1f}x)")
            else:
                continue
            alerts.append(alert(
                "warn", text, "/cost-audit", repo=project if project != "other" else None))
    return alerts


def codex_gaps_alert(rows, rollouts, today, days):
    """One alert naming the Codex usage this run could NOT attribute to a day and a model.

    The per-turn split covers everything a rollout actually records. What it cannot
    cover is a session that records no token counts at all, an event that carries
    none, and a session whose per-turn figures disagree with its own final running
    total — a thread reset mid-session, where the per-turn figures are the fuller
    number and are the ones kept. Each is counted and named here rather than spread
    across the days by guesswork or quietly dropped. None when there is no gap.
    """
    cut = (today - timedelta(days=days - 1)).isoformat()
    window = [row for row in rows if row[0] >= cut]
    silent = sum(1 for row in window if not row[4])
    dropped = sum(row[9] for row in window)
    disagreeing = sum(row[10] for row in window)
    if not (silent or dropped or disagreeing):
        return None
    return alert("info", f"Codex usage unattributed in the last {days} days: {silent:,} of "
                         f"{rollouts:,} rollouts record no token counts, {dropped:,} token_count "
                         f"events carry none, and {disagreeing:,} sessions' per-turn figures "
                         f"disagree with their own final running total (a thread reset; the "
                         f"per-turn figures are kept)", None)


def collect(config):
    """-> {subscription_usage, alerts} (a partial snapshot). Raises if the prices are missing."""
    if config.get("modules_only") and not any((root / BASELINE_REL).exists() for root in BASELINE_DIRS):
        return {}  # the cost module, which has the prices, is not installed here
    base, write_mult = baseline()  # abort: without a cited price table nothing here is honest
    project_of = repo_matcher(config)
    now = time.time()
    today = datetime.now(timezone.utc).date()
    longest = max(WINDOWS)
    alerts, section = [], {}
    unpriced, hit_rate = set(), {}
    for name, root, pattern, parse in (
            ("claude_code", CLAUDE_ROOT, "*.jsonl", parse_claude),
            ("codex", CODEX_ROOT, "rollout-*.jsonl", parse_codex)):
        files = in_window(root, pattern, longest, now)
        if not files:
            section[name] = {f"{days}d": {} for days in WINDOWS}
            hit_rate[name] = {f"{days}d": {} for days in WINDOWS}
            alerts.append(alert("info", f"no {name} transcripts under {root} in the last "
                                        f"{longest} days, so its usage reads as zero", None))
            continue
        rows, _ = cached_rows(name, files, parse, config.get("cache_dir"))
        section[name], hit_rate[name], missing = fold(rows, project_of, base, write_mult, today)
        unpriced.update(missing)
        if name == "codex":
            gaps = codex_gaps_alert(rows, len(files), today, longest)
            if gaps:
                alerts.append(gaps)
    section["cache_hit_rate"] = hit_rate
    section["unpriced_models"] = sorted(unpriced)
    if unpriced:
        alerts.append(alert(
            "info", "no cited price covers " + ", ".join(sorted(unpriced))
            + ", so their usd_equiv is null and fleet spend is understated",
            "add them to BASE in skills/cost-audit/scripts/cache_effort_baseline.py "
            "once a published price exists"))
    alerts.extend(burn_spike_alerts(section))
    return {"subscription_usage": section, "alerts": alerts}


if __name__ == "__main__":
    import argparse

    sys.path.insert(0, str(HERE))
    from snapshot import load_config

    ap = argparse.ArgumentParser(description="Print the subscription section of the snapshot.")
    ap.add_argument("--config", default=None, help="fleet.config.json (default: beside this file)")
    started = time.monotonic()
    part = collect(load_config(ap.parse_args().config))
    print(json.dumps(part, indent=2, ensure_ascii=False))
    print(f"# elapsed {time.monotonic() - started:.1f}s", file=sys.stderr)
