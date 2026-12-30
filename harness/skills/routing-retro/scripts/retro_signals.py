#!/usr/bin/env python3
"""Canaries, the apex revisit callout, time-to-signal and did-it-help.

Split out of aggregate_outcomes.py, which stood at 1026 lines against a 500-line
house limit. Everything here answers a question ABOUT the aggregated cells
rather than producing them: which experiments are ready to adopt, when a cell
could next fire, and whether a past adoption actually helped.

Canaries are keyed by proposal_id and NEVER inferred from the cell shape — an
inferred key silently merges two experiments that happened to share a cell.
"""
import json
import math
import os
from collections import Counter, defaultdict
from datetime import timedelta
from pathlib import Path

from retro_cohorts import _already_adopted, _as_epoch, _parse_ts, _stats, _touches_fable
from retro_common import (
    ADOPTION_ATTEMPTS_PER_SUCCESS_MAX, ADOPTION_MIN_N, ADOPTION_PASS_MIN,
    APEX_REVIEWED_THROUGH, APEX_REVISIT_THRESHOLD, EVCC_CLASS_SUBSET_DELTA_MIN,
    EVCC_CLASS_SUBSET_MIN_N, EVCC_COST_BASIS, EVCC_COST_RATIO_MAX,
    EVCC_MIN_SHARED_PRICED_N, EVCC_PASS_DELTA_MIN, EVCC_POPULATION,
    EXCLUDED_TERMINAL_RESULTS, MIN_N_DOWNGRADE_OPEN, MIN_N_UPGRADE,
    PROPOSAL_ELIGIBLE_RESULTS, SMOKE_N, default_adoptions_path, stamp_path,
)

# --------------------------------------------------------------------------
# Canaries — experimental cohorts, keyed by proposal_id (never inferred from
# class defaults).
# --------------------------------------------------------------------------
def _effort_unbound(cohort):
    """A Claude cohort whose attempt 1 did not run through a tier agent never ran at the
    effort under test — a definition-less subagent inherits the orchestrator's session
    effort. Codex is exempt: that lane binds effort through `-c model_reasoning_effort=`
    and records `prompt_directive_advisory` on every row by design."""
    a1 = cohort["attempt1"]
    return a1.get("backend") == "claude" and a1.get("effort_mechanism") != "tier_agent"


# The build canaries' declared cells. plan-builder writes the tag from this file, but a
# plan that pins another model keeps the tag too (2026-10-18: example-site a plan session/a plan session pinned
# Opus/high under sonnet-low-agentic-20261010 — 14 Opus/Fable rows counted as Sonnet).
BUILD_CANARIES = Path(__file__).resolve().parents[2] / "plan-builder" / "references" / "build-canaries.json"


def declared_cells(path=None):
    """{proposal_id: (model, reasoning)} from the build-canary config; {} if unreadable.
    A canary not listed there (an older hand-authored one) gets no cell check."""
    try:
        cfg = json.loads(Path(path or BUILD_CANARIES).read_text())
        return {c["proposal_id"]: (c["model"].lower(), c["reasoning"]) for c in cfg["canaries"]}
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return {}


def _off_cell(cohort, cell):
    """A cohort authored at another cell than the canary's never ran the cell under test."""
    a1 = cohort["attempt1"]
    return cell is not None and ((a1.get("model_authored") or "").lower(),
                                 a1.get("reasoning_authored")) != cell


