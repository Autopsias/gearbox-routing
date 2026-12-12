#!/usr/bin/env python3
"""retro_scan.py — deterministic session-transcript scanner for /routing-retro.

Walks ~/.claude/projects/*/<session>.jsonl transcripts and emits per-session JSON:
model mix, token breakdown, cost (computed against the SSOT `prices:` block),
duration, error/truncation counts, Task/Agent dispatches, and /model-/effort switch
commands — so the judgment layer never has to read raw megabyte JSONLs.

stdlib-only (no PyYAML — regex parse of the SSOT, matching verify-routing.sh's
house rule). Read-only: writes nothing anywhere.

Usage:
  retro_scan.py [--last N] [--since YYYY-MM-DD] [--until YYYY-MM-DD] [--project SUBSTR]
                [--exclude-session ID ...] [--ssot PATH] [--projects-dir PATH]

Selection: the N most-recently-modified session files (default 20), newest first,
optionally floor-bounded by --since (file mtime). With --until the window is by date
instead: sessions chosen by their first valid timestamp (UTC), and only replies and events dated
inside [--since, --until] (UTC, inclusive) are counted; the mtime floor is not applied. Sessions whose records carry
`entrypoint: sdk-py` (headless Agent-SDK runs) and any --exclude-session id
(pass the CURRENT session's id!) are skipped and reported in `skipped`.
"""

import argparse
import glob
import json
import os
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

from compaction_ledger import autocompact_window as _ledger_autocompact_window
from compaction_ledger import load_policy_types
from retro_window import in_window, selection_digests, utc_date

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts"))  # harness scripts/
import model_prices  # noqa: E402

# Cache pricing multipliers relative to the SSOT input rate (Anthropic standard:
# cache read = 0.1x input; cache write = 1.25x (5m TTL) / 2x (1h TTL) input).
# The base in/out rates themselves come from the SSOT — never hardcoded here.
CACHE_READ_X = 0.10
CACHE_W5M_X = 1.25
CACHE_W1H_X = 2.00

SUFFIX_RX = re.compile(r"\[[^\]]*\]$")  # served-id suffix such as [1m]: same model, not a change

SWITCH_RX = re.compile(r"(?:^|\s|>)(/model|/effort)\b\s*([\w.\-\[\]]*)")


def parse_ssot_prices(ssot_path):
    """{family: (in_rate, out_rate)} from the SSOT `prices:` block, $/MTok."""
    with open(ssot_path, encoding="utf-8") as f:
        text = f.read()
    start = text.find("\nprices:\n")
    if start == -1:
        sys.exit("FATAL: no `prices:` block in " + ssot_path)
    m = re.search(r"^\S", text[start + len("\nprices:\n"):], re.M)
    end = start + len("\nprices:\n") + (m.start() if m else len(text))
    block = text[start:end]
    prices = {}
    for mo in re.finditer(r"^\s{2}(\w+):\s*\{\s*in:\s*([\d.]+),\s*out:\s*([\d.]+)", block, re.M):
        prices[mo.group(1)] = (float(mo.group(2)), float(mo.group(3)))
    if not prices:
        sys.exit("FATAL: parsed zero rows from SSOT `prices:` — parser or SSOT broken")
    return prices


def model_family(model_id):
    """Map an API model id (e.g. claude-fable-5, claude-opus-4-8[1m]) to a prices: key."""
    mid = (model_id or "").lower()
    for fam in ("fable", "opus", "sonnet", "haiku"):
        if fam in mid:
            return fam
    return None


def base_model_id(model_id):
    """The served id without a trailing [...] suffix, for change comparison."""
    return SUFFIX_RX.sub("", model_id or "")


def iter_text_blocks(content):
    """Yield text strings from a message content (str or list-of-blocks)."""
    if isinstance(content, str):
        yield content
    elif isinstance(content, list):
        for blk in content:
            if isinstance(blk, dict) and blk.get("type") == "text":
                yield blk.get("text") or ""


