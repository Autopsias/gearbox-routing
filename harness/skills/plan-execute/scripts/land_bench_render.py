"""HTML and PNG rendering for ``land_bench.py`` benchmark results.

Derives every decision-card claim and recommendation strictly from measured
medians, sensitivity, clean-path delta, run count, and error/timeout counts.
Uses headless Chrome for PNG screenshots and falls back to writing a standalone
HTML file when Chrome is unavailable (zero third-party image dependencies).
"""

from __future__ import annotations

import html as html_lib
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from typing import Any

SCRIPTS = Path(__file__).resolve().parent
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import proc_group as pg  # noqa: E402
import render_verify as rv  # noqa: E402

CAVEAT = (
    "Stub gates use no network, so this bench proves scheduling and early-park "
    "behavior only; the real gain is criterion 6 (the next 5 real lands, due 2026-12-20)."
)
CLEAN_REGRESSION_TOLERANCE_S = 15.0
MIN_DECISION_RUNS = 3


REFUSAL_MAX_LINES = 12
REFUSAL_MAX_CHARS = 1200


def _opt_float(val: Any) -> float | None:
    return None if val is None else float(val)


def _fmt_s(val: float | None, *, signed: bool = False) -> str:
    if val is None:
        return "n/a"
    return f"{val:+.1f}s" if signed else f"{val:.1f}s"


def _truncate_refusal(text: str) -> str:
    """Bound refusal output so a long message can never push counts or tables off-page."""
    lines = text.splitlines()
    clipped = lines[:REFUSAL_MAX_LINES]
    body = "\n".join(clipped)
    extra_lines = len(lines) - len(clipped)
    if len(body) > REFUSAL_MAX_CHARS:
        body = body[:REFUSAL_MAX_CHARS].rstrip()
        return f"{body}\n... (truncated; {len(lines)} lines total)"
    if extra_lines > 0:
        return f"{body}\n... (+{extra_lines} more lines truncated)"
    return body


def _verdict_claims(
    *, sens_passed: bool, clean_regressed: bool, medians_valid: bool,
    saved_s: float | None, clean_delta_s: float | None, threshold_s: float,
) -> tuple[str, str]:
    """Return ``(option1, do_nothing)`` claims conditioned strictly on valid measurements."""
    if not medians_valid or saved_s is None or clean_delta_s is None:
        return (
            "benchmark failed or incomplete (medians invalid; no gain or non-regression claim can be made).",
            "no verified failed-review saving (run failed or medians invalid); keeping old ref avoids shipping an unverified change.",
        )

    if sens_passed and not clean_regressed:
        option1 = (
            f"fast-fail saves {saved_s:.1f}s on failed reviews with no clean regression "
            f"(clean delta {clean_delta_s:+.1f}s)."
        )
    elif sens_passed and clean_regressed:
        option1 = (
            f"fast-fail saves {saved_s:.1f}s on failed reviews, but clean path regressed by "
            f"{clean_delta_s:+.1f}s (exceeds +{CLEAN_REGRESSION_TOLERANCE_S:.0f}s tolerance)."
        )
    elif not clean_regressed:
        option1 = (
            f"sensitivity FAILED (saved {saved_s:.1f}s vs {threshold_s:.1f}s threshold); "
            f"clean delta {clean_delta_s:+.1f}s."
        )
    else:
        option1 = (
            f"sensitivity FAILED (saved {saved_s:.1f}s vs {threshold_s:.1f}s threshold) and "
            f"clean path regressed by {clean_delta_s:+.1f}s."
        )

    if sens_passed and saved_s > 0:
        do_nothing = f"every failed review burns ~{saved_s:.0f}s on argv gates."
    else:
        do_nothing = (
            f"no verified failed-review saving (measured {saved_s:+.1f}s vs {threshold_s:.1f}s "
            "threshold); keeping old ref avoids shipping an unverified change."
        )
    return option1, do_nothing


