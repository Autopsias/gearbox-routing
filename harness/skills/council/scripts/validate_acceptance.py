#!/usr/bin/env python3
"""CLI validator for Council 8-caller acceptance evidence (S06 / S05).

Exits 0 ONLY when all eight allowlisted callers record valid enabled, disabled,
and denied evidence in the supplied JSON file. Fails closed on missing callers,
unknown callers, missing or non-passing cases, missing details, or non-zero
provider calls in disabled/denied cases.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from callers import ALLOWED_CALLERS, CALLER_POLICIES  # noqa: E402

REQUIRED_CASES: tuple[str, ...] = ("enabled", "disabled", "denied")
ZERO_CALL_CASES: frozenset[str] = frozenset({"disabled", "denied"})


def _validate_case(caller: str, case_name: str, raw_case: Any) -> list[str]:
    errors: list[str] = []
    if not isinstance(raw_case, dict):
        return [f"{caller}.{case_name}: must be a JSON object"]
    status = raw_case.get("status")
    if status != "pass":
        errors.append(f"{caller}.{case_name}: status must be 'pass', got {status!r}")
    detail = raw_case.get("detail")
    if not isinstance(detail, str) or not detail.strip():
        errors.append(f"{caller}.{case_name}: missing non-empty 'detail' evidence string")
    if "providers_called" not in raw_case:
        errors.append(f"{caller}.{case_name}: missing required integer 'providers_called'")
    else:
        called = raw_case["providers_called"]
        if isinstance(called, bool) or not isinstance(called, int):
            errors.append(f"{caller}.{case_name}: providers_called must be an integer, got {called!r}")
        elif case_name in ZERO_CALL_CASES and called != 0:
            errors.append(
                f"{caller}.{case_name}: providers_called must be 0 for {case_name} case, got {called!r}"
            )
        elif case_name == "enabled":
            max_calls = CALLER_POLICIES[caller].max_total_calls
            if called < 1 or called > max_calls:
                errors.append(
                    f"{caller}.{case_name}: providers_called must be between 1 and {max_calls}, got {called!r}"
                )
    return errors


def validate_acceptance_payload(payload: Any) -> dict[str, Any]:
    """Validate a decoded workflow-evidence payload and return a structured report."""
    errors: list[str] = []
    if not isinstance(payload, dict):
        return {"ok": False, "errors": ["top-level JSON value must be an object"], "checked_callers": 0}
    callers_obj = payload.get("callers")
    if not isinstance(callers_obj, dict):
        return {"ok": False, "errors": ["top-level 'callers' key must be a JSON object"], "checked_callers": 0}

    unknown = sorted(k for k in callers_obj if k not in ALLOWED_CALLERS)
    for bad in unknown:
        errors.append(f"unknown caller in evidence: {bad!r}")

    checked = 0
    for caller in ALLOWED_CALLERS:
        if caller not in callers_obj:
            errors.append(f"missing required caller: {caller!r}")
            continue
        entry = callers_obj[caller]
        if not isinstance(entry, dict):
            errors.append(f"{caller}: caller record must be a JSON object")
            continue
        checked += 1
        for case_name in REQUIRED_CASES:
            if case_name not in entry:
                errors.append(f"{caller}: missing required case {case_name!r}")
                continue
            errors.extend(_validate_case(caller, case_name, entry[case_name]))

    return {
        "ok": len(errors) == 0,
        "required_callers": list(ALLOWED_CALLERS),
        "required_cases": list(REQUIRED_CASES),
        "checked_callers": checked,
        "errors": errors,
    }


def validate_acceptance_file(path: Path) -> dict[str, Any]:
    """Read and validate a workflow-evidence JSON file."""
    try:
        raw_text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        return {"ok": False, "errors": [f"could not read {path}: {exc}"], "checked_callers": 0, "io_error": True}
    try:
        payload = json.loads(raw_text)
    except json.JSONDecodeError as exc:
        return {"ok": False, "errors": [f"invalid JSON in {path}: {exc}"], "checked_callers": 0, "io_error": True}
    return validate_acceptance_payload(payload)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description="Validate 8-caller Council acceptance evidence (enabled, disabled, denied per caller)."
    )
    ap.add_argument("evidence_json", help="Path to workflow-evidence.json")
    ap.add_argument("--json", dest="as_json", action="store_true", help="Print structured JSON output")
    args = ap.parse_args(argv)

    report = validate_acceptance_file(Path(args.evidence_json))
    if args.as_json:
        sys.stdout.write(json.dumps(report, indent=2) + "\n")
    elif report["ok"]:
        sys.stdout.write(
            f"PASS: validated all {len(ALLOWED_CALLERS)} callers x {len(REQUIRED_CASES)} cases "
            f"({', '.join(REQUIRED_CASES)}).\n"
        )
    else:
        sys.stderr.write("FAIL: acceptance evidence validation failed:\n")
        for err in report["errors"]:
            sys.stderr.write(f"  - {err}\n")

    if report["ok"]:
        return 0
    return 2 if report.get("io_error") else 1


if __name__ == "__main__":
    sys.exit(main())