def _empty_session(path):
    """The per-session record, every field declared up front so a key that never
    fires still shows in the output rather than going missing."""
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
        "models": {},          # family -> {messages, in, out, cache_w, cache_r, cost_usd}
        "unknown_models": {},  # raw id -> message count (no prices: row)
        "family_priced_models": {},  # raw id -> message count (no model_prices: row; priced by family)
        "cost_usd": 0.0,
        "context_peak_tokens": 0,   # largest single-message context (fresh + cache read + cache write)
        "base_context_tokens": None, # context on the FIRST assistant call — what every session pays before it does anything
        "compactions": 0,            # compact boundaries in the transcript (the compaction retro's own denominator input)
        "session_type": None,        # live type from ~/.gearbox-state/compaction/policy/<sid>.json, else None ('untyped')
        "autocompact_window_inferred": None,  # null unless a settings/launch record is found
        "reread_cost_usd": 0.0,     # spend on cache READS only — the price of carrying context forward
        "tool_errors": 0,
        "api_errors": 0,
        "max_tokens_truncations": 0,
        "agent_dispatches": [],
        "model_effort_switches": [],  # typed /model and /effort commands only
        "model_changes": [],          # change of served model id between main-chain replies (list capped at 100)
        "model_change_count": 0,      # the full count, taken before the cap
        "model_family_change_count": 0,  # changes that also cross a family (opus to sonnet)
        "family_cost_exact": {},      # family -> unrounded cost, so shares do not round small spends to 0
        "_last_model": None,
        "_seen_ids": set(),    # message ids already counted; dropped in _finalize_session
    }
    return s


def _finalize_session(s, ts_first, ts_last):
    """Derived fields and the caps: duration, per-model mix, and the re-read share."""
    s.pop("_seen_ids", None)
    s.pop("_last_model", None)
    if ts_first and ts_last:
        try:
            t0 = datetime.fromisoformat(ts_first.replace("Z", "+00:00"))
            t1 = datetime.fromisoformat(ts_last.replace("Z", "+00:00"))
            s["started"], s["ended"] = ts_first, ts_last
            s["duration_min"] = round((t1 - t0).total_seconds() / 60, 1)
        except ValueError:
            pass
    total_msgs = sum(r["messages"] for r in s["models"].values())
    s["family_cost_exact"] = {f: r["cost_usd"] for f, r in s["models"].items()}
    for r in s["models"].values():
        r["mix_pct"] = round(100.0 * r["messages"] / total_msgs, 1) if total_msgs else 0.0
        r["cost_usd"] = round(r["cost_usd"], 4)
    # Share of session spend that went on re-reading carried context rather than on
    # fresh input + output. HIGH IS NOT AUTOMATICALLY BAD — see the rubric's
    # context-bloat flag: cache reads are the cheap outcome, the question the judgment
    # layer answers is whether the carried context was still RELEVANT.
    s["reread_cost_pct"] = (
        round(100.0 * s["reread_cost_usd"] / s["cost_usd"], 1) if s["cost_usd"] else 0.0
    )
    s["reread_cost_usd"] = round(s["reread_cost_usd"], 4)
    s["cost_usd"] = round(s["cost_usd"], 4)
    s["agent_dispatches"] = s["agent_dispatches"][:40]
    s["model_effort_switches"] = s["model_effort_switches"][:20]
    s["model_changes"] = s["model_changes"][:100]  # counts were taken before this trim
    return s


def _scan_user_turn(d, msg, s, counted):
    """A user turn: tool errors, the first prompt, and any model/effort switch it announces.
    counted False (record outside the dates): only the first prompt is kept."""
    content = msg.get("content")
    if isinstance(content, list):
        for blk in content:
            if isinstance(blk, dict) and blk.get("type") == "tool_result" and blk.get("is_error"):
                s["tool_errors"] += counted
    for text in iter_text_blocks(content):
        if s["first_prompt"] is None and text.strip() and not d.get("isSidechain"):
            s["first_prompt"] = text.strip()[:300]
        for mo in SWITCH_RX.finditer(text) if counted else ():
            s["model_effort_switches"].append((mo.group(1) + " " + mo.group(2)).strip())