def evaluate_verdict(data: dict[str, Any]) -> dict[str, Any]:
    """Derive decision-card pick and conditioned claims from measured data."""
    p = data.get("params") or {}
    med = data.get("medians") or {}
    sens = data.get("sensitivity") or {}
    cnt = data.get("counts") or {"errors": 0, "skips": 0, "timeouts": 0}

    runs = int(p.get("runs") or 0)
    errors, skips, timeouts = int(cnt.get("errors", 0)), int(cnt.get("skips", 0)), int(cnt.get("timeouts", 0))
    clean_delta_s = _opt_float(med.get("clean_delta_s"))
    saved_s = _opt_float(med.get("failed_review_saved_s"))
    threshold_s = float(sens.get("threshold_s", 0.0))

    has_failures = (data.get("status") != "OK") or (errors > 0) or (timeouts > 0) or (skips > 0)
    medians_valid = (clean_delta_s is not None) and (saved_s is not None) and (not has_failures)
    sens_passed = bool(sens.get("passed")) and medians_valid
    clean_regressed = (clean_delta_s is not None) and (clean_delta_s > CLEAN_REGRESSION_TOLERANCE_S)

    blockers: list[str] = []
    if data.get("status") != "OK":
        blockers.append(f"status={data.get('status')}")
    if not sens_passed:
        if saved_s is None or has_failures:
            blockers.append("sensitivity failed (incomplete or failed runs)")
        else:
            blockers.append(f"sensitivity failed ({saved_s:.1f}s < {threshold_s:.1f}s)")
    if clean_delta_s is None:
        blockers.append("clean-path median invalid")
    elif clean_regressed:
        blockers.append(f"clean path regressed ({clean_delta_s:+.1f}s > +{CLEAN_REGRESSION_TOLERANCE_S:.0f}s)")
    for label, n in (("error(s)", errors), ("timeout(s)", timeouts), ("skip(s)", skips)):
        if n > 0:
            blockers.append(f"{n} {label}")
    if runs < MIN_DECISION_RUNS:
        blockers.append(f"only {runs} run(s)/arm (need >= {MIN_DECISION_RUNS})")

    option1, do_nothing = _verdict_claims(
        sens_passed=sens_passed, clean_regressed=clean_regressed, medians_valid=medians_valid,
        saved_s=saved_s, clean_delta_s=clean_delta_s, threshold_s=threshold_s,
    )
    can_merge = not blockers
    pick = "Option 1 — Merge" if can_merge else f"Option 2 — Rework before merge ({'; '.join(blockers)})"
    return {
        "can_merge": can_merge,
        "blockers": blockers,
        "pick": pick,
        "option1": option1,
        "do_nothing": do_nothing,
        "clean_regressed": clean_regressed,
    }


def _counts_line(cnt: dict[str, Any]) -> str:
    return (
        f"Errors: {int(cnt.get('errors', 0))} &middot; "
        f"Skips: {int(cnt.get('skips', 0))} &middot; "
        f"Timeouts: {int(cnt.get('timeouts', 0))}"
    )


def _render_load_rows(runs: dict[str, Any]) -> str:
    rows: list[str] = []
    for pk, lbl in (("clean", "Clean"), ("failed_review", "Failed review")):
        for arm in ("old", "new"):
            for r in (runs.get(pk) or {}).get(arm) or []:
                l1 = (r.get("load") or {}).get("load_1m")
                l1_txt = f"{l1:.2f}" if l1 is not None else "n/a"
                check_txt = (
                    "TIMEOUT" if r.get("timed_out")
                    else ("REFUSED" if r.get("refused") else ("OK" if r.get("ok") else "FAIL"))
                )
                rows.append(
                    f"<tr><td>{lbl}</td><td>{arm}</td><td>#{r['run']}</td>"
                    f"<td>{r['wall_s']:.2f}s</td><td>{l1_txt}</td><td>{check_txt}</td></tr>"
                )
    return "".join(rows)


def _render_runs_card(runs: dict[str, Any], flags: list[dict[str, Any]] | None, *, title: str) -> str:
    esc = html_lib.escape
    rows = _render_load_rows(runs)
    flag_p = ""
    if flags is not None:
        flag_txt = (
            "None (all paired 1m loads within 50%)" if not flags else "; ".join(
                f"{f['path']} #{f['run']}: {f['old_load_1m']} vs {f['new_load_1m']} ({f['rel_diff_pct']}%)"
                for f in flags
            )
        )
        flag_p = f"<p class='small'><strong>&gt;50% load flags:</strong> {esc(flag_txt)}</p>"
    return (
        f"<div class='card'><h2>{esc(title)}</h2><table class='compact'>"
        "<tr><th>Path</th><th>Arm</th><th>Run</th><th>Wall</th><th>Load 1m</th><th>Check</th></tr>"
        f"{rows}</table>{flag_p}</div>"
    )


