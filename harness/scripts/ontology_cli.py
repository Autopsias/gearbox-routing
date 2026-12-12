#!/usr/bin/env python3
"""Unified stdlib-only CLI for Gearbox domain-contract.json v1."""
from __future__ import annotations

import argparse
import copy
import hashlib
import json
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from lib.ontology import (  # noqa: E402
    check_coverage,
    check_invariants,
    detect_policy_contradictions,
    evaluate_action,
    export_json_schema,
    export_sql_catalog,
    load_contract,
    match_runtime_guards,
    run_scenarios,
    scan_repo,
    validate_contract,
    validate_guarded_text,
)
from lib.ontology.spec_extract import write_contract_locked  # noqa: E402

_PLANTED_VALUE = "__ontology_planted_drift__"


def _resolve_contract_path(contract_arg: str | None, repo_arg: str | None) -> tuple[Path, list[str]]:
    if contract_arg:
        return Path(contract_arg), []
    base = Path(repo_arg) if repo_arg else Path.cwd()
    root_path = base / "domain-contract.json"
    dot_path = base / ".claude" / "domain-contract.json"
    warnings: list[str] = []
    if root_path.is_file() and dot_path.is_file():
        warnings.append(
            f"Both '{root_path}' and '{dot_path}' exist; using root '{root_path}'."
        )
        return root_path, warnings
    if root_path.is_file():
        return root_path, warnings
    if dot_path.is_file():
        return dot_path, warnings
    raise FileNotFoundError(f"No domain-contract.json found in '{base}' or '{base / '.claude'}'")


def _parse_json_arg(raw: str) -> Any:
    if raw.startswith("@"):
        return json.loads(Path(raw[1:]).read_text(encoding="utf-8"))
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        p = Path(raw)
        try:
            is_file = p.is_file()
        except OSError:
            is_file = False
        if is_file:
            return json.loads(p.read_text(encoding="utf-8"))
        raise


def _emit(payload: Any, *, as_json: bool, elapsed_ms: float | None, raw_text: str | None = None) -> None:
    if as_json:
        out = dict(payload) if isinstance(payload, dict) else {"result": payload}
        if elapsed_ms is not None:
            out["elapsed_ms"] = round(elapsed_ms, 3)
        print(json.dumps(out, indent=2, sort_keys=True))
        return
    if raw_text is not None:
        sys.stdout.write(raw_text)
        if raw_text and not raw_text.endswith("\n"):
            sys.stdout.write("\n")
    else:
        print(json.dumps(payload, indent=2, sort_keys=True))
    if elapsed_ms is not None:
        print(f"elapsed_ms={elapsed_ms:.3f}", file=sys.stderr)


def _cmd_validate(args: argparse.Namespace) -> int:
    rec_flags = [args.input, args.entity, args.format]
    if any(rec_flags) and not all(rec_flags):
        print("Error: --input, --entity, and --format must be provided together.", file=sys.stderr)
        return 2
    t0 = time.perf_counter()
    cpath, warnings = _resolve_contract_path(args.contract, args.repo)
    contract = load_contract(cpath)
    if all(rec_flags):
        text = Path(args.input).read_text(encoding="utf-8")
        findings = validate_guarded_text(contract, {"entity": args.entity, "format": args.format}, text)
        mode = "record"
    else:
        findings = validate_contract(contract)
        mode = "contract"
    elapsed_ms = (time.perf_counter() - t0) * 1000.0 if args.time else None
    payload: dict[str, Any] = {
        "valid": len(findings) == 0,
        "mode": mode,
        "contract": str(cpath),
        "warnings": warnings,
        "findings": findings,
    }
    if warnings and not args.json:
        for w in warnings:
            print(f"WARNING: {w}", file=sys.stderr)
    _emit(payload, as_json=args.json, elapsed_ms=elapsed_ms)
    return 0 if not findings else 1


def _finding_matches_expected(actual: dict[str, Any], expected: dict[str, Any]) -> bool:
    for key, val in expected.items():
        if actual.get(key) != val:
            return False
    return True


