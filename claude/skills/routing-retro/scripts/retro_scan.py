#!/usr/bin/env python3
"""retro_scan.py — deterministic session-transcript scanner for /routing-retro.

Walks session transcript files (default layout: <projects-dir>/*/<session>.jsonl)
and emits per-session JSON: model mix (by abstract TIER, not raw model id), token
breakdown, cost (computed from the SSOT's `model_prices:` row of the served id),
duration, error/truncation counts, routing receipts, and /model-/effort switch
commands — so the judgment layer never has to read raw megabyte JSONLs.

stdlib-only (no PyYAML — regex parse of the SSOT, matching the drift guard's house
rule of not requiring a YAML dependency). Read-only: writes nothing anywhere.

Usage:
  retro_scan.py [--last N] [--since YYYY-MM-DD] [--project SUBSTR]
                [--exclude-session ID ...] [--ssot PATH] [--projects-dir PATH]
                [--provider NAME]

Selection: the N most-recently-modified session files (default 20), newest first,
optionally floor-bounded by --since (file mtime). Sessions whose records carry an
`entrypoint` starting with "sdk" (headless Agent-SDK runs) and any --exclude-session
id (pass the CURRENT session's id!) are skipped and reported in `skipped`.

Transcript cost is priced by exact served model id from `model_prices:` ONLY; an id
with no row is UNPRICED (`cost_accounting.unknown_id`), never priced by tier or family,
and a cost of null means "nothing here could be priced", not zero. Tiers come from
`providers.<provider>.models`; `prices.<provider>.<tier>`, when present, is only
reported as `tier_prices` for tier-level estimates. `--provider` (default: the SSOT's
`active_provider:`) picks the tier map and tier prices; it does not change served-id rates.
"""

import argparse
import glob
import json
import os
import re
import sys
from datetime import datetime, timezone

RATE_KEYS = ("in", "out", "cache_read", "cache_write_5m", "cache_write_1h")

RECEIPT_RX = re.compile(
    r"\b(mechanical|standard_build|agentic_build|deep_reasoning|linchpin)\b"
    r"\s*(?:→|->)\s*([\w./·]+)"
)
SWITCH_RX = re.compile(r"(?:^|\s|>)(/model|/effort)\b\s*([\w.\-\[\]]*)")

TIERS = ("cheap_fast", "workhorse", "frontier_reasoner")


def _sub_block(text, key, indent):
    """Return the raw text of a `<indent spaces><key>:` block's BODY (everything
    after that header line up to the next line at <= indent), tolerating a
    trailing inline comment on the header line itself. None if not found."""
    header_rx = re.compile(rf"^{' ' * indent}{re.escape(key)}:[^\n]*\n", re.M)
    hm = header_rx.search(text)
    if hm is None:
        return None
    body_start = hm.end()
    sib_rx = re.compile(rf"^ {{0,{indent}}}\S", re.M)
    sib = sib_rx.search(text, body_start)
    end = sib.start() if sib else len(text)
    return text[body_start:end]


def default_ssot():
    """The policy file for the layout this script was installed in.

    In the repo the script sits in claude/skills/routing-retro/scripts/, so the
    policy is three levels up (claude/model-routing.yaml). install.sh puts the skill
    in <home>/skills/routing-retro/scripts/, and the policy in
    <home>/claude/model-routing.yaml. Return the first candidate that exists, else
    the first one (so the error names a real path).
    """
    base = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "..")
    candidates = [os.path.join(base, "model-routing.yaml"),
                  os.path.join(base, "claude", "model-routing.yaml")]
    return next((c for c in candidates if os.path.isfile(c)), candidates[0])


def _flow_map(text, i):
    """Parse the YAML flow map opening at text[i] (numbers and nested maps only).
    Returns (dict, index after the closing brace); raises ValueError otherwise."""
    out, i = {}, i + 1
    entry = re.compile(r"\s*([\w-]+)\s*:\s*(?:(\{)|([\d.]+))")
    while True:
        end = re.compile(r"\s*\}").match(text, i)
        if end:
            return out, end.end()
        mo = entry.match(text, i)
        if not mo:
            raise ValueError(f"bad flow map near {text[i:i + 40]!r}")
        if mo.group(2):
            out[mo.group(1)], i = _flow_map(text, mo.start(2))
        else:
            out[mo.group(1)], i = float(mo.group(3)), mo.end()
        comma = re.compile(r"\s*,").match(text, i)
        i = comma.end() if comma else i


