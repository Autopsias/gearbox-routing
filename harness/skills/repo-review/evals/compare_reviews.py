#!/usr/bin/env python3
"""compare_reviews.py — offline comparison and sanitized-observation reporter for /repo-review.

Stdlib-only. Runs the real /repo-review skill pipeline (review_packet ->
review_run -> review_findings -> prepare_plan_inputs) on purpose-built,
non-sensitive repositories for --self-check, or scores saved sanitized
observations for --report. Never expands provider access or triggers billing.
"""
from __future__ import annotations

import argparse
import json
import sys
import tempfile
from pathlib import Path
from typing import Any, Mapping, Sequence

_EVALS_DIR = Path(__file__).resolve().parent
_SCRIPTS_DIR = _EVALS_DIR.parent / "scripts"
for _p in (str(_EVALS_DIR), str(_SCRIPTS_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import eval_fixtures as ef  # noqa: E402
import eval_render as erend  # noqa: E402
import eval_runner as er  # noqa: E402
import eval_scoring as es  # noqa: E402
import review_clients_envelope as rce_env  # noqa: E402

DEFAULT_CASES_PATH = _EVALS_DIR / "cases.json"
ARMS = er.ARMS
load_cases_file = er.load_cases_file
run_offline_comparison = er.run_offline_comparison
score_observations = es.score_observations
validate_observations_payload = es.validate_observations_payload
run_sensitivity_checks = es.run_sensitivity_checks
render_markdown_report = erend.render_markdown_report
render_html_onepager = erend.render_html_onepager


def run_self_check(
    cases_path: Path | str = DEFAULT_CASES_PATH,
    *,
    max_cost_usd: float | None = None,
    max_trials: int | None = None,
    timeout_seconds: float = 30.0,
) -> dict[str, Any]:
    """Run offline comparison plus both sensitivity checks (missing + spurious issue)."""
    cases_data = load_cases_file(cases_path)
    with tempfile.TemporaryDirectory(prefix="rr-eval-self-") as tmp:
        work_dir = Path(tmp)
        shared_repos = {str(c["id"]): ef.materialize_case_repo(work_dir, c) for c in cases_data["cases"]}
        observations = run_offline_comparison(
            cases_data,
            max_cost_usd=max_cost_usd,
            max_trials=max_trials,
            timeout_seconds=timeout_seconds,
            existing_repos=shared_repos,
        )
        report = score_observations(cases_data, observations)
        sensitivity = run_sensitivity_checks(
            cases_data,
            observations,
            report,
            existing_repos=shared_repos,
        )
    return {
        "mode": "self_check",
        "observations": observations,
        "report": report,
        "sensitivity": sensitivity,
    }


def run_report_from_observations(
    observations_path: Path | str,
    *,
    cases_path: Path | str = DEFAULT_CASES_PATH,
) -> dict[str, Any]:
    """Validate and score saved, sanitized observations."""
    cases_data = load_cases_file(cases_path)
    raw = rce_env.loads_strict_json(Path(observations_path).read_text(encoding="utf-8"))
    observations = validate_observations_payload(raw)
    report = score_observations(cases_data, observations)
    return {
        "mode": "report",
        "observations": observations,
        "report": report,
        "sensitivity": None,
    }


def _write_output(path_str: str | None, content: str) -> None:
    if not path_str:
        return
    dest = Path(path_str).expanduser().resolve()
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(content, encoding="utf-8")  # single-writer: caller-selected output file


def _emit_outputs(
    bundle: Mapping[str, Any],
    *,
    fmt: str,
    json_out: str | None,
    markdown_out: str | None,
    html_out: str | None,
) -> None:
    report = bundle["report"]
    sensitivity = bundle.get("sensitivity")
    md_text = render_markdown_report(report, sensitivity=sensitivity)
    html_text = render_html_onepager(report, sensitivity=sensitivity)
    json_payload = {
        "mode": bundle["mode"],
        "report": report,
        "sensitivity": sensitivity,
    }
    json_text = json.dumps(json_payload, indent=2, sort_keys=True) + "\n"

    _write_output(json_out, json_text)
    _write_output(markdown_out, md_text)
    _write_output(html_out, html_text)

    if fmt == "json":
        sys.stdout.write(json_text)
    elif fmt == "html":
        sys.stdout.write(html_text)
    else:
        sys.stdout.write(md_text)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Compare single, repeated, and multi-model /repo-review results."
    )
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument(
        "--self-check",
        action="store_true",
        help="Run offline comparison on cases.json and verify injected missing + spurious sensitivity.",
    )
    mode.add_argument(
        "--report",
        metavar="OBSERVATIONS_JSON",
        help="Score and report from a saved, sanitized observations JSON file.",
    )
    parser.add_argument(
        "--cases",
        default=str(DEFAULT_CASES_PATH),
        help="Path to cases.json benchmark definition.",
    )
    parser.add_argument(
        "--max-cost-usd",
        type=float,
        default=None,
        help="Optional known-cost budget cap in USD for --self-check.",
    )
    parser.add_argument(
        "--max-trials",
        type=int,
        default=None,
        help="Optional maximum number of trials to execute for --self-check.",
    )
    parser.add_argument(
        "--timeout-seconds",
        type=float,
        default=30.0,
        help="Per-reviewer timeout limit in seconds.",
    )
    parser.add_argument(
        "--format",
        choices=("markdown", "json", "html"),
        default="markdown",
        help="Stdout output format.",
    )
    parser.add_argument("--json-out", help="Optional path to write JSON report.")
    parser.add_argument("--markdown-out", help="Optional path to write Markdown report.")
    parser.add_argument("--html-out", help="Optional path to write one-page HTML summary.")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    if args.self_check:
        bundle = run_self_check(
            args.cases,
            max_cost_usd=args.max_cost_usd,
            max_trials=args.max_trials,
            timeout_seconds=args.timeout_seconds,
        )
        _emit_outputs(
            bundle,
            fmt=args.format,
            json_out=args.json_out,
            markdown_out=args.markdown_out,
            html_out=args.html_out,
        )
        return 0 if bundle["sensitivity"]["passed"] else 1

    bundle = run_report_from_observations(args.report, cases_path=args.cases)
    _emit_outputs(
        bundle,
        fmt=args.format,
        json_out=args.json_out,
        markdown_out=args.markdown_out,
        html_out=args.html_out,
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
