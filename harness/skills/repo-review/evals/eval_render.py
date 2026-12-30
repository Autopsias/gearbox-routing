#!/usr/bin/env python3
"""eval_render.py — plain-language Markdown and one-page HTML renderers for /repo-review evals.

Stdlib-only. Keeps user benefit separate from plumbing correctness, preserves
unknown costs without coercing them to zero, reports missing real observations
plainly, and presents three decision options with additional reviewers optional.
"""
from __future__ import annotations

import html
from typing import Any, Mapping

DECISION_OPTIONS: tuple[dict[str, str], ...] = (
    {
        "id": "1",
        "title": "Keep extra reviewers optional and run the bounded real trial (Recommended)",
        "tradeoff": "Measures live model gain on consented non-sensitive fixtures under a strict spend cap before changing guidance.",
    },
    {
        "id": "2",
        "title": "Keep single-model review as default and offer extra reviewers on demand",
        "tradeoff": "Adds zero extra cost or wait time unless the user chooses another model at the start of a review.",
    },
    {
        "id": "3",
        "title": "Use the offline self-check as a regression gate only and skip live trials",
        "tradeoff": "Costs zero API spend and guards plumbing correctness, but leaves live multi-model value unmeasured.",
    },
)


def _fmt_pct(value: float | None) -> str:
    if value is None:
        return "n/a"
    return f"{value * 100:.1f}%"


def _fmt_cost(known_usd: float, unknown_reviewers: int, completeness: str) -> str:
    if completeness == "all_unknown":
        return f"unknown ({unknown_reviewers} unpriced)"
    if completeness == "no_completed_reviewers":
        return "n/a (0 completed)"
    if unknown_reviewers > 0:
        return f"${known_usd:.4f} + unknown ({unknown_reviewers} unpriced)"
    return f"${known_usd:.4f}"


def _fmt_cost_delta(delta: float | None) -> str:
    if delta is None:
        return "unknown (unpriced reviewer)"
    return f"{delta:+.4f} USD"


def _fmt_bool(value: bool | None) -> str:
    if value is None:
        return "n/a"
    return "PASS" if value else "FAIL"


def _fmt_plus_int(value: int | None) -> str:
    if value is None:
        return "n/a"
    return f"+{value}"


def _fmt_signed_int(value: int | None) -> str:
    if value is None:
        return "n/a"
    return f"{value:+d}"


def _fmt_signed_seconds(value: float | None) -> str:
    if value is None:
        return "n/a"
    return f"{value:+.3f}s"


def _fmt_count(value: int | None) -> str:
    if value is None:
        return "n/a"
    return str(value)


def _fmt_coverage(num: int, den: int, ratio: float | None) -> str:
    if den <= 0 or ratio is None:
        return "n/a"
    return f"{num}/{den} ({_fmt_pct(ratio)})"


def _fmt_symmetry(value: bool | None) -> str:
    if value is None:
        return "n/a (unmatched)"
    return "identical verified plan changes" if value else "order-dependent differences"


def _render_sensitivity_md(sensitivity: Mapping[str, Any] | None) -> list[str]:
    if not sensitivity:
        return []
    miss = sensitivity["injected_missing_issue"]
    spur = sensitivity["injected_spurious_issue"]
    return [
        "## Sensitivity Self-Check",
        "",
        f"- Overall sensitivity check: **{'PASS' if sensitivity.get('passed') else 'FAIL'}**",
        (
            f"- Injected missing issue (`{miss['removed_finding_id']}` in `{miss['target_case']}`): "
            f"**{'PASS' if miss['passed'] else 'FAIL'}** — verified fixes "
            f"`{miss['baseline_verified_plan_changes']} -> {miss['mutated_verified_plan_changes']}`, "
            f"missed defects `{miss['baseline_missed_defects']} -> {miss['mutated_missed_defects']}`, "
            f"added fixes `{miss['baseline_additional_fixes']} -> {miss['mutated_additional_fixes']}`."
        ),
        (
            f"- Injected spurious issue (`{spur['injected_finding_id']}` in `{spur['target_case']}`): "
            f"**{'PASS' if spur['passed'] else 'FAIL'}** — false alarms "
            f"`{spur['baseline_false_alarms']} -> {spur['mutated_false_alarms']}`, "
            f"clean-control false alarms `{spur['baseline_clean_control_false_alarms']} -> "
            f"{spur['mutated_clean_control_false_alarms']}`, "
            f"precision `{_fmt_pct(spur['baseline_precision'])} -> {_fmt_pct(spur['mutated_precision'])}`."
        ),
        "",
    ]


