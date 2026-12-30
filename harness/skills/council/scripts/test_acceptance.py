#!/usr/bin/env python3
"""Tests for skills/council/scripts/validate_acceptance.py (S06)."""
from __future__ import annotations

import copy
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from callers import ALLOWED_CALLERS  # noqa: E402
from validate_acceptance import REQUIRED_CASES  # noqa: E402

VALIDATOR = SCRIPT_DIR / "validate_acceptance.py"


def _make_complete_evidence() -> dict[str, Any]:
    return {
        "schema": "council.workflow-evidence.v1",
        "callers": {
            caller: {
                "enabled": {
                    "status": "pass",
                    "detail": f"{caller} enabled consultation passed under caller policy.",
                    "providers_called": 1,
                },
                "disabled": {
                    "status": "pass",
                    "detail": f"{caller} disabled default path made zero provider calls.",
                    "providers_called": 0,
                },
                "denied": {
                    "status": "pass",
                    "detail": f"{caller} unauthorized request refused with zero provider calls.",
                    "providers_called": 0,
                },
            }
            for caller in ALLOWED_CALLERS
        },
    }


def _run_validator(path: Path, *, as_json: bool = False) -> subprocess.CompletedProcess[str]:
    cmd = [sys.executable, str(VALIDATOR), str(path)]
    if as_json:
        cmd.append("--json")
    return subprocess.run(cmd, capture_output=True, text=True, check=False)


def test_missing_caller_or_denied_case_blocks_closeout(tmp_path: Path) -> None:
    """Passing 8-caller control exits 0; removing any caller or any case fails non-zero."""
    full_payload = _make_complete_evidence()
    control_path = tmp_path / "control.json"
    control_path.write_text(json.dumps(full_payload, indent=2), encoding="utf-8")

    # Passing control: all 8 callers with enabled, disabled, and denied evidence.
    proc_ok = _run_validator(control_path, as_json=True)
    assert proc_ok.returncode == 0, proc_ok.stderr
    report_ok = json.loads(proc_ok.stdout)
    assert report_ok["ok"] is True
    assert report_ok["checked_callers"] == 8
    assert report_ok["errors"] == []

    # Removing one caller at a time must fail non-zero.
    for caller in ALLOWED_CALLERS:
        mutated = copy.deepcopy(full_payload)
        del mutated["callers"][caller]
        p = tmp_path / f"missing_caller_{caller}.json"
        p.write_text(json.dumps(mutated), encoding="utf-8")
        res = _run_validator(p, as_json=True)
        assert res.returncode != 0, f"expected failure when caller {caller!r} is missing"
        rep = json.loads(res.stdout)
        assert rep["ok"] is False
        assert any(caller in err for err in rep["errors"])

    # Removing one case (enabled, disabled, or denied) at a time must fail non-zero.
    for caller in ALLOWED_CALLERS:
        for case_name in REQUIRED_CASES:
            mutated = copy.deepcopy(full_payload)
            del mutated["callers"][caller][case_name]
            p = tmp_path / f"missing_{caller}_{case_name}.json"
            p.write_text(json.dumps(mutated), encoding="utf-8")
            res = _run_validator(p, as_json=True)
            assert res.returncode != 0, f"expected failure when {caller}.{case_name} is missing"
            rep = json.loads(res.stdout)
            assert rep["ok"] is False
            assert any(caller in err and case_name in err for err in rep["errors"])


def test_non_pass_nonzero_denied_calls_and_unknown_caller_fail(tmp_path: Path) -> None:
    """Validator rejects non-pass status, non-zero calls in disabled/denied, unknown callers, and bad JSON."""
    base = _make_complete_evidence()

    # Non-pass status on denied case
    bad_status = copy.deepcopy(base)
    bad_status["callers"]["trust-review"]["denied"]["status"] = "skip"
    p1 = tmp_path / "bad_status.json"
    p1.write_text(json.dumps(bad_status), encoding="utf-8")
    assert _run_validator(p1).returncode == 1

    # Non-zero provider calls in disabled case
    bad_calls = copy.deepcopy(base)
    bad_calls["callers"]["plan-execute"]["disabled"]["providers_called"] = 1
    p2 = tmp_path / "bad_calls.json"
    p2.write_text(json.dumps(bad_calls), encoding="utf-8")
    assert _run_validator(p2).returncode == 1

    # Unknown caller (e.g. trust-run instead of trust-review)
    bad_caller = copy.deepcopy(base)
    bad_caller["callers"]["trust-run"] = copy.deepcopy(base["callers"]["trust-review"])
    p3 = tmp_path / "bad_caller.json"
    p3.write_text(json.dumps(bad_caller), encoding="utf-8")
    assert _run_validator(p3).returncode == 1

    # Invalid JSON and missing file exit 2
    p4 = tmp_path / "corrupt.json"
    p4.write_text("{not-json", encoding="utf-8")
    assert _run_validator(p4).returncode == 2
    assert _run_validator(tmp_path / "does_not_exist.json").returncode == 2


def test_missing_or_invalid_provider_counts_fail(tmp_path: Path) -> None:
    """Every case requires an integer providers_called (0 for disabled/denied, 1..cap for enabled)."""
    base = _make_complete_evidence()

    # Omitting providers_called from any case fails non-zero
    for case_name in REQUIRED_CASES:
        mutated = copy.deepcopy(base)
        del mutated["callers"]["plan-builder"][case_name]["providers_called"]
        p = tmp_path / f"missing_count_{case_name}.json"
        p.write_text(json.dumps(mutated), encoding="utf-8")
        res = _run_validator(p, as_json=True)
        assert res.returncode == 1
        assert any("providers_called" in err for err in json.loads(res.stdout)["errors"])

    # Enabled case with 0 calls fails
    zero_enabled = copy.deepcopy(base)
    zero_enabled["callers"]["plan-builder"]["enabled"]["providers_called"] = 0
    p_zero = tmp_path / "zero_enabled.json"
    p_zero.write_text(json.dumps(zero_enabled), encoding="utf-8")
    assert _run_validator(p_zero).returncode == 1

    # Enabled case exceeding caller policy max_total_calls fails (plan-execute max=1)
    over_cap = copy.deepcopy(base)
    over_cap["callers"]["plan-execute"]["enabled"]["providers_called"] = 2
    p_over = tmp_path / "over_cap.json"
    p_over.write_text(json.dumps(over_cap), encoding="utf-8")
    assert _run_validator(p_over).returncode == 1

    # Boolean providers_called is rejected
    bool_count = copy.deepcopy(base)
    bool_count["callers"]["plan-execute"]["enabled"]["providers_called"] = True
    p_bool = tmp_path / "bool_count.json"
    p_bool.write_text(json.dumps(bool_count), encoding="utf-8")
    assert _run_validator(p_bool).returncode == 1
