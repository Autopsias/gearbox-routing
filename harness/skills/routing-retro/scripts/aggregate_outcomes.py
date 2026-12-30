#!/usr/bin/env python3
"""aggregate_outcomes.py — turns evals/routing/outcomes.ndjson into per-cell facts
and threshold-gated upgrade/downgrade PROPOSALS for /routing-update. Never edits
model-routing.yaml — it proposes, the operator applies via /routing-update.

stdlib-only (json + collections) — DuckDB was considered and rejected for ~30
lines of counting, matching the house rule in retro_scan.py/resolve_route.py.

TWO-LAYER MODEL. Raw ledger lines are ATTEMPT records (one per verify/rework
resolution). They are grouped into SESSION COHORTS keyed by
``(project, plan, session, generation)`` — attempt numbering restarts on a
redispatch, so ``generation`` is load-bearing: without it two separate
executions merge into one corrupted cohort. Each COMPLETE cohort (attempt
numbers form the contiguous sequence 1..max, no gaps) yields ONE terminal
outcome, attributed to the session's AUTHORED cell (task_class, model_authored,
reasoning_authored, backend) as read off its ATTEMPT-1 record. A cohort missing
attempt 1 or with a gap is INCOMPLETE — reported separately, never in any
denominator (the ledger was disabled or redirected mid-session). A complete
cohort whose last record is still "rework" is OPEN — still in flight, also
excluded everywhere.

RESULT VOCABULARY (mirrors skills/plan-execute/scripts/outcomes.py::RESULTS —
duplicated here as a small frozen set rather than cross-skill-imported, since
routing-retro and plan-execute are independent skills):
  passed | rework | exhausted | blocked | done_unverified | wontfix
"passed"/"exhausted" are the only two GATE-CHECKED outcomes (the verify loop
actually ran to a real success-or-failure) — these are the only results that
enter any proposal or facts denominator. "blocked" (administrative),
"done_unverified" (no verify gate configured — ungated work can't be
quality-judged) and "wontfix" (retired) are reported separately and NEVER
enter a rate calculation at any level, per the plan's explicit carve-out.

ATTESTATION. A cohort counts toward a cell's PROPOSAL pool only when its
ATTEMPT-1 record's model_ran_source == "attested" (an unattested model_ran
cannot support a model-SPECIFIC proposal). A cell whose attested share among
its candidate pool falls below half reports "attribution-limited" instead of
a proposal — see _cell_proposal.

PROVENANCE + EPOCH. Proposals draw ONLY on default_resolved cohorts (per
attempt-1's `routing_provenance`) whose `ssot_version_ran` falls in the SSOT's
value-identical range `value_epoch..version` (`--ssot`, default the live file;
an SSOT without `value_epoch:` keeps the old exact-match rule) — pinned_override and
prior-epoch cohorts are FACTS-ONLY, never proposal input. ONE exception:
downgrade proposals are OPENED from default_resolved cohorts, but CLOSED
(stage-2 adoption evidence) by experimental cohorts carrying that proposal's
proposal_id — the one place experimental data feeds a decision. Experimental
cohorts never enter the normal per-cell facts/proposal pools; they aggregate
separately, keyed by routing_experiment.proposal_id (see aggregate_canaries).

DOWNGRADE-OPEN THRESHOLD — A DELIBERATE, UNDOCUMENTED-IN-SPEC CALL: the plan
text gives an explicit numeric UPGRADE trigger (N>=6, pass<0.60 or
escalation>=0.50) and an explicit stage-2 ADOPTION gate (N>=10, pass>=0.90,
attempts-per-success<=1.1), but never states what makes the aggregator open a
downgrade SMOKE recommendation in the first place. This script uses a
symmetric, conservative bar — N>=6, first-attempt pass>=0.90, escalation==0 at
the CURRENT default cell — on the reasoning that a cell already clearing (or
near) the eventual adoption bar AT ITS OWN rung is the honest signal that it
may be over-modeled. Flagged for operator confirmation; see DOWNGRADE_OPEN_*
below and the closeout notes.

MALFORMED-LINE BOUND: >2% of scanned lines OR >=3 malformed lines FAILS the
run outright (exit nonzero, `"proposals": []`, prior `.last-aggregated` stamp
left untouched) — a ledger this corrupted cannot support routing statistics.
ONE NARROW CARVE-OUT [HARDENED finding 5]: a ledger under ~50 lines fails the
2% ratio bound on a SINGLE bad line (1/6 = 16.7%), but the live writer leaves
exactly that shape after a crash mid-append — one torn line at the very END
of the file. That specific case (malformed count == 1 AND it is the LAST
physical line) is tolerated regardless of ratio; a malformed line anywhere
else, or a second one, is still subject to the ordinary bound.

SNAPSHOT DISCIPLINE: the ledger's byte length is captured ONCE at the top of
the run; only that exact prefix is ever parsed, and `.last-aggregated` is
stamped with THAT boundary — never the file's live end-of-file size — and only
after a successful parse AND successful output. A record appended
concurrently between snapshot and stamp is therefore never marked "analyzed"
without having been read (see test_concurrent_append_is_excluded_from_boundary
in the test file); a malformed-run failure leaves the prior stamp untouched
(test_malformed_abort_leaves_stamp_untouched).

Usage:
  aggregate_outcomes.py [LEDGER_PATH] [--since YYYY-MM-DD] [--last N] [--ssot PATH]
                        [--scorecard PATH] [--bundle PATH] [--bundle-pin PATH]
                        [--as-of ISO8601] [--max-age-days N] [--dry-run]
                        [--reject PROPOSAL_ID --reason TEXT]
"""