def render_markdown_report(
    report: Mapping[str, Any],
    *,
    sensitivity: Mapping[str, Any] | None = None,
) -> str:
    """Render a plain-English Markdown summary report."""
    ub = report["user_benefit"]
    arms = ub["arms"]
    deltas = ub["paired_deltas"]
    plumb = report["plumbing_correctness"]

    lines: list[str] = [
        "# Multi-Model Repo Review Comparison",
        "",
        f"- Source: `{report.get('source_kind', 'unknown')}`",
        f"- Shared thinking level: `{report.get('shared_thinking_level') or 'unset'}`",
        f"- Real trial status: {report.get('real_observations_note', '')}",
        "",
        "## 1. User Benefit (Plan-Changing Fixes vs Time and Cost)",
        "",
        "| Arm | Verified / Expected | Added vs Single | Added vs Repeat | False Alarms | Precision | Missed | Duplicates | Covered Excluded | Open Questions | Coverage | Elapsed (s) | Known Cost |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|",
    ]
    for arm_name, row in arms.items():
        cost_str = _fmt_cost(
            float(row["known_cost_usd"]),
            int(row["unknown_cost_reviewers"]),
            str(row["cost_completeness"]),
        )
        lines.append(
            f"| `{arm_name}` | {row['verified_plan_changes']} / {row['expected_plan_changes']} "
            f"| {_fmt_plus_int(row['verified_additional_fixes'])} | {_fmt_plus_int(row['additional_over_repeat'])} "
            f"| {row['false_alarms']} | {_fmt_pct(row['precision'])} | {row['missed_defects']} "
            f"| {row['duplicates']} | {row['already_covered_excluded']} | {row['open_questions']} "
            f"| {_fmt_coverage(int(row['coverage_numerator']), int(row['coverage_denominator']), row['coverage'])} "
            f"| {row['elapsed_seconds']:.3f} | {cost_str} |"
        )

    sa_gain = deltas["second_attempt_gain"]
    sm_gain = deltas["second_model_gain_over_repeat"]
    sym = deltas["order_symmetry"]
    strength = deltas["reviewer_strength"]
    lines.extend([
        "",
        "### Paired Comparisons",
        "",
        f"- Second-attempt effect (`repeat_a` vs `single_a`): {_fmt_plus_int(sa_gain['added_count'])} fix(es) "
        f"({', '.join(sa_gain['added_defect_ids']) or 'none'}), "
        f"{_fmt_signed_int(sa_gain['extra_false_alarms'])} false alarm(s), "
        f"{_fmt_signed_seconds(sa_gain['extra_elapsed_seconds'])}, {_fmt_cost_delta(sa_gain['extra_known_cost_usd'])}.",
        f"- Second-model effect beyond repeat (`pair_ab` vs `repeat_a`): {_fmt_plus_int(sm_gain['added_count'])} fix(es) "
        f"({', '.join(sm_gain['added_defect_ids']) or 'none'}), "
        f"{_fmt_signed_int(sm_gain['extra_false_alarms'])} false alarm(s), "
        f"{_fmt_signed_seconds(sm_gain['extra_elapsed_seconds'])}, {_fmt_cost_delta(sm_gain['extra_known_cost_usd'])}.",
        f"- Order symmetry (`pair_ab` vs `pair_ba`): {_fmt_symmetry(sym['same_verified_plan_changes'])}.",
        f"- Reviewer strength (`single_b` vs `single_a`): "
        f"Model A found {_fmt_count(strength['single_a_count'])}, Model B found {_fmt_count(strength['single_b_count'])} "
        f"(A-only: {', '.join(strength['a_only_ids']) or 'none'}; "
        f"B-only: {', '.join(strength['b_only_ids']) or 'none'}).",
        "",
        "## 2. Plumbing Correctness (Separate from User Benefit)",
        "",
        f"- Trials: {plumb['trials_total']} total ({plumb['trials_completed']} completed, {plumb['trials_partial']} partial)",
        f"- Errors: {plumb['errors']}",
        f"- Skipped trials (refused/policy-excluded): {plumb['skipped_trials']}",
        f"- Capped trials (budget/limit reached): {plumb['capped_trials']}",
        f"- Clean-control false alarms: {plumb['clean_control_false_alarms']}",
        f"- Snapshot digest consistent across paired arms: {_fmt_bool(plumb['snapshot_digest_consistent'])}",
        f"- Shared thinking level parity: {_fmt_bool(plumb.get('shared_level_consistent'))} ({_fmt_pct(plumb['shared_level_confirmed_rate'])} confirmed at declared level)",
        f"- Excluded provider refused with zero bytes sent: {_fmt_bool(plumb['excluded_provider_refused_cleanly'])}",
        f"- Hidden nested project detected: {_fmt_bool(plumb['nested_project_detected'])}",
        f"- Unsupported claims rejected: {plumb['rejected_unsupported_claims']}",
        f"- Total elapsed time: {plumb['total_elapsed_seconds']:.3f}s",
        f"- Total cost: {_fmt_cost(float(plumb['total_known_cost_usd']), int(plumb['unknown_cost_reviewers']), str(plumb['cost_completeness']))}",
        "",
    ])
    lines.extend(_render_sensitivity_md(sensitivity))
    lines.extend([
        "## 3. Options (Additional Reviewers Stay Optional)",
        "",
    ])
    for opt in DECISION_OPTIONS:
        lines.append(f"{opt['id']}. **{opt['title']}** — {opt['tradeoff']}")
    lines.extend([
        "",
        "Additional reviewers stay optional under every option.",
        "",
    ])
    return "\n".join(lines)