def aggregate_canaries(experimental_cohorts, adoptions, cells=None):
    cells = declared_cells() if cells is None else cells
    by_pid = defaultdict(list)
    for c in experimental_cohorts:
        pid = ((c["attempt1"].get("routing_experiment") or {}).get("proposal_id"))
        if pid:
            by_pid[pid].append(c)

    out = []
    for pid, cohorts in by_pid.items():
        cohorts_sorted = sorted(cohorts, key=lambda c: c["terminal"].get("ts") or "")
        # v25: 4abfa765d726 counted five opus@low cohorts that all ran at the
        # orchestrator's effort. An unbound cohort is no evidence either way, so it
        # leaves the smoke batch and every statistic and is counted once, by name.
        a1 = cohorts_sorted[0]["attempt1"]
        off_cell = [c for c in cohorts_sorted if _off_cell(c, cells.get(pid))]
        cohorts_sorted = [c for c in cohorts_sorted if not _off_cell(c, cells.get(pid))]
        unbound = [c for c in cohorts_sorted if _effort_unbound(c)]
        bound = [c for c in cohorts_sorted if not _effort_unbound(c)]
        eligible = [c for c in bound if c["terminal"].get("result") in PROPOSAL_ELIGIBLE_RESULTS]
        excluded = Counter(c["terminal"].get("result") for c in bound
                            if c["terminal"].get("result") in EXCLUDED_TERMINAL_RESULTS)
        if unbound:
            excluded["effort_unbound"] = len(unbound)
        if off_cell:
            excluded["cell_not_canary"] = len(off_cell)
        stats = _stats(eligible)
        # [HARDENED finding 1] Draw smoke batch from gate-checked `eligible`
        # cohorts only: blocked/done_unverified/wontfix never flip smoke-failed.
        first_batch = eligible[:SMOKE_N]
        # [S06 finding 2] Any failure in the smoke batch aborts immediately
        # rather than waiting for SMOKE_N cohorts to accumulate.
        smoke_failed = any(c["terminal"].get("result") != "passed" for c in first_batch)
        n = stats["n"]
        adoption_ready = (
            not smoke_failed and n >= ADOPTION_MIN_N
            and (stats["first_attempt_pass_rate"] or 0) >= ADOPTION_PASS_MIN
            and stats["attempts_per_success"] is not None
            and stats["attempts_per_success"] <= ADOPTION_ATTEMPTS_PER_SUCCESS_MAX
        )
        if smoke_failed:
            stage = "smoke-failed"
        elif n < SMOKE_N:
            stage = "smoke-in-progress"
        elif n < ADOPTION_MIN_N:
            stage = "smoke-passed-awaiting-adoption-evidence"
        elif adoption_ready:
            stage = "adoption-ready"
        else:
            stage = "adoption-evidence-insufficient"

        cell = cells.get(pid) or (a1.get("model_authored"), a1.get("reasoning_authored"))
        out.append({
            "proposal_id": pid,
            "class": a1.get("task_class"),
            "kind": (a1.get("routing_experiment") or {}).get("kind"),
            "cell": f"{cell[0]}@{cell[1]}",
            "backend": a1.get("backend"),
            "stage": stage,
            "smoke_failed": smoke_failed,
            "adoption_ready": adoption_ready,
            "stats": stats,
            "excluded": dict(excluded),
            "adopted": _already_adopted(pid, adoptions),
            "apply_path": "/routing-update",
        })
    return out


# --------------------------------------------------------------------------
# Apex revisit callout (SSOT-01 trigger — ESC-01's fable escalation apex).
# --------------------------------------------------------------------------
def apex_revisit(complete_cohorts):
    # Only fable cohorts that ran AFTER the last review count (int() tolerates a quoted version).
    def _after_review(r):
        try:
            return int(str(r.get("ssot_version_ran") or 0).lstrip("v")) > APEX_REVIEWED_THROUGH
        except ValueError:
            return False
    count = sum(1 for c in complete_cohorts
                if any(_touches_fable(r) and _after_review(r) for r in c["records"]))
    fires = count >= APEX_REVISIT_THRESHOLD
    return {
        "cumulative_fable_escalation_cohorts": count,
        "callout": fires,
        "message": ("apex revisit due — review whether the fable climbs converted (ssot-01 trigger)"
                    if fires else None),
    }


# --------------------------------------------------------------------------
# Time-to-signal — projects when each threshold class could next fire, so an
# empty proposals[] reads as healthy patience rather than a dead loop.
# --------------------------------------------------------------------------
def _cadence_per_month(ts_list):
    ts = sorted(t for t in (_parse_ts(t) for t in ts_list) if t is not None)
    if len(ts) < 2:
        return None
    span_days = max((ts[-1] - ts[0]).total_seconds() / 86400, 1.0)
    return round(len(ts) / (span_days / 30.44), 3)


def _project(n, min_n, cadence, now):
    if n >= min_n:
        return {"status": "threshold_reachable_now", "message": "sample-size floor already met"}
    if not cadence:
        return {"status": "no_data", "message": "insufficient history to estimate cadence (need >= 2 resolved cohorts)"}
    months = (min_n - n) / cadence
    fire_date = (now + timedelta(days=months * 30.44)).date().isoformat()
    return {
        "status": "silence_expected", "months": round(months, 1), "earliest_fire_date": fire_date,
        "message": f"silence expected until ~{round(months, 1)} months (earliest {fire_date}) "
                   f"at current cadence ({cadence}/mo)",
    }