def _scan_assistant_turn(d, msg, prices, s, model_rates=None):
    """An assistant turn: model attribution, token accounting, cost, and the dispatches it carries."""
    # Claude Code writes ONE line per content block of an API response, and every
    # line repeats the same message.id and the same usage. Count usage once per id
    # (measured: 9207 lines, 4434 ids, cost reported 2.4x too high).
    mid = msg.get("id")
    if mid and mid in s["_seen_ids"]:
        _scan_assistant_content(msg, s)
        return
    if mid:
        s["_seen_ids"].add(mid)
    if d.get("isSidechain"):
        s["sidechain_messages"] += 1
    s["assistant_messages"] += 1
    fam = model_family(msg.get("model"))
    usage = msg.get("usage") or {}
    # Context size is priceless-agnostic — measure it even for unpriced models.
    ctx = (
        (usage.get("input_tokens") or 0)
        + (usage.get("cache_read_input_tokens") or 0)
        + (usage.get("cache_creation_input_tokens") or 0)
    )
    s["context_peak_tokens"] = max(s["context_peak_tokens"], ctx)
    # Model changes come from the reply ids, not the typed /model command (typed
    # commands found 28 in the 2026-11-09..18 window; reply ids show 72). Main chain only; synthetic
    # error replies carry no real model.
    served = msg.get("model")
    if not d.get("isSidechain") and served and served != "<synthetic>":
        prev, cur = s["_last_model"], base_model_id(served)
        if prev and prev != cur:
            s["model_change_count"] += 1
            if (model_family(prev) or prev) != (model_family(cur) or cur):
                s["model_family_change_count"] += 1
            s["model_changes"].append({
                "from": prev, "to": cur,
                "reply_index": s["assistant_messages"] - 1,
                "context_tokens_written": usage.get("cache_creation_input_tokens") or 0,
            })
        s["_last_model"] = cur
    if s["base_context_tokens"] is None and ctx:
        s["base_context_tokens"] = ctx
    if fam is None or fam not in prices:
        key = msg.get("model") or "?"
        s["unknown_models"][key] = s["unknown_models"].get(key, 0) + 1
    else:
        row = s["models"].setdefault(fam, {"messages": 0, "in": 0, "out": 0, "cache_w": 0, "cache_r": 0, "cost_usd": 0.0})
        row["messages"] += 1
        tin = usage.get("input_tokens") or 0
        tout = usage.get("output_tokens") or 0
        cw = usage.get("cache_creation_input_tokens") or 0
        cr = usage.get("cache_read_input_tokens") or 0
        cc = usage.get("cache_creation") or {}
        w5 = cc.get("ephemeral_5m_input_tokens") or 0
        w1 = cc.get("ephemeral_1h_input_tokens") or 0
        if w5 + w1 == 0:
            w5 = cw  # no TTL breakdown — assume the cheaper 5m rate
        # Price by the SERVED id: a family row prices an old model at today's
        # rate and uses one read multiplier for every model (2026-09-22 retro).
        exact = model_prices.rates_for(model_rates or {}, msg.get("model"), tin + cr + cw)  # prompt = input + cache reads + writes
        if exact:
            in_rate, out_rate, read_rate = exact[:3]
        else:
            in_rate, out_rate = prices[fam]
            read_rate = in_rate * CACHE_READ_X
            key = msg.get("model") or "?"
            s["family_priced_models"][key] = s["family_priced_models"].get(key, 0) + 1
        cost = (
            tin * in_rate
            + tout * out_rate
            + cr * read_rate
            + w5 * in_rate * CACHE_W5M_X
            + w1 * in_rate * CACHE_W1H_X
        ) / 1_000_000
        row["in"] += tin
        row["out"] += tout
        row["cache_w"] += cw
        row["cache_r"] += cr
        row["cost_usd"] += cost
        s["cost_usd"] += cost
        s["reread_cost_usd"] += cr * read_rate / 1_000_000
    if (msg.get("stop_reason") == "max_tokens") or (
        isinstance(msg.get("stop_details"), dict) and msg["stop_details"].get("reason") == "max_tokens"
    ):
        s["max_tokens_truncations"] += 1
    _scan_assistant_content(msg, s)


def _scan_assistant_content(msg, s):
    """The dispatches ONE transcript line carries — runs on every line,
    because each line of a split API response holds a different content block."""
    # Mechanical dispatch record (2026-08-18 retro decision #3): every
    # Task/Agent tool_use carries subagent_type + model params.
    # Class judgment stays with the retro's judgment layer.
    content = msg.get("content")
    if isinstance(content, list):
        for blk in content:
            if isinstance(blk, dict) and blk.get("type") == "tool_use"                                 and blk.get("name") in ("Task", "Agent"):
                inp = blk.get("input") or {}
                s["agent_dispatches"].append({
                    "agent": inp.get("subagent_type") or "general-purpose",
                    "model": inp.get("model"),
                })


def _scan_assistant_message(d, msg, prices, rtype, s, model_rates=None, counted=True):
    """One assistant message: model attribution, token accounting, cost, and the dispatches it carries."""
    if rtype == "user":
        _scan_user_turn(d, msg, s, counted)

    elif rtype == "assistant":
        _scan_assistant_turn(d, msg, prices, s, model_rates)


