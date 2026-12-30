"""Build the fleet snapshot: run every collector, validate, write atomically.

    python3 scripts/fleet/snapshot.py [--config PATH] [--out PATH] [--network]

COLLECTOR CONTRACT (for s02a/s02b/s02c — add a module, never edit this file):
each module in COLLECTORS exposes `collect(config) -> dict`, a PARTIAL snapshot
whose keys are top-level snapshot keys (collect_subscription returns
{"subscription_usage": {...}, "alerts": [...]}). List values are appended, dict
values replace the (empty) section. Collectors run in COLLECTORS order and
`config["snapshot"]` is the snapshot merged so far (read it, do not mutate it),
so collect_alerts can read plans[]. `config["network"]` is True only with
--network.

A collector that fails to import, raises, or returns something the schema
refuses contributes NOTHING; its name goes into collector_failures and one act
alert with source 'collector' names it. The file is written through a temp file
in the same directory and os.replace, so a killed run never leaves half a file.
"""

import argparse
import copy
import importlib
import json
import math
import os
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

import jsonschema

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import alert_key  # noqa: E402
import render  # noqa: E402
SCHEMA_PATH = HERE / "snapshot_schema.json"
CONFIG_PATH = HERE / "fleet.config.json"
OUT_PATH = Path.home() / ".gearbox-state" / "fleet" / "snapshot.json"
# first_seen is always carried forward from THIS fixed location, never from
# --out: --out exists for comparisons (e.g. --network vs not) that must not
# perturb the age every other run measures against.
PREVIOUS_PATH = OUT_PATH
COLLECTORS = ("collect_plans", "collect_subscription", "collect_api_spend", "collect_alerts",
              "collect_left_behind", "collect_main_ci", "collect_vision", "collect_followups")
EMPTY = {"repos": [], "plans": [], "decisions": [], "subscription_usage": {}, "api_spend": {},
         "alerts": [], "left_behind": [], "collector_failures": [], "followups": []}
KINDS = ("post_session", "verifier_park", "pre_dispatch", "halt", "land_ack")


def _sound(value, limit=100):
    """Read-time check of parsed JSON: finite numbers (not inf/nan), UTF-8 strings, nesting <= limit."""
    if isinstance(value, str):
        return not any("\ud800" <= c <= "\udfff" for c in value)
    kids = list(value) + list(value.values()) if isinstance(value, dict) else value if isinstance(value, list) else ()
    return limit >= 0 and not (isinstance(value, float) and not math.isfinite(value)) and all(_sound(k, limit - 1) for k in kids)


def load_config(path=None):
    """The config object. No fallback exists (an empty one would look like a healthy,
    empty fleet): SystemExit names the path when it is unreadable or not a JSON object."""
    path = Path(path or CONFIG_PATH)
    try:
        config = json.loads(path.read_text(encoding="utf-8"))
        if not _sound(config):
            raise ValueError("nested too deep, non-finite or not UTF-8")
    except (OSError, ValueError, RecursionError) as exc:
        sys.exit(f"fleet config {path}: cannot read ({exc})")
    if not isinstance(config, dict):
        sys.exit(f"fleet config {path}: not a JSON object")
    return config


def load_schema():
    return json.loads(SCHEMA_PATH.read_text())


def merge(snapshot, part):
    """A new snapshot with `part` merged in; `snapshot` is left untouched."""
    out = copy.deepcopy(snapshot)
    if not isinstance(part, dict):
        raise TypeError(f"collect() returned {type(part).__name__}, not a dict")
    for key, value in part.items():
        if key == "generated_at" or key not in EMPTY:
            raise ValueError(f"collect() returned unknown snapshot key {key!r}")
        if isinstance(out[key], list) and isinstance(value, list):
            out[key].extend(value)
        else:
            out[key] = value
    return out


def failure_alert(name, error):
    return {"source": "collector", "severity": "act",
            "text": f"collector {name} failed, so its sections are empty: {error}",
            "fix_command": f"python3 {HERE / 'snapshot.py'}"}


def read_previous(path=None):
    """The previous snapshot, or None when there is nothing usable to read.

    Missing, unreadable, or not a JSON object all mean "no previous snapshot" —
    stamp_first_seen then treats every current alert as new. Never raises.
    """
    try:
        data = json.loads(Path(path or PREVIOUS_PATH).read_text())
    except Exception:  # noqa: BLE001 — a bad or absent file is not fatal here
        return None
    return data if isinstance(data, dict) else None


def _ordinal_keys(alerts_list):
    """alert_key() per alert, with a #2, #3, ... suffix for a repeat within ONE
    list, in collection order. Two alerts can share every field that alert_key()
    looks at (e.g. "slot s1"/"slot s2" once the digit is normalised) — the
    ordinal is what tells them apart. Which one is "#2" can swap between
    snapshots when the other resolves; accepted (see alert_key.py)."""
    counts, keys = {}, []
    for a in alerts_list:
        base = alert_key.alert_key(a)
        counts[base] = counts.get(base, 0) + 1
        keys.append(base if counts[base] == 1 else "%s#%d" % (base, counts[base]))
    return keys


