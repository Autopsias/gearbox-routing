"""An ordinary commit error goes back to the session: reports of real halts that were called "unknown"."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import commit_preflight as cpf  # noqa: E402


@pytest.mark.parametrize("check_id,report,want", [
    # Texts of real halts, 2026-12-21 to 2026-12-27: each stopped a plan as "unknown", hard stop.
    ("check_types", "BLOCK scripts/a.py: 1 x unresolved-import (baseline 0)\n115 diagnostics, 1 (file, rule) pairs over baseline, 0 under\n", ("check_types", True)),
    ("ruff", "E731 Do not assign a `lambda` expression, use a `def`\n   --> tests/a.py:188:5\n\nFound 1 error.\n", ("ruff", True)),
    ("ruff", "error: Failed to parse pyproject.toml\n", ("unknown", False)),
    ("ruff", "E731 Do not assign a `lambda` expression\nlicense_guard: FAIL\n", ("unknown", False)),
    ("ruff", "E731 Do not assign a `lambda` expression\nchecker exited -9\n", ("missing_checker_or_tool_crash", False)),
])
def test_a_plain_violation_goes_back_to_the_session(check_id, report, want):
    got = cpf._record_check(check_id, 1, report, "")
    assert got and (got["check_id"], got["repairable"]) == want, got


def test_a_failed_test_file_is_named_and_not_unknown():
    got = cpf.classify_commit_failure(
        "FAILED skills/x/test_safe_json_adoption.py::test_every_json_reader\n=== 1 failed, 57 passed in 2.02s ===\n"
        "COMMIT BLOCKED: test_safe_json_adoption - a JSON reader does not use safe_json.\n", "")
    assert (got["check_id"], got["repairable"]) == ("test_safe_json_adoption", True), got


def test_a_credential_before_punctuation_is_hidden():
    secret = "Zk9" + "qT4vX7mB2nR8sW5y" * 2
    assert secret not in str(cpf.classify_commit_failure(f"ERROR: gitleaks found {secret}.\n", ""))