import argparse
import json
import math
import re
import sys
from collections import defaultdict
from datetime import UTC, datetime
from pathlib import Path

try:
    import yaml
except ImportError:  # pragma: no cover - stdlib fallback if PyYAML absent
    yaml = None  # type: ignore[assignment]

sys.path.insert(0, str(Path(__file__).resolve().parent))

from modeval_bundle import BundleValidationError, default_pin_path, parse_as_of, reject_pin, resolve_scorecard_input
from retro_cohorts import (
    aggregate_cell, build_cohorts, cell_key, cell_proposal, cost_cells, dedup_records,
    filter_cohorts_since_last, is_experimental, parse_lines, read_prefix,
    snapshot_boundary,
)
from retro_common import (
    COST_PER_SUCCESS_CAVEAT, MALFORMED_MAX_LINES, MALFORMED_MAX_RATIO,
    _import_resolver, _norm_reasoning, default_ledger_path, default_ssot_path,
)
from retro_signals import (
    aggregate_canaries, apex_revisit, did_it_help, evcc_canary_candidates,
    read_adoptions, render_markdown, time_to_signal, write_stamp,
)

# --------------------------------------------------------------------------
# SSOT reads — class defaults + prices, live, never hardcoded.
# --------------------------------------------------------------------------
def ssot_version(ssot_text):
    m = re.search(r"^version:\s*(\d+)", ssot_text, re.M)
    return int(m.group(1)) if m else None


def ssot_value_epoch(ssot_text):
    """SSOT version at which routing-affecting values last changed (absent -> exact match)."""
    m = re.search(r"^value_epoch:\s*(\d+)", ssot_text, re.M)
    return int(m.group(1)) if m else None


def active_provider(ssot_text):
    m = re.search(r"^active_provider:\s*([\w-]+)", ssot_text, re.M)
    return m.group(1) if m else "anthropic"


_BACKEND_PROVIDER = {"claude": "anthropic", "codex": "openai"}


def class_defaults_from_ssot(ssot_path, provider):
    """{task_class: {"model": ..., "reasoning": ...}} — the CURRENT default cell
    for every class this SSOT declares, resolved live via resolve_route (never a
    hardcoded class list)."""
    rr = _import_resolver()
    task_classes, _profile = rr._load(str(ssot_path), provider)  # noqa: SLF001
    out = {}
    for tc in task_classes:
        baseline = rr.resolve(tc, provider, ssot_path=str(ssot_path))
        if isinstance(baseline, dict):
            out[tc] = {"model": baseline.get("model_id"),
                       "reasoning": _norm_reasoning(baseline.get("native_effort"))}
    return out