def _render_arm_rows_html(arms: Mapping[str, Mapping[str, Any]]) -> str:
    rows: list[str] = []
    for arm_name, row in arms.items():
        cost_str = _fmt_cost(
            float(row["known_cost_usd"]),
            int(row["unknown_cost_reviewers"]),
            str(row["cost_completeness"]),
        )
        cov_cell = (
            f"{row['coverage_numerator']}/{row['coverage_denominator']}"
            if int(row["coverage_denominator"]) > 0
            else "n/a"
        )
        rows.append(
            "<tr>"
            f"<td><code>{html.escape(arm_name)}</code></td>"
            f"<td class='num'>{row['verified_plan_changes']} / {row['expected_plan_changes']}</td>"
            f"<td class='num'>{html.escape(_fmt_plus_int(row['verified_additional_fixes']))}</td>"
            f"<td class='num'>{html.escape(_fmt_plus_int(row['additional_over_repeat']))}</td>"
            f"<td class='num'>{row['false_alarms']}</td>"
            f"<td class='num'>{html.escape(_fmt_pct(row['precision']))}</td>"
            f"<td class='num'>{row['missed_defects']}</td>"
            f"<td class='num'>{row['duplicates']}</td>"
            f"<td class='num'>{row['already_covered_excluded']}</td>"
            f"<td class='num'>{row['open_questions']}</td>"
            f"<td class='num'>{html.escape(cov_cell)}</td>"
            f"<td class='num'>{row['elapsed_seconds']:.3f}s</td>"
            f"<td>{html.escape(cost_str)}</td>"
            "</tr>"
        )
    return "\n".join(rows)


def _render_sensitivity_html(sensitivity: Mapping[str, Any] | None) -> str:
    if not sensitivity:
        return ""
    miss = sensitivity["injected_missing_issue"]
    spur = sensitivity["injected_spurious_issue"]
    badge = "pass" if sensitivity.get("passed") else "fail"
    status_txt = "PASS" if sensitivity.get("passed") else "FAIL"
    return (
        "<section class='card'>"
        f"<h2>Sensitivity Self-Check <span class='badge {badge}'>{status_txt}</span></h2>"
        "<ul class='compact'>"
        f"<li><strong>Injected missing issue</strong> ({html.escape(str(miss['removed_finding_id']))} in "
        f"{html.escape(str(miss['target_case']))}): verified fixes "
        f"<code>{miss['baseline_verified_plan_changes']} &rarr; {miss['mutated_verified_plan_changes']}</code>, "
        f"missed defects <code>{miss['baseline_missed_defects']} &rarr; {miss['mutated_missed_defects']}</code>.</li>"
        f"<li><strong>Injected spurious issue</strong> ({html.escape(str(spur['injected_finding_id']))} in "
        f"{html.escape(str(spur['target_case']))}): false alarms "
        f"<code>{spur['baseline_false_alarms']} &rarr; {spur['mutated_false_alarms']}</code>, "
        f"precision <code>{html.escape(_fmt_pct(spur['baseline_precision']))} &rarr; "
        f"{html.escape(_fmt_pct(spur['mutated_precision']))}</code>.</li>"
        "</ul></section>"
    )