def time_to_signal(class_defaults, provider, cells_by_key, now):
    backend = "claude" if provider == "anthropic" else "codex"
    out = []
    for task_class, cell in sorted(class_defaults.items()):
        key = (task_class, cell["model"], cell["reasoning"], backend)
        agg = cells_by_key.get(key)
        # [S06 finding 3 + round-3 finding 2] Gate both N and cadence on the
        # attested/default-current-epoch pool (not facts.n, which includes
        # pinned_override/prior-epoch cohorts that never feed a proposal).
        n = agg["attested_pool_n"] if agg else 0
        cadence = _cadence_per_month(agg["attested_pool_ts"]) if agg else None
        out.append({
            "class": task_class,
            "cell": f"{cell['model']}@{cell['reasoning'] or 'unset'}",
            "current_n": n,
            "cadence_per_month": cadence,
            "upgrade_projection": _project(n, MIN_N_UPGRADE, cadence, now),
            "downgrade_open_projection": _project(n, MIN_N_DOWNGRADE_OPEN, cadence, now),
        })
    return out


DID_IT_HELP_MIN_N = 6  # matches MIN_N_UPGRADE — the same statistical floor this
                        # module already treats as "enough to trust a rate"
DROP_Z = 1.645  # one-sided 95%: a cheaper switch "dropped" only past this
HELD_MARGIN = 0.10  # "held" needs the 95% upper bound of the drop below 10 points;
                    # owner-ratified 2026-11-19 ("let's follow your pick": keep 10 points)

_MODEL_RANK = {"haiku": 0, "sonnet": 1, "opus": 2, "fable": 3}
_EFFORT_RANK = {"low": 0, "medium": 1, "high": 2, "xhigh": 3, "max": 4}


def _rung_rank(rung):
    """`opus@high` -> (2, 2); None for a rung outside the Anthropic ladder."""
    model, _, effort = str(rung or "").partition("@")
    if model not in _MODEL_RANK or effort not in _EFFORT_RANK:
        return None
    return _MODEL_RANK[model], _EFFORT_RANK[effort]


def _is_cheaper_switch(old_rung, new_rung):
    old, new = _rung_rank(old_rung), _rung_rank(new_rung)
    return old is not None and new is not None and new < old


def _dropped(before, after):
    """True only when the after pass rate is significantly LOWER (pooled z-test)."""
    n1, n2 = before["n"], after["n"]
    p1 = before["first_attempt_pass_rate"] or 0.0
    p2 = after["first_attempt_pass_rate"] or 0.0
    pooled = (p1 * n1 + p2 * n2) / (n1 + n2)
    se = (pooled * (1 - pooled) * (1 / n1 + 1 / n2)) ** 0.5
    return se > 0 and (p1 - p2) / se > DROP_Z


def _held(before, after):
    """True only when the drop is PROVABLY small: the one-sided 95% upper bound of
    (before - after) is below HELD_MARGIN. A small sample cannot prove that, so
    6-vs-6 with 100% -> 67% reads "unclear", never a green "held"."""
    n1, n2 = before["n"], after["n"]
    p1 = before["first_attempt_pass_rate"] or 0.0
    p2 = after["first_attempt_pass_rate"] or 0.0
    se = (p1 * (1 - p1) / n1 + p2 * (1 - p2) / n2) ** 0.5
    return (p1 - p2) + DROP_Z * se < HELD_MARGIN