def class_defaults_by_backend(ssot_path):
    """{backend: {task_class: {"model", "reasoning"}}} resolved per backend
    ('claude' -> 'anthropic', 'codex' -> 'openai'). Absent providers yield {}."""
    rr = _import_resolver()
    out = {}
    for backend, prov in _BACKEND_PROVIDER.items():
        try:
            out[backend] = class_defaults_from_ssot(ssot_path, prov)
        except rr.RouteResolverError:
            out[backend] = {}
    return out


def _is_nonneg_num(val):
    return isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(val) and val >= 0


_YAML_KEY_RE = re.compile(r"""^(\s+)(?:"([^"]+)"|'([^']+)'|([\w./-]+))\s*:\s*(.*)$""")


def _add_rate(rates, key, raw):
    try:
        val = float(raw.split("#", 1)[0].strip())
    except ValueError:
        return
    if key in ("in", "out") and _is_nonneg_num(val):
        rates[key] = val


def _parse_flow_rates(body):
    rates = {}
    for item in body.split(","):
        k, sep, v = item.partition(":")
        if sep:
            _add_rate(rates, k.strip().strip("\"'"), v)
    return (rates["in"], rates["out"]) if len(rates) == 2 else None


def _prices_from_yaml_fallback(text):
    m_start = re.search(r"^prices:\s*(?:#.*)?$", text, re.M)
    if not m_start:
        return {}
    rest = text[m_start.end():]
    m_end = re.search(r"^[^\s#]", rest, re.M)
    prices, cur_key, cur_indent, cur_rates = {}, None, -1, {}
    for line in (rest[:m_end.start()] if m_end else rest).splitlines():
        mo = _YAML_KEY_RE.match(line)
        if not mo:
            continue
        indent, key, val = len(mo.group(1)), mo.group(2) or mo.group(3) or mo.group(4), mo.group(5).strip()
        if cur_key is not None and indent > cur_indent:
            _add_rate(cur_rates, key, val)
            continue
        if cur_key is not None and len(cur_rates) == 2:
            prices[cur_key] = (cur_rates["in"], cur_rates["out"])
        cur_key, cur_indent, cur_rates = None, -1, {}
        if val.startswith("{") and "}" in val:
            parsed = _parse_flow_rates(val[1:val.index("}")])
            if parsed is not None:
                prices[key] = parsed
        elif not val or val.startswith("#"):
            cur_key, cur_indent = key, indent
    if cur_key is not None and len(cur_rates) == 2:
        prices[cur_key] = (cur_rates["in"], cur_rates["out"])
    return prices


def prices_from_ssot(ssot_path):
    """{model_key: (in_rate, out_rate)} from the SSOT `prices:` mapping, $/MTok.
    Uses yaml.safe_load so flow mappings, block mappings, quoted keys, comments,
    and any key order are handled by construction."""
    try:
        text = Path(ssot_path).read_text(encoding="utf-8")
    except OSError:
        return {}
    if yaml is None:
        return _prices_from_yaml_fallback(text)
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError:
        return {}
    raw = data.get("prices") if isinstance(data, dict) else None
    if not isinstance(raw, dict):
        return {}
    prices = {}
    for key, row in raw.items():
        if isinstance(row, dict) and _is_nonneg_num(row.get("in")) and _is_nonneg_num(row.get("out")):
            prices[str(key)] = (float(row["in"]), float(row["out"]))
    return prices


# --------------------------------------------------------------------------
def _fail(reason, malformed, total_lines, boundary, conflict=None, bundle_error=None):
    out = {
        "ok": False, "error": reason,
        "ledger": {"snapshot_bytes": boundary, "total_lines": total_lines, "malformed": malformed,
                   "malformed_ratio": round(malformed / total_lines, 4) if total_lines else 0.0},
        "proposals": [], "cells": [], "canaries": [], "evcc_canary_candidates": [],
    }
    if conflict:
        out["conflict"] = conflict
    if bundle_error:
        out["bundle_error"] = bundle_error
    return out