def _scan_line(line, prices, s, ts_first, ts_last, model_rates=None, window=None):
    """Fold ONE transcript line into the session record.

    Returns the running (ts_first, ts_last) pair — the only two values that
    outlive the loop; everything else is accumulated into `s` in place.
    """
    try:
        d = json.loads(line)
    except (ValueError, RecursionError):  # JSONDecodeError is a ValueError
        return ts_first, ts_last
    ts = d.get("timestamp")
    if isinstance(ts, str) and utc_date(ts):
        ts_first = ts_first or ts
        ts_last = ts
    # bounded mode: a record dated outside the window cannot set the entrypoint
    # (it decides session selection, so it must not depend on data past --until)
    counted = in_window(ts, window)
    if s["entrypoint"] is None and d.get("entrypoint") and counted:
        s["entrypoint"] = d["entrypoint"]
    if s["git_branch"] is None and d.get("gitBranch"):
        s["git_branch"] = d["gitBranch"]
    if d.get("type") == "ai-title" and d.get("aiTitle"):
        s["ai_title"] = d["aiTitle"]
    if d.get("isApiErrorMessage") and counted:
        s["api_errors"] += 1
    # ONE compaction writes TWO records: a `type: system` record carrying
    # subtype `compact_boundary`, and a separate `type: user` record carrying
    # `isCompactSummary`. Measured over 10061 local transcripts: 107 boundaries,
    # 107 summaries, ZERO records carrying both. Counting either marker therefore
    # doubled every session's count. The boundary is the event; count only it.
    if d.get("subtype") == "compact_boundary" and counted:
        s["compactions"] += 1

    rtype = d.get("type")
    msg = d.get("message") or {}

    if rtype == "assistant" and not counted:  # bounded mode: a reply outside the dates does not count
        return ts_first, ts_last
    _scan_assistant_message(d, msg, prices, rtype, s, model_rates, counted)
    return ts_first, ts_last


# ONE definition of each, in the leaf module both halves of the skill import.
# These two readers were restated here line for line; the copy is exactly how the
# GENERIC_AGENTS set drifted from the hook's own definition earlier in this
# session. Consumers of the two per-session fields these fill (MOVE 1 mandates
# both): `session_type` feeds totals.typed_sessions below, and downstream the
# compaction retro re-reads the policy files itself — the same source — rather
# than trusting a scan snapshot. `autocompact_window_inferred` is the CURRENT
# settings window stamped on every scanned session, because transcripts record
# no window and no launch record exists: it says "the window at scan time",
# NEVER "the window this session ran under", and compaction_report reads the
# settings file directly for the predicted-vs-realized line for that reason.
compaction_policy_types = load_policy_types
autocompact_window = _ledger_autocompact_window


def scan_session(path, prices, model_rates=None, window=None):
    s = _empty_session(path)
    ts_first = ts_last = None
    with open(path, encoding="utf-8") as f:
        for line in f:
            ts_first, ts_last = _scan_line(line, prices, s, ts_first, ts_last, model_rates, window)

    return _finalize_session(s, ts_first, ts_last)


def family_share(sessions):
    """List-price share of main-chain reply spend by model family. The 14-day
    check reruns this same function, so both windows use one method."""
    cost = {f: 0.0 for f in ("fable", "opus", "sonnet", "haiku")}
    for s in sessions:
        # unrounded per-family cost; the rounded models[].cost_usd would zero small spends
        for fam, c in s["family_cost_exact"].items():
            cost[fam] = cost.get(fam, 0.0) + c
    total = sum(cost.values())
    return {f: round(c / total, 4) if total else 0.0 for f, c in cost.items()}