def _render_blocked_body(data: dict[str, Any], cnt: dict[str, Any]) -> str:
    esc = html_lib.escape
    runs = data.get("runs") or {}
    refusal_txt = _truncate_refusal(str(data.get("refusal", "")))
    refusal_card = (
        f"<div class='card'><h2>Old ref refusal ({esc(str(data.get('old_sha', '')[:10]))})</h2>"
        f"<p><strong>{_counts_line(cnt)}</strong> &middot; No decision medians were computed.</p>"
        f"<pre class='refusal'>{esc(refusal_txt)}</pre></div>"
    )
    has_runs = bool(_render_load_rows(runs))
    main_section = (
        f"<div class='grid'>{refusal_card}"
        f"{_render_runs_card(runs, None, title='Recorded runs (uptime 1m at start)')}</div>"
        if has_runs else refusal_card
    )
    return (
        f"<div class='banner bad'>BLOCKED — Old ref refused the fixture &middot; {_counts_line(cnt)}</div>"
        f"{main_section}"
    )


def _render_measured_body(data: dict[str, Any], p: dict[str, Any], cnt: dict[str, Any], status: str) -> str:
    esc = html_lib.escape
    med, sens = data.get("medians") or {}, data.get("sensitivity") or {}
    flags = data.get("load_flags") or []
    verdict = evaluate_verdict(data)
    s_ok = (
        bool(sens.get("passed")) and status == "OK"
        and int(cnt.get("errors", 0)) == 0 and int(cnt.get("timeouts", 0)) == 0
    )
    s_badge, s_cls = ("PASS", "good") if s_ok else ("FAIL", "bad")
    banner = "" if status == "OK" else f"<div class='banner bad'>BENCHMARK {esc(status)} — {_counts_line(cnt)}</div>"
    saved_s = _opt_float(med.get("failed_review_saved_s"))
    saved_delta_txt = _fmt_s(-saved_s if saved_s is not None else None, signed=True)
    return (
        f"{banner}<div class='grid'><div class='card'><h2>Medians ({p.get('runs')} sequential runs/arm)</h2>"
        f"<table><tr><th>Path</th><th>Old ref</th><th>New ref</th><th>Delta</th></tr>"
        f"<tr><td>Clean (non-regression)</td><td>{_fmt_s(_opt_float(med.get('clean_old_s')))}</td>"
        f"<td>{_fmt_s(_opt_float(med.get('clean_new_s')))}</td>"
        f"<td>{_fmt_s(_opt_float(med.get('clean_delta_s')), signed=True)}</td></tr>"
        f"<tr><td>Failed review (s01)</td><td>{_fmt_s(_opt_float(med.get('failed_review_old_s')))}</td>"
        f"<td>{_fmt_s(_opt_float(med.get('failed_review_new_s')))}</td>"
        f"<td><strong>{saved_delta_txt}</strong></td></tr></table>"
        f"<p>Sensitivity (&ge; max(C,S,L)-15 = {float(sens.get('threshold_s', 0.0)):.1f}s): "
        f"<span class='pill {s_cls}'>{s_badge}</span> | {_counts_line(cnt)}</p></div>"
        f"{_render_runs_card(data.get('runs') or {}, flags, title='Machine load (uptime 1m at start)')}</div>"
        f"<div class='card'><h2>Decision card</h2>"
        f"<p><strong>Decision:</strong> Ship the land-speed branch based on measured stub-gate timings.</p>"
        f"<ol><li><strong>Merge</strong> — {esc(verdict['option1'])}</li>"
        f"<li><strong>Rework</strong> — fix any failed sensitivity, trace error, or clean-path slowdown before merge.</li>"
        f"<li><strong>Drop a part</strong> — keep only the early-park change and drop non-essential pieces.</li></ol>"
        f"<p><strong>Pick:</strong> {esc(verdict['pick'])}. "
        f"<strong>Do-nothing cost:</strong> {esc(verdict['do_nothing'])}</p></div>"
    )