def did_it_help(non_experimental_cohorts, adoptions):
    """For every ADOPT action in `adoptions` (one row per proposal_id — the dict
    a `read_adoptions()`-shaped mapping already keeps only the LATEST record per
    id, so a rollback naturally supersedes its own prior adopt), compare the
    affected class's VERIFIED (gate-checked passed/exhausted) cohorts BY
    `ssot_version_ran` — before vs after the SSOT version THAT adoption produced.

    Never by calendar date [HARDENED:codex-verify-r3 — a source adoption is not
    live in the ledger until `gearbox deploy` ships it; grouping by wall-clock
    date would let pre-deploy outcomes (still running the OLD routing) leak into
    the "after" cohort just because they happened to run late]. Canary-tagged
    (experimental) cohorts are excluded here — they are already reported
    per-proposal_id in `canaries[]`; this comparison is the class-wide DEFAULT
    population before/after the adopted change. Always reports N on both sides;
    below `DID_IT_HELP_MIN_N` on either side reports "underpowered" rather than
    a verdict — a comparison that can't support a claim must say so, not guess.
    """
    by_class = defaultdict(list)
    for c in non_experimental_cohorts:
        if c["terminal"].get("result") in PROPOSAL_ELIGIBLE_RESULTS:
            by_class[c["attempt1"].get("task_class")].append(c)

    out = []
    for pid, rec in sorted(adoptions.items()):
        if not _already_adopted(pid, adoptions) or str(rec.get("action") or "").strip().lower() != "adopt":
            continue  # reverted/rolled-back/rejected records are not active adoptions
        task_class = rec.get("class")
        boundary = _as_epoch(rec.get("ssot_version"))
        if task_class is None or boundary is None:
            continue  # unusable adoption record -- skip IT, never the whole run
        pool = by_class.get(task_class, [])
        # Absent/null ssot_version_ran is UNKNOWN, not 0: exclude from BOTH
        # before/after buckets so reported Ns stay honest.
        placed = [(c, _as_epoch(c["attempt1"].get("ssot_version_ran"))) for c in pool]
        before = [c for c, v in placed if v is not None and v < boundary]
        after = [c for c, v in placed if v is not None and v >= boundary]
        before_stats, after_stats = _stats(before), _stats(after)
        underpowered = before_stats["n"] < DID_IT_HELP_MIN_N or after_stats["n"] < DID_IT_HELP_MIN_N
        if underpowered:
            verdict = "underpowered"
        elif _is_cheaper_switch(rec.get("old_rung"), rec.get("new_rung")):
            # a cheaper switch only has to keep quality: "no_improvement" read as failure
            b_rate = before_stats["first_attempt_pass_rate"] or 0.0
            a_rate = after_stats["first_attempt_pass_rate"] or 0.0
            verdict = ("dropped" if _dropped(before_stats, after_stats)
                       else "helped" if a_rate > b_rate
                       else "held" if _held(before_stats, after_stats) else "unclear")
        else:
            b_rate = before_stats["first_attempt_pass_rate"] or 0.0
            a_rate = after_stats["first_attempt_pass_rate"] or 0.0
            verdict = "helped" if a_rate > b_rate else "no_improvement"
        out.append({
            "proposal_id": pid, "class": task_class,
            "old_rung": rec.get("old_rung"), "new_rung": rec.get("new_rung"),
            "ssot_version": boundary, "date": rec.get("date"),
            "before": before_stats, "after": after_stats, "verdict": verdict,
        })
    return out


# --------------------------------------------------------------------------
# Adoption registry (read-only, best-effort — another component wires the writer)
# --------------------------------------------------------------------------
def read_adoptions(path=None):
    path = Path(path) if path else default_adoptions_path()
    ids = {}
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return ids
    for ln in text.split("\n"):
        ln = ln.strip()
        if not ln:
            continue
        try:
            rec = json.loads(ln)
        except ValueError:
            continue
        pid = rec.get("proposal_id") if isinstance(rec, dict) else None
        if isinstance(pid, str) and pid.strip():
            ids[pid] = rec
    return ids


# --------------------------------------------------------------------------
# .last-aggregated stamp
# --------------------------------------------------------------------------
def write_stamp(ledger_path, boundary, total_lines, now):
    """Schema matches the placeholder `evals/routing/.last-aggregated` stub
    committed alongside the ledger writer itself (TEL-01, b5d2dc2):
    `{"offset": 0, "size": 0, "mtime": 0, "mean_record_size": 0}` — same keys,
    filled in for real, plus `stamped_at` (additive, nothing reads it yet)."""
    mean = round(boundary / total_lines, 1) if total_lines else 0
    try:
        mtime = os.path.getmtime(ledger_path)
    except OSError:
        mtime = None
    try:
        stamp_path(ledger_path).write_text(json.dumps({
            "offset": boundary, "size": boundary, "mtime": mtime,
            "mean_record_size": mean, "stamped_at": now.isoformat(),
        }, indent=1) + "\n")
    except OSError:
        # [S06 finding 6] the ledger's parent directory not existing yet is
        # handled everywhere else in this module by degrading to a valid
        # empty result (snapshot_boundary/read_prefix both return 0/"" on a
        # missing path) — writing the stamp should degrade the same way
        # instead of raising an uncaught FileNotFoundError and killing the
        # whole run over a housekeeping side effect.
        pass