def stamp_first_seen(alerts_list, previous_alerts, now=None):
    """Give every alert in `alerts_list` that lacks one a first_seen.

    An alert that already carries a first_seen is left untouched — this is
    what lets an alert that brings its own date keep its real age instead of
    being read as new.Anything still missing one gets the previous snapshot's
    value for the same key, or `now` for a genuinely new alert. Safe to call
    more than once on a growing list: an already-stamped alert is a no-op, and
    ordinal position only depends on entries already in the list. Mutates and
    returns `alerts_list`."""
    now = now or datetime.now(timezone.utc).isoformat(timespec="seconds")
    carried = {}
    if previous_alerts:
        for key, a in zip(_ordinal_keys(previous_alerts), previous_alerts):
            if a.get("first_seen"):
                carried[key] = a["first_seen"]
    for key, a in zip(_ordinal_keys(alerts_list), alerts_list):
        if not a.get("first_seen"):
            a["first_seen"] = carried.get(key, now)
    return alerts_list


NO_HISTORY_ALERT_TEXT = ("No previous snapshot was found at %s, so every alert's "
                          "age restarts today." % PREVIOUS_PATH)


def build(config, collectors=COLLECTORS, schema=None):
    validator = jsonschema.Draft202012Validator(schema or load_schema())
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    previous = read_previous()
    prev_alerts = previous.get("alerts") if isinstance(previous, dict) else None
    if not isinstance(prev_alerts, list):
        prev_alerts = None
    snap: dict = {"generated_at": now, **copy.deepcopy(EMPTY)}
    for name in collectors:
        try:
            module = importlib.import_module(name)
            part = module.collect({**config, "snapshot": copy.deepcopy(snap)})
            candidate = merge(snap, part)
            # Stamped before validation: first_seen is required by the schema, and
            # a collector's own alerts never carry one.
            stamp_first_seen(candidate["alerts"], prev_alerts, now)
            error = jsonschema.exceptions.best_match(validator.iter_errors(candidate))
            if error is not None:
                raise ValueError(f"schema refused its output at "
                                 f"{'/'.join(map(str, error.absolute_path))}: {error.message}")
            snap = candidate
        except Exception as e:  # noqa: BLE001 — every collector failure is recorded, never fatal
            snap["collector_failures"].append(name)
            snap["alerts"].append(failure_alert(name, f"{type(e).__name__}: {e}"))
            stamp_first_seen(snap["alerts"], prev_alerts, now)
    if previous is None:
        snap["alerts"].append({"source": "fleet", "severity": "info",
                                "text": NO_HISTORY_ALERT_TEXT, "fix_command": None,
                                "first_seen": now})
    snap["generated_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    validator.validate(snap)
    return snap


def write_atomic(snap, out):
    out.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".snapshot.", suffix=".tmp", dir=out.parent)
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(snap, f, indent=1, ensure_ascii=False)
            f.flush()
            os.fsync(f.fileno())
        with render.state_lock(out):
            os.replace(tmp, out)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def summary(snap, elapsed, out):
    plans = snap["plans"]
    count = {k: 0 for k in KINDS}
    for d in snap["decisions"]:
        count[d["kind"]] += 1
    lines = [
        f"generated_at: {snap['generated_at']}  ({elapsed:.1f}s)",
        f"repos: {len(snap['repos'])}",
        *(f"  {r['name']:<18} plans={r['plan_count']:<3} active={r['active_count']:<3} "
          f"needs_attention={r['needs_attention_count']:<2} stale={r['stale_count']:<2}"
          + (f" ERROR: {r['error']}" if r["error"] else "") for r in snap["repos"]),
        f"plans: {len(plans)}  active: {sum(p['lifecycle'] == 'active' for p in plans)}  "
        f"stale-lock: {sum(p['lifecycle'] == 'stale-lock' for p in plans)}  "
        f"needs_attention: {sum(p['needs_attention'] for p in plans)}  "
        f"stale: {sum(p['stale'] for p in plans)}",
        f"decisions: {len(snap['decisions'])}  " + "  ".join(f"{k}={v}" for k, v in count.items()),
        f"alerts: {len(snap['alerts'])}  left_behind: {len(snap['left_behind'])}",
        f"collector_failures: {snap['collector_failures'] or 'none'}",
        # The reason, or the next run overwrites the only copy of it.
        *(f"  {a['text']}" for a in snap["alerts"] if a["source"] == "collector"),
        "schema validation: PASS (snapshot_schema.json, Draft 2020-12)",
        f"written: {out}",
    ]
    return "\n".join(lines)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--config", default=None, help="fleet.config.json (default: beside this file)")
    ap.add_argument("--out", default=str(OUT_PATH), help="snapshot path")
    ap.add_argument("--network", action="store_true", help="let collectors probe network hosts")
    args = ap.parse_args(argv)
    started = time.monotonic()
    snap = build({**load_config(args.config), "network": args.network})
    out = Path(args.out).expanduser()
    write_atomic(snap, out)
    print(summary(snap, time.monotonic() - started, out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