def _select_sessions(args, prices, model_rates, window, since_ts):
    """Glob, filter and scan transcripts; return (sessions, skipped)."""
    files = glob.glob(os.path.join(args.projects_dir, "*", "*.jsonl"))
    if args.project:
        files = [f for f in files if args.project in os.path.basename(os.path.dirname(f))]
    # another session can delete a transcript between the glob and the stat
    mtimes = {}
    for f in files:
        try:
            mtimes[f] = os.path.getmtime(f)
        except FileNotFoundError:
            pass
    files = [f for f in mtimes if not since_ts or mtimes[f] >= since_ts]
    files.sort(key=mtimes.__getitem__, reverse=True)

    sessions, skipped = [], []
    for fp in files:
        if len(sessions) >= args.last:
            break
        sid = os.path.splitext(os.path.basename(fp))[0]
        if sid in args.exclude_session:
            skipped.append({"session_id": sid, "reason": "excluded (current session?)"})
            continue
        try:
            s = scan_session(fp, prices, model_rates, window)
        except FileNotFoundError:
            skipped.append({"session_id": sid, "reason": "deleted during scan"})
            continue
        if s["entrypoint"] and s["entrypoint"].startswith("sdk") and not args.include_sdk:
            skipped.append({"session_id": sid, "reason": f"entrypoint={s['entrypoint']}"})
            continue
        if s["assistant_messages"] == 0:
            skipped.append({"session_id": sid, "reason": "no assistant messages"})
            continue
        if args.until:
            day = utc_date(s["started"] or "")
            if not day or day > args.until or (args.since and day < args.since):
                skipped.append({"session_id": sid, "reason": f"started {day or '?'} outside window"})
                continue
        sessions.append(s)
    return sessions, skipped


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--last", type=int, default=20, help="max sessions to scan (default 20)")
    ap.add_argument("--since", default=None, help="only sessions modified on/after YYYY-MM-DD")
    ap.add_argument("--until", default=None,
                    help="bounded mode: keep sessions whose first valid timestamp is dated (UTC) from --since "
                         "to --until, both inclusive, and count only replies dated in that range; "
                         "no file-mtime floor. Without --until, --since stays a file-mtime floor")
    ap.add_argument("--project", default=None, help="substring filter on the project dir name")
    ap.add_argument("--exclude-session", action="append", default=[], help="session id to skip (pass the CURRENT session id)")
    ap.add_argument("--ssot", default=os.path.expanduser("~/.claude/model-routing.yaml"))
    ap.add_argument("--projects-dir", default=os.path.expanduser("~/.claude/projects"))
    ap.add_argument("--include-sdk", action="store_true",
                    help="keep entrypoint=sdk* (headless Agent-SDK) sessions. OFF by default "
                         "for the routing retro; the COMPACTION retro turns it ON, because the "
                         "compaction hooks fire in dispatched subagent sessions too and "
                         "excluding them would hide most of the instrument's own denominator")
    ap.add_argument("--policy-dir", default=os.path.expanduser("~/.gearbox-state/compaction/policy"),
                    help="compaction-policy files, for each session's live type")
    ap.add_argument("--settings", default=os.path.expanduser("~/.claude/settings.json"),
                    help="settings record the auto-compact window is read from")
    args = ap.parse_args()

    prices = parse_ssot_prices(args.ssot)
    model_rates = model_prices.load(args.ssot)

    since_ts = None
    window = (args.since, args.until) if args.until else None
    if args.since and not window:
        since_ts = datetime.strptime(args.since, "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp()

    sessions, skipped = _select_sessions(args, prices, model_rates, window, since_ts)

    policy_types = compaction_policy_types(args.policy_dir)
    window = autocompact_window(args.settings)
    for s in sessions:
        s["session_type"] = policy_types.get(s["session_id"])
        s["autocompact_window_inferred"] = window

    out = {
        "note": (
            "Costs are priced per SERVED model id from the SSOT model_prices: block "
            f"({args.ssot}): its own in/out/cache-read rates, writes {CACHE_W5M_X}x/{CACHE_W1H_X}x-in. "
            "An id with no row falls back to its prices: family row with a "
            f"{CACHE_READ_X}x-in read and is counted in family_priced_models. "
            "Effort is NOT recorded in transcripts — it must be INFERRED "
            "(settings.json effortLevel + env overrides + /effort switches), never claimed as measured."
        ),
        "params": {"last": args.last, "since": args.since, "until": args.until, "project": args.project,
                   "excluded": args.exclude_session},
        "prices_used": {k: {"in": v[0], "out": v[1]} for k, v in sorted(prices.items())},
        "model_prices_used": {k: {"in": v[0], "out": v[1], "cache_read": v[2]}
                              for k, v in sorted(model_rates.items())},
        "selection": {
            "filter": ("session start date (UTC, first valid timestamp), inclusive; only replies dated "
                       "in the window are counted" if args.until
                       else "file modification time floor (--since)"),
            "files": len(sessions),
            **selection_digests(sessions),
        },
        "sessions": sessions,
        "skipped": skipped,
        "totals": {
            "sessions": len(sessions),
            "cost_usd": round(sum(s["cost_usd"] for s in sessions), 2),
            "reread_cost_usd": round(sum(s["reread_cost_usd"] for s in sessions), 2),
            "tool_errors": sum(s["tool_errors"] for s in sessions),
            "api_errors": sum(s["api_errors"] for s in sessions),
            "max_tokens_truncations": sum(s["max_tokens_truncations"] for s in sessions),
            "compactions": sum(s["compactions"] for s in sessions),
            "typed_sessions": sum(1 for s in sessions if s["session_type"]),
            "model_changes": sum(s["model_change_count"] for s in sessions),
            "model_family_changes": sum(s["model_family_change_count"] for s in sessions),
            "family_share": family_share(sessions),
        },
    }
    json.dump(out, sys.stdout, indent=1)
    print()


if __name__ == "__main__":
    main()