# --------------------------------------------------------------------------
# EVCC scorecard [CANARY-CANDIDATE] screening (core36_all + class_subset)
# --------------------------------------------------------------------------
def _is_num(val):
    return isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(val)


def _class_subset_ok(cs, task_class):
    if not isinstance(cs, dict) or cs.get("task_class") != task_class:
        return False
    n = cs.get("shared_priced_n")
    if not isinstance(n, int) or isinstance(n, bool) or n < max(1, EVCC_CLASS_SUBSET_MIN_N):
        return False
    inc_p, ch_p = cs.get("incumbent_pass_rate"), cs.get("challenger_pass_rate")
    return _is_num(inc_p) and _is_num(ch_p) and ch_p >= inc_p + EVCC_CLASS_SUBSET_DELTA_MIN - 1e-9


def _valid_ladder(entry):
    lid, rungs = entry.get("ladder_id"), entry.get("rungs")
    return (
        isinstance(lid, str) and bool(lid.strip())
        and isinstance(rungs, list) and bool(rungs)
        and all(isinstance(r, str) and bool(r.strip()) for r in rungs)
    )


def _evcc_candidate(task_class, entry):
    if not isinstance(entry, dict) or entry.get("unresolved_rungs") != [] or not _valid_ladder(entry):
        return None
    rungs = list(entry["rungs"])
    vi = entry.get("vs_incumbent")
    if not isinstance(vi, dict) or vi.get("population") != EVCC_POPULATION or vi.get("cost_basis") != EVCC_COST_BASIS:
        return None
    shared_n, inc_c, ch_c, inc_p, ch_p = (
        vi.get("shared_priced_n"), vi.get("incumbent_evcc_usd"), vi.get("challenger_evcc_usd"),
        vi.get("incumbent_pass_rate"), vi.get("challenger_pass_rate"),
    )
    if (not isinstance(shared_n, int) or isinstance(shared_n, bool)
            or not all(_is_num(x) for x in (inc_c, ch_c, inc_p, ch_p))):
        return None
    if shared_n < EVCC_MIN_SHARED_PRICED_N or inc_c <= 0 or ch_c < 0:
        return None
    if ch_c > EVCC_COST_RATIO_MAX * inc_c + 1e-9 or ch_p < inc_p + EVCC_PASS_DELTA_MIN - 1e-9:
        return None
    if not _class_subset_ok(vi.get("class_subset"), task_class):
        return None
    return {
        "tag": "[CANARY-CANDIDATE]", "task_class": task_class,
        "ladder_id": entry["ladder_id"].strip(), "provider": entry.get("provider"),
        "rungs": rungs, "population": vi["population"],
        "incumbent_id": vi.get("incumbent_id"), "cost_basis": vi["cost_basis"],
        "shared_priced_n": shared_n, "incumbent_evcc_usd": inc_c, "challenger_evcc_usd": ch_c,
        "evcc_ratio": round(ch_c / inc_c, 4), "incumbent_pass_rate": inc_p,
        "challenger_pass_rate": ch_p, "pass_rate_delta": round(ch_p - inc_p, 4),
        "pass_rate_delta_ci95": vi.get("pass_rate_delta_ci95"), "mde_pp": vi.get("mde_pp"),
        "point_delta_screen": EVCC_PASS_DELTA_MIN, "class_subset": vi.get("class_subset"),
        "screening_note": "directional canary screen (not statistical equivalence)",
        "apply_path": "/routing-update",
    }


def evcc_canary_candidates(scorecard):
    if not isinstance(scorecard, dict):
        return []
    evcc_by_class = scorecard.get("evcc_by_class")
    if not isinstance(evcc_by_class, dict):
        return []
    out = []
    for task_class, block in sorted(evcc_by_class.items(), key=lambda kv: str(kv[0])):
        if not isinstance(task_class, str) or not isinstance(block, dict):
            continue
        entries = block.get("entries")
        if not isinstance(entries, list):
            continue
        for entry in entries:
            cand = _evcc_candidate(task_class, entry)
            if cand is not None:
                out.append(cand)
    return out