def _compare_expected(findings: list[dict[str, Any]], expected_path: Path) -> dict[str, Any]:
    raw_bytes = expected_path.read_bytes()
    digest = hashlib.sha256(raw_bytes).hexdigest()
    loaded = json.loads(raw_bytes.decode("utf-8"))
    exp_list = loaded.get("findings", loaded) if isinstance(loaded, dict) else loaded
    if not isinstance(exp_list, list):
        raise ValueError("Expected findings file must be a JSON list or object with 'findings' list")
    matched_actual: set[int] = set()
    misses: list[dict[str, Any]] = []
    for exp in exp_list:
        hit = next((i for i, act in enumerate(findings) if i not in matched_actual and _finding_matches_expected(act, exp)), None)
        if hit is None:
            misses.append(exp)
        else:
            matched_actual.add(hit)
    false_positives = [act for i, act in enumerate(findings) if i not in matched_actual]
    return {"expected_sha256": digest, "false_positives": false_positives, "misses": misses}


def _cmd_scan(args: argparse.Namespace) -> int:
    t0 = time.perf_counter()
    cpath, _ = _resolve_contract_path(args.contract, args.repo)
    contract = load_contract(cpath)
    findings = scan_repo(contract, args.repo)
    payload: dict[str, Any] = {"contract": str(cpath), "repo": str(args.repo), "findings": findings}
    exit_code = 0 if not findings else 1
    if args.expected:
        cmp_res = _compare_expected(findings, Path(args.expected))
        payload.update(cmp_res)
        exit_code = 0 if (not cmp_res["false_positives"] and not cmp_res["misses"]) else 1
    elapsed_ms = (time.perf_counter() - t0) * 1000.0 if args.time else None
    _emit(payload, as_json=args.json, elapsed_ms=elapsed_ms)
    return exit_code


def _cmd_certify(args: argparse.Namespace) -> int:
    t0 = time.perf_counter()
    cpath, _ = _resolve_contract_path(args.contract, None)
    contract = load_contract(cpath)
    contradictions = detect_policy_contradictions(contract)
    scenarios = run_scenarios(contract)
    certified = len(contradictions) == 0 and bool(scenarios["passed"])
    elapsed_ms = (time.perf_counter() - t0) * 1000.0 if args.time else None
    payload = {
        "certified": certified,
        "contract": str(cpath),
        "contradictions": contradictions,
        "scenarios": scenarios,
    }
    _emit(payload, as_json=args.json, elapsed_ms=elapsed_ms)
    return 0 if certified else 1


def _cmd_evaluate(args: argparse.Namespace) -> int:
    t0 = time.perf_counter()
    cpath, _ = _resolve_contract_path(args.contract, None)
    contract = load_contract(cpath)
    action = _parse_json_arg(args.action_json)
    if not isinstance(action, dict):
        raise ValueError("--action-json must decode to a JSON object")
    result = evaluate_action(contract, action)
    elapsed_ms = (time.perf_counter() - t0) * 1000.0 if args.time else None
    _emit(result, as_json=args.json, elapsed_ms=elapsed_ms)
    return 0


def _cmd_coverage(args: argparse.Namespace) -> int:
    t0 = time.perf_counter()
    cpath, _ = _resolve_contract_path(args.contract, None)
    contract = load_contract(cpath)
    terms: list[str] = []
    for raw in args.terms:
        terms.extend(part.strip() for part in raw.split(",") if part.strip())
    result = check_coverage(contract, terms)
    elapsed_ms = (time.perf_counter() - t0) * 1000.0 if args.time else None
    _emit(result, as_json=args.json, elapsed_ms=elapsed_ms)
    return 0


def _cmd_export_schema(args: argparse.Namespace) -> int:
    t0 = time.perf_counter()
    cpath, _ = _resolve_contract_path(args.contract, None)
    contract = load_contract(cpath)
    schema = export_json_schema(contract, args.entity)
    elapsed_ms = (time.perf_counter() - t0) * 1000.0 if args.time else None
    _emit(schema, as_json=args.json, elapsed_ms=elapsed_ms)
    return 0


def _cmd_export_sql_catalog(args: argparse.Namespace) -> int:
    t0 = time.perf_counter()
    cpath, _ = _resolve_contract_path(args.contract, None)
    contract = load_contract(cpath)
    sql_text = export_sql_catalog(
        contract,
        dialect=args.dialect,
        provider=args.provider,
        include_draft=args.include_draft,
        refresh_only=args.refresh_only,
    )
    elapsed_ms = (time.perf_counter() - t0) * 1000.0 if args.time else None
    payload = {"dialect": args.dialect, "provider": args.provider, "sql": sql_text}
    _emit(payload, as_json=args.json, elapsed_ms=elapsed_ms, raw_text=sql_text)
    return 0