def build_html(data: dict[str, Any]) -> str:
    """Build the self-contained one-page HTML report for ``data``."""
    esc = html_lib.escape
    p = data.get("params") or {}
    cnt = data.get("counts") or {"errors": 0, "skips": 0, "timeouts": 0}
    status = str(data.get("status") or "UNKNOWN")
    body = _render_blocked_body(data, cnt) if status == "BLOCKED" else _render_measured_body(data, p, cnt, status)

    return (
        "<!doctype html><html><head><meta charset='utf-8'><style>"
        "body{font-family:-apple-system,BlinkMacSystemFont,sans-serif;margin:24px;color:#111;background:#f8f9fb}"
        "h1{margin:0 0 4px;font-size:22px}h2{margin:0 0 10px;font-size:15px}.sub{color:#555;font-size:12px;margin-bottom:14px}"
        ".grid{display:grid;grid-template-columns:1fr 1fr;gap:14px;margin-bottom:14px}"
        ".card{background:#fff;border:1px solid #d8dde6;border-radius:8px;padding:14px;margin-bottom:12px}"
        "table{width:100%;border-collapse:collapse;font-size:12px}th,td{border-bottom:1px solid #eceff4;padding:5px 6px;text-align:left}"
        ".compact td,.compact th{padding:3px 5px;font-size:11px}.pill{padding:2px 8px;border-radius:10px;font-weight:700;font-size:11px}"
        ".good{background:#dcfce7;color:#166534}.bad{background:#fee2e2;color:#991b1b}.banner{padding:12px 14px;border-radius:8px;font-weight:700;margin-bottom:14px}"
        ".caveat{font-size:11px;color:#444;margin-top:8px}.small{font-size:11px;color:#333}"
        "pre{white-space:pre-wrap;font-size:11px;background:#f3f4f6;padding:10px;border-radius:6px}"
        "pre.refusal{max-height:180px;overflow:hidden}"
        "</style></head><body>"
        f"<h1>Land speed benchmark: old vs new</h1><div class='sub'>Old: {esc(str(data.get('old_sha', '')[:10]))} &rarr; "
        f"New: {esc(str(data.get('new_sha', '')[:10]))} | Stubs: R={p.get('R')}s, C={p.get('C')}s, S={p.get('S')}s (CPU), L={p.get('L')}s</div>"
        f"{body}<div class='caveat'>{esc(str(data.get('caveat', CAVEAT)))}</div></body></html>"
    )


def render_png(data: dict[str, Any], out_png: Path) -> Path:
    """Render one-page PNG via headless Chrome; fall back to HTML if Chrome fails.

    Always unlinks ``out_png`` before rendering so stale bytes from a prior run
    can never be mistaken for a fresh screenshot. Returns the written path
    (``out_png`` on success, or ``out_png.with_suffix('.html')`` on fallback).
    """
    out_png.parent.mkdir(parents=True, exist_ok=True)
    out_png.unlink(missing_ok=True)
    html_doc = build_html(data)

    chrome = rv._find_chrome()
    if chrome:
        tmp, proc = Path(tempfile.mkdtemp(prefix="land-bench-png-")), None
        try:
            html_file = tmp / "page.html"
            html_file.write_text(html_doc, encoding="utf-8")  # single-writer: fresh temp dir
            proc = subprocess.Popen(
                [chrome, "--headless=new", "--disable-gpu", "--use-mock-keychain", "--disable-extensions",
                 "--no-first-run", "--hide-scrollbars", "--window-size=1280,900",
                 f"--screenshot={out_png.resolve()}", html_file.resolve().as_uri()],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
            proc.communicate(timeout=30)
            if proc.returncode == 0 and out_png.is_file() and out_png.stat().st_size > 0:
                return out_png
            out_png.unlink(missing_ok=True)
        except (OSError, subprocess.TimeoutExpired):
            out_png.unlink(missing_ok=True)
        finally:
            if proc is not None:
                pg.kill_group(proc)
                proc.wait()
            shutil.rmtree(tmp, ignore_errors=True)

    out_html = out_png.with_suffix(".html")
    out_html.write_text(html_doc, encoding="utf-8")  # single-writer: CLI output path
    sys.stderr.write(
        f"land_bench: headless Chrome unavailable or failed; wrote HTML report to {out_html} (no PNG written).\n"
    )
    return out_html