# --------------------------------------------------------------------------
# Markdown proposal block
# --------------------------------------------------------------------------
def _render_evcc_card(ev):
    rungs = " -> ".join(str(r) for r in ev["rungs"])
    ci = ev.get("pass_rate_delta_ci95")
    ci_s = (
        f"[{ci[0]:+.4f}, {ci[1]:+.4f}]"
        if isinstance(ci, (list, tuple)) and len(ci) == 2 and _is_num(ci[0]) and _is_num(ci[1])
        else str(ci)
    )
    mde_s = f"{ev['mde_pp']} pp" if ev.get("mde_pp") is not None else "n/a"
    cs = ev.get("class_subset") or {}
    return [
        f"## [CANARY-CANDIDATE] — {ev['task_class']} — `{ev['ladder_id']}` ({ev['provider']}: {rungs})",
        f"- population={ev['population']}, cost_basis={ev['cost_basis']}, shared_priced_n={ev['shared_priced_n']}, EVCC=${ev['challenger_evcc_usd']:.4f} vs `{ev['incumbent_id']}` ${ev['incumbent_evcc_usd']:.4f} ({ev['evcc_ratio']:.1%})",
        f"- pass_rate={ev['challenger_pass_rate']:.4f} vs {ev['incumbent_pass_rate']:.4f} (delta={ev['pass_rate_delta']:+.4f}, point-delta screen >= {EVCC_PASS_DELTA_MIN:.2f}, CI95={ci_s}, MDE={mde_s}) — {ev['screening_note']}",
        f"- class_subset ({cs.get('task_class', ev['task_class'])}): shared_priced_n={cs.get('shared_priced_n')}, pass_rate={cs.get('challenger_pass_rate')} vs {cs.get('incumbent_pass_rate')}",
        "",
    ]


def format_proposal_evidence(p):
    st = p.get("attested_stats") if isinstance(p.get("attested_stats"), dict) else {}
    aps, cps = st.get("attempts_per_success"), st.get("cost_per_success")
    pc, st_n, ps = st.get("priced_cohorts"), st.get("n"), st.get("priced_share")
    cov_ok = all(isinstance(x, int) and not isinstance(x, bool) for x in (pc, st_n)) and _is_num(ps)
    warn = ", low_cost_coverage" if st.get("low_cost_coverage") is True else ""
    cov_s = f"{pc}/{st_n} priced (priced_share={ps}{warn})" if cov_ok else "unavailable"
    ign = p.get("first_attempt_pass_rate_ignoring_review")
    ign = st.get("first_attempt_pass_rate_ignoring_review") if ign is None else ign
    return (f"N={p.get('n')}, first-attempt pass={p.get('first_attempt_pass_rate')} "
            f"(ignoring review-only reworks: {'unavailable' if ign is None else ign}), "
            f"escalation={p.get('escalation_rate')}, attempts/success={aps if _is_num(aps) else 'unavailable'}, "
            f"cost/success={f'${cps}' if _is_num(cps) else 'unavailable'}, coverage={cov_s}")


def render_markdown(cell_entries, canaries, apex, epoch, evcc_canaries=()):
    lines = ["# Routing outcome proposals", "", f"SSOT epoch v{epoch}. **Apply path: `/routing-update` only** — this script never edits model-routing.yaml.", ""]
    fired = [c for c in cell_entries if c.get("proposal")]
    canary_calls = [c for c in canaries if c["stage"] in ("adoption-ready", "smoke-failed")]
    if not fired and not canary_calls and not apex.get("callout") and not evcc_canaries:
        lines.extend(["No proposals this run — every cell is either below its minimum sample size or within the healthy range. See `time_to_signal` for when that could next change.", ""])
    for c in fired:
        p = c["proposal"]
        lines.extend([
            f"## {p['kind'].upper()} — {p['class']} ({p['current_cell']}) — proposal_id `{p['proposal_id']}`",
            f"- {format_proposal_evidence(p)}",
            f"- {p['recommendation']}", "",
        ])
    for cn in canary_calls:
        st = cn["stats"]
        lines.extend([
            f"## CANARY {cn['stage'].upper()} — {cn['class']} ({cn['cell']}) — proposal_id `{cn['proposal_id']}`",
            f"- N={st['n']}, pass={st['first_attempt_pass_rate']}, attempts/success={st['attempts_per_success']}", "",
        ])
    for ev in evcc_canaries or ():
        lines.extend(_render_evcc_card(ev))
    if apex.get("callout"):
        lines.extend([f"## APEX REVISIT DUE — {apex['message']}", ""])
    return "\n".join(lines)