def parse_model_prices(ssot_path):
    """{served model id: row} from `model_prices:`; {} when the block is absent."""
    with open(ssot_path, encoding="utf-8") as f:
        block = _sub_block(f.read(), "model_prices", 0)
    if block is None:
        return {}
    rows = {}
    for mo in re.finditer(r"^  ([\w.\-\[\]]+):\s*(?=\{)", block, re.M):
        try:
            rows[mo.group(1)] = _flow_map(block, mo.end())[0]
        except ValueError as e:
            sys.exit(f"FATAL: model_prices.{mo.group(1)} in {ssot_path}: {e}")
    if not rows:
        sys.exit("FATAL: parsed zero rows from model_prices — parser or SSOT broken")
    return rows


def message_cost(model_prices, model_id, usage):
    """USD for one API response, or None (unpriced) when the exact id has no complete row."""
    row = model_prices.get(model_id)
    if row is None:
        return None
    tin = usage.get("input_tokens") or 0
    tout = usage.get("output_tokens") or 0
    cr = usage.get("cache_read_input_tokens") or 0
    cw = usage.get("cache_creation_input_tokens") or 0
    cc = usage.get("cache_creation") or {}
    w5 = cc.get("ephemeral_5m_input_tokens") or 0
    w1 = cc.get("ephemeral_1h_input_tokens") or 0
    if w5 + w1 == 0:
        w5 = cw  # no TTL breakdown — assume the cheaper 5m rate
    long_row = row.get("long_prompt")
    if long_row and tin + cr + cw > long_row.get("over", float("inf")):
        row = long_row  # the whole request bills at the long-prompt rates
    if not all(k in row for k in RATE_KEYS):
        return None
    tokens = (tin, tout, cr, w5, w1)
    return sum(n * row[k] for n, k in zip(tokens, RATE_KEYS)) / 1_000_000


def parse_ssot(ssot_path, provider_override=None):
    """Returns (active_provider, {tier: (in_rate, out_rate)}, {raw_model_id: tier}).
    The tier prices are {} for a provider with no `prices.<provider>:` rows."""
    with open(ssot_path, encoding="utf-8") as f:
        text = f.read()

    m = re.search(r"^active_provider:\s*(\S+)", text, re.M)
    if not m:
        sys.exit("FATAL: no `active_provider:` scalar in " + ssot_path)
    active_provider = provider_override or m.group(1)

    # providers.<active_provider>.models: raw model id -> tier
    providers_block = _sub_block(text, "providers", 0)
    if providers_block is None:
        sys.exit("FATAL: no `providers:` block in " + ssot_path)
    prov_body = _sub_block(providers_block, active_provider, 2)
    if prov_body is None:
        sys.exit(f"FATAL: no `providers.{active_provider}:` block in " + ssot_path)

    models_block = _sub_block(prov_body, "models", 4)
    model_to_tier = {}
    if models_block:
        for mo in re.finditer(r"^\s{6}([\w-]+):\s*(\S+)", models_block, re.M):
            tier, model_id = mo.group(1), mo.group(2)
            if tier in TIERS:
                model_to_tier[model_id.rstrip(",")] = tier

    # prices.<active_provider>.<tier>: {in, out}
    price_body = _sub_block(_sub_block(text, "prices", 0) or "", active_provider, 2)
    prices = {}
    if price_body is None:  # e.g. zai: no example prices recorded
        return active_provider, prices, model_to_tier

    for mo in re.finditer(r"^\s{4}([\w-]+):\s*\{\s*in:\s*([\d.]+),\s*out:\s*([\d.]+)", price_body, re.M):
        tier = mo.group(1)
        if tier in TIERS:
            prices[tier] = (float(mo.group(2)), float(mo.group(3)))

    if not prices:
        sys.exit(f"FATAL: parsed zero tier rows from prices.{active_provider} — parser or SSOT broken")

    return active_provider, prices, model_to_tier


def resolve_tier(raw_model_id, model_to_tier):
    """Map a raw model id seen in a transcript to an abstract tier, via the active
    provider's `models:` map (exact match, then substring, both directions —
    ids sometimes carry version/date suffixes the SSOT entry omits or vice versa)."""
    if not raw_model_id:
        return None
    if raw_model_id in model_to_tier:
        return model_to_tier[raw_model_id]
    low = raw_model_id.lower()
    for mid, tier in model_to_tier.items():
        mid_low = mid.lower()
        if mid_low and (mid_low in low or low in mid_low):
            return tier
    return None


def iter_text_blocks(content):
    """Yield text strings from a message content (str or list-of-blocks)."""
    if isinstance(content, str):
        yield content
    elif isinstance(content, list):
        for blk in content:
            if isinstance(blk, dict) and blk.get("type") == "text":
                yield blk.get("text") or ""