def _read_snapshot(ledger_path):
    """(records, boundary, total_lines, malformed, ratio) or a refusal dict on damaged ledger."""
    boundary = snapshot_boundary(ledger_path)
    text = read_prefix(ledger_path, boundary)
    records, malformed, total_lines, sole_trailing = parse_lines(text)
    ratio = (malformed / total_lines) if total_lines else 0.0
    if not sole_trailing and (malformed >= MALFORMED_MAX_LINES or ratio > MALFORMED_MAX_RATIO):
        return _fail(f"malformed lines {malformed}/{total_lines} ({ratio:.1%}) exceeds the "
                     f"tolerance ({MALFORMED_MAX_LINES} lines / {MALFORMED_MAX_RATIO:.0%})",
                     malformed, total_lines, boundary)

    records, conflict = dedup_records(records)
    if conflict:
        return _fail(f"conflicting duplicate record_id {conflict['record_id']!r} — two DIFFERENT "
                     "records share one id (ledger corruption, not a replay)",
                     malformed, total_lines, boundary, conflict=conflict)
    return records, boundary, total_lines, malformed, ratio


def _report(*, now, epoch, value_floor, provider, boundary, total_lines, malformed,
            ratio, records_in_scope, complete, incomplete, open_cohorts, experimental,
            cell_entries, canaries, evcc_canaries, apex, tts, dih, markdown, ledger_path,
            is_filtered, costs, dry_run=False, modeval_bundle=None):
    """The report dict and a commit callable for the stamp advance (None when filtered/dry_run)."""
    out = {
        "ok": True,
        "dry_run": dry_run,
        "generated_at": now.isoformat(),
        "ssot_version": epoch,
        "value_epoch": value_floor if value_floor is not None else epoch,
        "active_provider": provider,
        "ledger": {"snapshot_bytes": boundary, "total_lines": total_lines, "malformed": malformed,
                   "malformed_ratio": round(ratio, 4), "records_parsed": records_in_scope},
        "cohorts": {"complete": len(complete), "incomplete": len(incomplete),
                    "open": len(open_cohorts), "experimental": len(experimental)},
        "incomplete_cohorts": [
            {"key": list(c["key"]), "attempts": [r.get("attempt") for r in c["records"]]}
            for c in incomplete
        ],
        "cells": cell_entries,
        "canaries": canaries,
        "evcc_canary_candidates": evcc_canaries,
        "apex_revisit": apex,
        "time_to_signal": tts,
        "did_it_help": dih,
        "proposals": (
            [c["proposal"] for c in cell_entries if c["proposal"]]
            # an adopted canary is history, not an option: did_it_help[] reports it
            + [c for c in canaries if c["stage"] == "adoption-ready" and not c["adopted"]]
        ),
        "markdown": markdown,
        "cost_per_success_caveat": COST_PER_SUCCESS_CAVEAT,
        "cost_cells": costs,
    }
    if modeval_bundle is not None:
        out["modeval_bundle"] = modeval_bundle
    commit = None if (is_filtered or dry_run) else (
        lambda: write_stamp(ledger_path, boundary, total_lines, now))
    return out, commit


def run(*args, **kwargs):
    """The report dict; advances the stamp immediately. main() uses run_deferred()
    so the stamp moves only after the JSON is printed."""
    out, commit = run_deferred(*args, **kwargs)
    if commit:
        commit()
    return out