def _cmd_check_invariants(args: argparse.Namespace) -> int:
    t0 = time.perf_counter()
    cpath, _ = _resolve_contract_path(args.contract, None)
    contract = load_contract(cpath)
    rows = _parse_json_arg(args.rows_json)
    if not isinstance(rows, dict):
        raise ValueError("--rows-json must decode to a JSON object")
    result = check_invariants(contract, rows)
    elapsed_ms = (time.perf_counter() - t0) * 1000.0 if args.time else None
    _emit(result, as_json=args.json, elapsed_ms=elapsed_ms)
    return 0 if result["passed"] else 1


def _cmd_check_guarded(args: argparse.Namespace) -> int:
    t0 = time.perf_counter()
    repo_root = Path(args.repo)
    cpath, _ = _resolve_contract_path(args.contract, args.repo)
    contract = load_contract(cpath)
    proc = subprocess.run(["git", "-C", str(repo_root), "ls-files", "-z"], capture_output=True, check=False)
    if proc.returncode != 0:
        raise RuntimeError(f"git ls-files failed ({proc.returncode}): {proc.stderr.decode('utf-8', 'replace').strip()}")
    tracked = [p.decode("utf-8", "surrogateescape") for p in proc.stdout.split(b"\x00") if p]
    checked_files = 0
    failures: list[dict[str, Any]] = []
    for rel in tracked:
        guards = match_runtime_guards(contract, rel)
        if not guards:
            continue
        target_path = repo_root / rel
        if not target_path.is_file():
            continue
        try:
            text = target_path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        checked_files += 1
        for guard in guards:
            findings = validate_guarded_text(contract, guard, text)
            if findings:
                failures.append({"path": rel, "entity": guard.get("entity"), "format": guard.get("format"), "findings": findings})
    elapsed_ms = (time.perf_counter() - t0) * 1000.0 if args.time else None
    payload = {"passed": len(failures) == 0, "checked_files": checked_files, "failures": failures}
    _emit(payload, as_json=args.json, elapsed_ms=elapsed_ms)
    return 0 if not failures else 1


def _probe_missed(contract: dict[str, Any], repo: Path) -> list[str]:
    """Plant one false value in every certified enum; return the enums the scan did not flag."""
    planted = copy.deepcopy(contract)
    enums = planted.get("enums") or {}
    targets = [n for n, e in enums.items() if isinstance(e, dict) and e.get("status") == "certified" and e.get("canonical_source")]
    for name in targets:
        enums[name]["values"] = [*enums[name].get("values", []), _PLANTED_VALUE]
    caught = {f.get("enum") for f in scan_repo(planted, repo) if f["code"] == "canonical_drift"}
    return [n for n in targets if n not in caught]


def _publish_gates(contract: dict[str, Any], repo: Path) -> dict[str, Any]:
    scenarios = run_scenarios(contract)
    findings = scan_repo(contract, repo)
    by_code: dict[str, int] = {}
    for f in findings:
        by_code[f["code"]] = by_code.get(f["code"], 0) + 1
    report = {
        "validate_findings": validate_contract(contract),
        "contradictions": detect_policy_contradictions(contract),
        "scenarios_passed": scenarios.get("passed_count", 0),
        "scenarios_ok": bool(scenarios["passed"]),
        "scan_findings_by_code": by_code,
        "probe_missed": _probe_missed(contract, repo),
    }
    report["gates"] = {
        "valid": not report["validate_findings"],
        "certified": not report["contradictions"] and report["scenarios_ok"] and report["scenarios_passed"] > 0,
        "scan_clean": not findings,
        "probe_caught_all": not report["probe_missed"],
    }
    return report


def _cmd_publish(args: argparse.Namespace) -> int:
    if not args.contract:
        raise ValueError("publish needs --contract <candidate file>")
    repo, cand_path = Path(args.repo), Path(args.contract)
    target = Path(args.target) if args.target else repo / "domain-contract.json"
    cand_text = cand_path.read_text(encoding="utf-8")
    expected = args.expected_sha256
    if expected is None:
        expected = hashlib.sha256(target.read_bytes()).hexdigest() if target.is_file() else ""
    report = _publish_gates(load_contract(cand_path), repo)
    report.update({"candidate": str(cand_path), "target": str(target), "published": all(report["gates"].values())})
    if report["published"]:
        report["sha256"] = write_contract_locked(target, cand_text, expected, repo_root=repo)
    _emit(report, as_json=args.json, elapsed_ms=None)
    return 0 if report["published"] else 1