def scan_session(path, model_prices, model_to_tier):
    s = {
        "session_id": os.path.splitext(os.path.basename(path))[0],
        "project": os.path.basename(os.path.dirname(path)),
        "file": path,
        "entrypoint": None,
        "git_branch": None,
        "ai_title": None,
        "first_prompt": None,
        "started": None,
        "ended": None,
        "duration_min": None,
        "assistant_messages": 0,
        "sidechain_messages": 0,
        "tiers": {},           # tier (or "other") -> {messages, in, out, cache_w, cache_r, cost_usd, unpriced_messages}
        "unknown_models": {},  # raw id -> message count (no tier resolved)
        "unpriced_models": {},  # raw id -> message count (no model_prices row; not in cost_usd)
        "cost_usd": 0.0,
        "tool_errors": 0,
        "api_errors": 0,
        "max_tokens_truncations": 0,
        "routing_receipts": [],
        "model_effort_switches": [],
    }
    ts_first = ts_last = None
    seen_ids, truncated_ids = set(), set()
    priced_messages = 0
    with open(path, encoding="utf-8") as f:
        for line in f:
            try:
                d = json.loads(line)
            except Exception:
                continue
            ts = d.get("timestamp")
            if isinstance(ts, str):
                ts_first = ts_first or ts
                ts_last = ts
            if s["entrypoint"] is None and d.get("entrypoint"):
                s["entrypoint"] = d["entrypoint"]
            if s["git_branch"] is None and d.get("gitBranch"):
                s["git_branch"] = d["gitBranch"]
            if d.get("type") == "ai-title" and d.get("aiTitle"):
                s["ai_title"] = d["aiTitle"]
            if d.get("isApiErrorMessage"):
                s["api_errors"] += 1

            rtype = d.get("type")
            msg = d.get("message") or {}

            if rtype == "user":
                content = msg.get("content")
                if isinstance(content, list):
                    for blk in content:
                        if isinstance(blk, dict) and blk.get("type") == "tool_result" and blk.get("is_error"):
                            s["tool_errors"] += 1
                for text in iter_text_blocks(content):
                    if s["first_prompt"] is None and text.strip() and not d.get("isSidechain"):
                        s["first_prompt"] = text.strip()[:300]
                    for mo in SWITCH_RX.finditer(text):
                        s["model_effort_switches"].append((mo.group(1) + " " + mo.group(2)).strip())

            elif rtype == "assistant":
                # One API response is written as one line per content block, all with the
                # same message.id and usage: count usage once, read content on every line.
                mid = msg.get("id")
                if (msg.get("stop_reason") == "max_tokens") or (
                    isinstance(msg.get("stop_details"), dict) and msg["stop_details"].get("reason") == "max_tokens"
                ):
                    if not mid or mid not in truncated_ids:
                        s["max_tokens_truncations"] += 1
                    truncated_ids.add(mid)
                for text in iter_text_blocks(msg.get("content")):
                    for mo in RECEIPT_RX.finditer(text):
                        s["routing_receipts"].append(f"{mo.group(1)} -> {mo.group(2)}")
                if mid and mid in seen_ids:
                    continue
                if mid:
                    seen_ids.add(mid)
                if d.get("isSidechain"):
                    s["sidechain_messages"] += 1
                s["assistant_messages"] += 1
                model = msg.get("model")
                usage = msg.get("usage") or {}
                if model == "<synthetic>":  # local record, no API request: nothing to price
                    s["unknown_models"][model] = s["unknown_models"].get(model, 0) + 1
                    continue
                tier = resolve_tier(model, model_to_tier)
                cost = message_cost(model_prices, model, usage)
                if tier is None:
                    key = model or "?"
                    s["unknown_models"][key] = s["unknown_models"].get(key, 0) + 1
                row = s["tiers"].setdefault(tier or "other", {"messages": 0, "in": 0, "out": 0, "cache_w": 0, "cache_r": 0, "cost_usd": None, "unpriced_messages": 0})
                row["messages"] += 1
                row["in"] += usage.get("input_tokens") or 0
                row["out"] += usage.get("output_tokens") or 0
                row["cache_w"] += usage.get("cache_creation_input_tokens") or 0
                row["cache_r"] += usage.get("cache_read_input_tokens") or 0
                if cost is None:
                    key = model or "?"
                    row["unpriced_messages"] += 1
                    s["unpriced_models"][key] = s["unpriced_models"].get(key, 0) + 1
                else:
                    priced_messages += 1
                    row["cost_usd"] = (row["cost_usd"] or 0.0) + cost
                    s["cost_usd"] += cost

    if ts_first and ts_last:
        try:
            t0 = datetime.fromisoformat(ts_first.replace("Z", "+00:00"))
            t1 = datetime.fromisoformat(ts_last.replace("Z", "+00:00"))
            s["started"], s["ended"] = ts_first, ts_last
            s["duration_min"] = round((t1 - t0).total_seconds() / 60, 1)
        except ValueError:
            pass
    total_msgs = sum(r["messages"] for r in s["tiers"].values())
    for r in s["tiers"].values():
        r["mix_pct"] = round(100.0 * r["messages"] / total_msgs, 1) if total_msgs else 0.0
        if r["cost_usd"] is not None:
            r["cost_usd"] = round(r["cost_usd"], 4)
    s["cost_usd"] = None if s["unpriced_models"] and not priced_messages else round(s["cost_usd"], 4)
    s["routing_receipts"] = s["routing_receipts"][:20]
    s["model_effort_switches"] = s["model_effort_switches"][:20]
    return s


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--last", type=int, default=20, help="max sessions to scan (default 20)")
    ap.add_argument("--since", default=None, help="only sessions modified on/after YYYY-MM-DD")
    ap.add_argument("--project", default=None, help="substring filter on the project dir name")
    ap.add_argument("--exclude-session", action="append", default=[], help="session id to skip (pass the CURRENT session id)")
    ap.add_argument("--ssot", default=default_ssot(),
                     help="path to model-routing.yaml (default: the first that exists of "
                          "<three levels up>/model-routing.yaml and <three levels up>/claude/model-routing.yaml)")
    ap.add_argument("--projects-dir", default=os.path.expanduser("~/.claude/projects"),
                     help="root dir containing <project>/<session>.jsonl transcripts")
    ap.add_argument("--provider", default=None, help="use this provider's tier map instead of the SSOT's active_provider")
    args = ap.parse_args()

    ssot_path = os.path.normpath(args.ssot)
    active_provider, prices, model_to_tier = parse_ssot(ssot_path, args.provider)
    model_prices = parse_model_prices(ssot_path)

    since_ts = None
    if args.since:
        since_ts = datetime.strptime(args.since, "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp()

    files = glob.glob(os.path.join(args.projects_dir, "*", "*.jsonl"))
    if args.project:
        files = [f for f in files if args.project in os.path.basename(os.path.dirname(f))]
    if since_ts:
        files = [f for f in files if os.path.getmtime(f) >= since_ts]
    files.sort(key=os.path.getmtime, reverse=True)

    sessions, skipped = [], []
    for fp in files:
        if len(sessions) >= args.last:
            break
        sid = os.path.splitext(os.path.basename(fp))[0]
        if sid in args.exclude_session:
            skipped.append({"session_id": sid, "reason": "excluded (current session?)"})
            continue
        s = scan_session(fp, model_prices, model_to_tier)
        if s["entrypoint"] and s["entrypoint"].startswith("sdk"):
            skipped.append({"session_id": sid, "reason": f"entrypoint={s['entrypoint']}"})
            continue
        if s["assistant_messages"] == 0:
            skipped.append({"session_id": sid, "reason": "no assistant messages"})
            continue
        sessions.append(s)

    out = {
        "note": (
            f"Costs are priced by exact served model id from model_prices: ({ssot_path}). "
            "Messages in unpriced_models are NOT in any cost_usd; null cost_usd means unpriced, not zero. "
            "Effort is NOT recorded in transcripts — it must be INFERRED "
            "(local settings + env overrides + receipts), never claimed as measured."
        ),
        "active_provider": active_provider,
        "params": {"last": args.last, "since": args.since, "project": args.project,
                   "excluded": args.exclude_session},
        "tier_prices": {k: {"in": v[0], "out": v[1]} for k, v in sorted(prices.items())},
        "sessions": sessions,
        "skipped": skipped,
        "totals": {
            "sessions": len(sessions),
            "cost_usd": (None if sessions and all(s["cost_usd"] is None for s in sessions)
                         else round(sum(s["cost_usd"] or 0 for s in sessions), 2)),
            "unpriced_messages": sum(sum(s["unpriced_models"].values()) for s in sessions),
            "tool_errors": sum(s["tool_errors"] for s in sessions),
            "api_errors": sum(s["api_errors"] for s in sessions),
            "max_tokens_truncations": sum(s["max_tokens_truncations"] for s in sessions),
            "receipts_found": sum(len(s["routing_receipts"]) for s in sessions),
        },
    }
    json.dump(out, sys.stdout, indent=1)
    print()


if __name__ == "__main__":
    main()