def run_deferred(
    ledger_path, ssot_path, since=None, last=None, now=None,
    adoptions_path=None, scorecard_path=None, *,
    bundle_path=None, pin_path=None, max_age_days=None, dry_run=False,
):
    """(report dict, stamp-commit callable or None)."""
    now = now or datetime.now(UTC)
    ledger_path = Path(ledger_path)
    snap = _read_snapshot(ledger_path)
    if isinstance(snap, dict):        # a refusal, not a snapshot
        return snap, None
    records, boundary, total_lines, malformed, ratio = snap
    try:
        scorecard, bundle_meta = resolve_scorecard_input(
            scorecard_path, bundle_path=bundle_path, pin_path=pin_path,
            now=now, max_age_days=max_age_days,
        )
    except BundleValidationError as exc:
        return _fail(
            f"modeval bundle rejected [{exc.code}]: {exc}", malformed, total_lines,
            boundary, bundle_error={"code": exc.code, "message": str(exc)},
        ), None

    ssot_text = Path(ssot_path).read_text(encoding="utf-8")
    epoch = ssot_version(ssot_text)
    value_floor = ssot_value_epoch(ssot_text)
    provider = active_provider(ssot_text)
    class_defaults = class_defaults_from_ssot(ssot_path, provider)
    defaults_by_backend = class_defaults_by_backend(ssot_path)
    prices = prices_from_ssot(ssot_path)
    adoptions = read_adoptions(adoptions_path or (ledger_path.parent / "adoptions.ndjson"))
    rejected = read_adoptions(ledger_path.parent / "rejections.ndjson")

    complete, incomplete, open_cohorts = build_cohorts(records)
    is_filtered = bool(since or last)
    if is_filtered:
        tagged = ([dict(c, _kind="complete") for c in complete]
                  + [dict(c, _kind="incomplete") for c in incomplete]
                  + [dict(c, _kind="open") for c in open_cohorts])
        tagged = filter_cohorts_since_last(tagged, since, last)
        complete = [c for c in tagged if c["_kind"] == "complete"]
        incomplete = [c for c in tagged if c["_kind"] == "incomplete"]
        open_cohorts = [c for c in tagged if c["_kind"] == "open"]
    records_in_scope = sum(len(c["records"]) for c in complete + incomplete + open_cohorts)

    experimental = [c for c in complete if is_experimental(c)]
    non_experimental = [c for c in complete if not is_experimental(c)]
    open_experimental = [c for c in open_cohorts if is_experimental(c)]
    canaries = aggregate_canaries(experimental, adoptions)
    _finished_pids = {cn["proposal_id"] for cn in canaries if cn["stage"] == "smoke-failed"}
    existing_canary_pids = {
        pid for c in experimental + open_experimental
        if (pid := (c["attempt1"].get("routing_experiment") or {}).get("proposal_id"))
        and pid not in _finished_pids
    }

    cells_by_key = defaultdict(list)
    for c in non_experimental:
        cells_by_key[cell_key(c)].append(c)
    cell_aggs = {key: aggregate_cell(cohorts, epoch, value_floor) for key, cohorts in cells_by_key.items()}

    cell_entries = []
    for key, agg in sorted(cell_aggs.items()):
        proposal, status = cell_proposal(
            key, agg, epoch, existing_canary_pids, _finished_pids, rejected,
            defaults_by_backend=defaults_by_backend, adoptions=adoptions,
        )
        task_class, model, reasoning, backend = key
        cell_entries.append({
            "task_class": task_class, "model_authored": model, "reasoning_authored": reasoning,
            "backend": backend, "facts": agg["facts"], "excluded": agg["excluded"],
            "proposal_pool_n": agg["proposal_pool_n"], "attested_pool_n": agg["attested_pool_n"],
            "attested_share": agg["attested_share"], "status": status, "proposal": ({**proposal, "attested_stats": dict(agg["attested_stats"])} if proposal else None),
            "price_per_mtok": ({"in": prices[model][0], "out": prices[model][1]}
                                if model in prices else None),
        })

    evcc_canaries = evcc_canary_candidates(scorecard)
    apex = apex_revisit(complete)
    tts = time_to_signal(class_defaults, provider, cell_aggs, now)
    dih = did_it_help(non_experimental, adoptions)
    markdown = render_markdown(cell_entries, canaries, apex, epoch, evcc_canaries=evcc_canaries)
    costs = cost_cells([r for c in complete + incomplete + open_cohorts for r in c["records"]])
    return _report(
        now=now, epoch=epoch, value_floor=value_floor, provider=provider,
        boundary=boundary, total_lines=total_lines, malformed=malformed, ratio=ratio,
        records_in_scope=records_in_scope, complete=complete, incomplete=incomplete,
        open_cohorts=open_cohorts, experimental=experimental, cell_entries=cell_entries,
        canaries=canaries, evcc_canaries=evcc_canaries, apex=apex, tts=tts, dih=dih,
        markdown=markdown, ledger_path=ledger_path, is_filtered=is_filtered, costs=costs,
        dry_run=dry_run, modeval_bundle=bundle_meta)