def _build_parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--contract", default=None, help="Path to domain-contract.json")
    common.add_argument("--json", action="store_true", help="Emit structured JSON output")
    common.add_argument("--time", action="store_true", help="Measure and report in-process wall time (ms)")

    parser = argparse.ArgumentParser(prog="ontology_cli.py", description="Gearbox domain-contract ontology CLI")
    sub = parser.add_subparsers(dest="command", required=True)

    p_val = sub.add_parser("validate", parents=[common], help="Validate a contract or a single guarded record file")
    p_val.add_argument("--input", default=None, help="Path to guarded file to validate")
    p_val.add_argument("--entity", default=None, help="Entity name for record validation")
    p_val.add_argument("--format", choices=("frontmatter", "json"), default=None, help="Input file format")
    p_val.add_argument("--repo", default=None, help="Repository root for default contract discovery")
    p_val.set_defaults(func=_cmd_validate)

    p_scan = sub.add_parser("scan", parents=[common], help="Scan tracked repo files for drift and bare words")
    p_scan.add_argument("--repo", required=True, help="Repository root to scan")
    p_scan.add_argument("--expected", default=None, help="Expected findings JSON file (compared against all emitted finding codes, including enum and bare-word rules when active)")
    p_scan.set_defaults(func=_cmd_scan)

    p_cert = sub.add_parser("certify", parents=[common], help="Detect policy contradictions and run scenarios")
    p_cert.set_defaults(func=_cmd_certify)

    p_pub = sub.add_parser("publish", parents=[common], help="Gate a candidate (validate, certify, scan, planted-drift probe), then CAS-write it")
    p_pub.add_argument("--repo", required=True, help="Repository root to scan")
    p_pub.add_argument("--target", default=None, help="Contract to replace (default: <repo>/domain-contract.json)")
    p_pub.add_argument("--expected-sha256", default=None, help="SHA-256 the target must still have; '' = must not exist (default: its hash now)")
    p_pub.set_defaults(func=_cmd_publish)

    p_eval = sub.add_parser("evaluate", parents=[common], help="Evaluate an action record against policies")
    p_eval.add_argument("--action-json", required=True, help="Action record JSON string or @file path")
    p_eval.set_defaults(func=_cmd_evaluate)

    p_cov = sub.add_parser("coverage", parents=[common], help="Check contract coverage for requested terms")
    p_cov.add_argument("--terms", required=True, action="append", help="Comma-separated terms (repeatable)")
    p_cov.set_defaults(func=_cmd_coverage)

    p_js = sub.add_parser("export-schema", parents=[common], help="Export strict JSON Schema for an entity")
    p_js.add_argument("--entity", required=True, help="Entity name")
    p_js.set_defaults(func=_cmd_export_schema)

    p_sql = sub.add_parser("export-sql-catalog", parents=[common], help="Export 5-table SQL catalog")
    p_sql.add_argument("--dialect", choices=("sqlite", "ansi"), default="sqlite")
    p_sql.add_argument("--provider", default="domain_contract")
    p_sql.add_argument("--include-draft", action="store_true")
    p_sql.add_argument("--refresh-only", action="store_true")
    p_sql.set_defaults(func=_cmd_export_sql_catalog)

    p_inv = sub.add_parser("check-invariants", parents=[common], help="Check declarative invariants against rows JSON")
    p_inv.add_argument("--rows-json", required=True, help="Rows mapping JSON string or @file path")
    p_inv.set_defaults(func=_cmd_check_invariants)

    p_grd = sub.add_parser("check-guarded", parents=[common], help="Validate all tracked files matching runtime_guards")
    p_grd.add_argument("--repo", required=True, help="Repository root to inspect")
    p_grd.set_defaults(func=_cmd_check_guarded)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except (FileNotFoundError, ValueError, RuntimeError, json.JSONDecodeError) as exc:
        if getattr(args, "json", False):
            print(json.dumps({"error": str(exc)}, indent=2))
        else:
            print(f"Error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