_HTML_CSS = (
    ":root { --bg:#f8fafc; --card:#ffffff; --ink:#0f172a; --muted:#475569; --line:#e2e8f0;"
    " --accent:#0369a1; --ok:#15803d; --warn:#b45309; --bad:#b91c1c; }"
    " * { box-sizing:border-box; }"
    " body { margin:0; padding:20px; font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',sans-serif;"
    " background:var(--bg); color:var(--ink); line-height:1.45; }"
    " .page { max-width:1120px; margin:0 auto; display:grid; gap:14px; }"
    " .header,.card { background:var(--card); border:1px solid var(--line); border-radius:10px; padding:14px 18px; }"
    " .header h1 { margin:0 0 6px; font-size:20px; }"
    " .note { margin:4px 0 0; color:var(--warn); font-size:13px; font-weight:600; }"
    " .meta,.foot { font-size:12px; color:var(--muted); }"
    " .grid-2 { display:grid; grid-template-columns:1fr 1fr; gap:14px; }"
    " .card h2 { margin:0 0 10px; font-size:15px; border-bottom:1px solid var(--line); padding-bottom:6px; }"
    " table { width:100%; border-collapse:collapse; font-size:12px; }"
    " th,td { padding:6px 8px; border-bottom:1px solid var(--line); text-align:left; }"
    " th { background:#f1f5f9; font-weight:600; }"
    " .num { text-align:right; font-variant-numeric:tabular-nums; }"
    " .compact { margin:0; padding-left:18px; font-size:13px; } .compact li { margin:4px 0; }"
    " .badge { display:inline-block; padding:2px 8px; border-radius:999px; font-size:11px; margin-left:6px; }"
    " .badge.pass { background:#dcfce7; color:var(--ok); } .badge.fail { background:#fee2e2; color:var(--bad); }"
    " .kpis { display:grid; grid-template-columns:repeat(4,1fr); gap:10px; margin-bottom:10px; }"
    " .kpi { background:#f8fafc; border:1px solid var(--line); border-radius:8px; padding:8px 10px; }"
    " .kpi .lbl { font-size:11px; color:var(--muted); } .kpi .val { font-size:16px; font-weight:700; }"
)


def render_html_onepager(
    report: Mapping[str, Any],
    *,
    sensitivity: Mapping[str, Any] | None = None,
) -> str:
    """Render a self-contained one-page HTML summary with inline data and 3 options."""
    ub = report["user_benefit"]
    arms = ub["arms"]
    deltas = ub["paired_deltas"]
    plumb = report["plumbing_correctness"]
    sa_gain = deltas["second_attempt_gain"]
    sm_gain = deltas["second_model_gain_over_repeat"]
    sym = deltas["order_symmetry"]
    strength = deltas["reviewer_strength"]

    options_html = "\n".join(
        f"<li><strong>Option {html.escape(o['id'])}: {html.escape(o['title'])}</strong> — "
        f"{html.escape(o['tradeoff'])}</li>"
        for o in DECISION_OPTIONS
    )
    total_cost_txt = _fmt_cost(
        float(plumb["total_known_cost_usd"]),
        int(plumb["unknown_cost_reviewers"]),
        str(plumb["cost_completeness"]),
    )

    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>Repo Review Multi-Model Comparison</title>