def reject(
    ledger_path, ssot_path, pid, reason, now=None, *,
    scorecard_path=None, bundle_path=None, pin_path=None, max_age_days=None,
):
    """Append an operator rejection of a CURRENT cell proposal to
    rejections.ndjson beside the ledger. Returns the record; raises
    ValueError when aggregation/bundle validation fails or pid is not current."""
    now = now or datetime.now(UTC)
    out, _ = run_deferred(
        ledger_path, ssot_path, now=now, scorecard_path=scorecard_path, bundle_path=bundle_path,
        pin_path=pin_path or reject_pin(default_pin_path(), scorecard_path or bundle_path), max_age_days=max_age_days,
    )
    if not out.get("ok", True):
        raise ValueError(out.get("error") or "aggregation failed")
    prop = next((c["proposal"] for c in out.get("cells", [])
                 if c["proposal"] and c["proposal"]["proposal_id"] == pid), None)
    if prop is None:
        raise ValueError(f"{pid} is not a current cell proposal")
    rec = {"proposal_id": pid, "date": now.date().isoformat(), "kind": prop["kind"],
           "class": prop["class"], "cell": prop["current_cell"], "n_at_rejection": prop["n"],
           "ssot_version": prop["ssot_version"], "reason": reason, "action": "reject"}
    with open(Path(ledger_path).parent / "rejections.ndjson", "a", encoding="utf-8") as f:
        f.write(json.dumps(rec) + "\n")
    return rec


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("ledger", nargs="?", default=None, help="path to outcomes.ndjson (default: evals/routing/outcomes.ndjson)")
    ap.add_argument("--since", default=None, help="only records with ts on/after YYYY-MM-DD")
    ap.add_argument("--last", type=int, default=None, help="keep only the last N cohorts (sessions) by ts")
    ap.add_argument("--ssot", default=None, help="path to model-routing.yaml (default: the live repo file)")
    ap.add_argument("--scorecard", default=None, help="path to EVCC scorecard JSON or pinned modeval bundle")
    ap.add_argument("--bundle", default=None, help="path to pinned modeval bundle directory or bundle-manifest.json")
    ap.add_argument("--bundle-pin", default=None, help="path to independent modeval bundle SHA-256 pin JSON")
    ap.add_argument("--as-of", default=None, help="ISO-8601 UTC clock for dry-run bundle freshness verification (requires --dry-run)")
    ap.add_argument("--max-age-days", type=int, default=None, help="tighten maximum bundle age in days (cannot exceed pinned limit)")
    ap.add_argument("--dry-run", action="store_true", help="evaluate without writing .last-aggregated or any ledger")
    ap.add_argument("--reject", metavar="PROPOSAL_ID", default=None,
                    help="record an operator rejection of this proposal in rejections.ndjson, then exit")
    ap.add_argument("--reason", default="", help="why the operator rejected it (with --reject)")
    args = ap.parse_args()

    ledger_path = Path(args.ledger) if args.ledger else default_ledger_path()
    ssot_path = Path(args.ssot) if args.ssot else default_ssot_path()
    if args.as_of and not args.dry_run:
        sys.exit("refused: --as-of requires --dry-run")
    try:
        as_of = parse_as_of(args.as_of)
    except ValueError as e:
        sys.exit(f"refused: invalid --as-of timestamp: {e}")
    if args.reject:
        if args.dry_run:
            sys.exit("refused: --reject cannot be combined with --dry-run")
        try:
            rec = reject(ledger_path, ssot_path, args.reject, args.reason, scorecard_path=args.scorecard,
                         bundle_path=args.bundle, pin_path=args.bundle_pin, max_age_days=args.max_age_days)
            print(json.dumps(rec))
        except ValueError as e:
            sys.exit(f"refused: {e}")
        return
    out, commit = run_deferred(
        ledger_path, ssot_path, since=args.since, last=args.last, now=as_of,
        scorecard_path=args.scorecard, bundle_path=args.bundle,
        pin_path=args.bundle_pin, max_age_days=args.max_age_days, dry_run=args.dry_run,
    )
    json.dump(out, sys.stdout, indent=1)
    print()
    sys.stdout.flush()
    if commit:
        commit()
    sys.exit(0 if out.get("ok", True) else 1)


if __name__ == "__main__":
    main()