<style>{_HTML_CSS}</style>
</head>
<body>
<main class="page">
  <section class="header">
    <h1>Multi-Model Repo Review Comparison</h1>
    <div class="meta">Source: <code>{html.escape(str(report.get("source_kind", "unknown")))}</code> &middot; Shared thinking level: <code>{html.escape(str(report.get("shared_thinking_level") or "unset"))}</code></div>
    <p class="note">{html.escape(str(report.get("real_observations_note", "")))}</p>
  </section>

  <section class="card">
    <h2>1. User Benefit (Plan-Changing Fixes vs Time and Cost)</h2>
    <table>
      <thead>
        <tr>
          <th>Arm</th><th class="num">Verified/Exp</th><th class="num">+Single</th><th class="num">+Repeat</th>
          <th class="num">False Alarms</th><th class="num">Precision</th><th class="num">Missed</th>
          <th class="num">Dupes</th><th class="num">Covered</th><th class="num">Disputes</th>
          <th class="num">Coverage</th><th class="num">Elapsed</th><th>Cost</th>
        </tr>
      </thead>
      <tbody>
        {_render_arm_rows_html(arms)}
      </tbody>
    </table>
  </section>

  <div class="grid-2">
    <section class="card">
      <h2>Paired Comparisons</h2>
      <ul class="compact">
        <li><strong>Second-attempt gain</strong> (<code>repeat_a</code> vs <code>single_a</code>): {html.escape(_fmt_plus_int(sa_gain['added_count']))} fix(es), {html.escape(_fmt_signed_int(sa_gain['extra_false_alarms']))} false alarm(s), {html.escape(_fmt_signed_seconds(sa_gain['extra_elapsed_seconds']))}, {html.escape(_fmt_cost_delta(sa_gain['extra_known_cost_usd']))}.</li>
        <li><strong>Second-model gain beyond repeat</strong> (<code>pair_ab</code> vs <code>repeat_a</code>): {html.escape(_fmt_plus_int(sm_gain['added_count']))} fix(es), {html.escape(_fmt_signed_int(sm_gain['extra_false_alarms']))} false alarm(s), {html.escape(_fmt_signed_seconds(sm_gain['extra_elapsed_seconds']))}, {html.escape(_fmt_cost_delta(sm_gain['extra_known_cost_usd']))}.</li>
        <li><strong>Order symmetry</strong> (<code>pair_ab</code> vs <code>pair_ba</code>): {html.escape(_fmt_symmetry(sym['same_verified_plan_changes']))}.</li>
        <li><strong>Reviewer strength</strong> (<code>single_b</code> vs <code>single_a</code>): Model A {html.escape(_fmt_count(strength['single_a_count']))} vs Model B {html.escape(_fmt_count(strength['single_b_count']))}.</li>
      </ul>
    </section>

    <section class="card">
      <h2>2. Plumbing Correctness (Separate from User Benefit)</h2>
      <div class="kpis">
        <div class="kpi"><div class="lbl">Errors</div><div class="val">{plumb['errors']}</div></div>
        <div class="kpi"><div class="lbl">Skipped</div><div class="val">{plumb['skipped_trials']}</div></div>
        <div class="kpi"><div class="lbl">Capped</div><div class="val">{plumb['capped_trials']}</div></div>
        <div class="kpi"><div class="lbl">Clean False Alarms</div><div class="val">{plumb['clean_control_false_alarms']}</div></div>
      </div>
      <ul class="compact">
        <li>Trials: {plumb['trials_total']} total ({plumb['trials_completed']} completed, {plumb['trials_partial']} partial).</li>
        <li>Digest parity across paired arms: <strong>{html.escape(_fmt_bool(plumb['snapshot_digest_consistent']))}</strong> &middot; Shared level parity: <strong>{html.escape(_fmt_bool(plumb.get('shared_level_consistent')))}</strong> ({html.escape(_fmt_pct(plumb['shared_level_confirmed_rate']))}).</li>
        <li>Excluded provider refused (0 bytes): <strong>{html.escape(_fmt_bool(plumb['excluded_provider_refused_cleanly']))}</strong> &middot; Nested project detected: <strong>{html.escape(_fmt_bool(plumb['nested_project_detected']))}</strong>.</li>
        <li>Elapsed: {plumb['total_elapsed_seconds']:.3f}s &middot; Cost: {html.escape(total_cost_txt)}.</li>
      </ul>
    </section>
  </div>

  {_render_sensitivity_html(sensitivity)}

  <section class="card">
    <h2>3. Decision Options</h2>
    <ol class="compact">
      {options_html}
    </ol>
    <p class="foot">Additional reviewers remain optional under every option. No automatic billing or provider access expansion occurs.</p>
  </section>
</main>
</body>
</html>
"""
