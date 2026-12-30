"""Unit tests for validate_spec.py multi-operand `bash -n` refusal."""
import json
import subprocess
import sys
from copy import deepcopy
from pathlib import Path

import pytest

SCRIPTS_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS_DIR))
import validate_spec  # noqa: E402
from schema_check_harness import BASE, sess  # noqa: E402


@pytest.mark.parametrize(
    "cmd",
    [
        "bash -n apps/api/fastapi-startup.sh apps/api/mcp-startup.sh",
        "bash -n -x a.sh b.sh",
        "echo ok && bash -n a.sh b.sh",
        "sh -n /dev/null /does-not-exist",
        "Run `zsh -n scripts/one.sh scripts/two.sh`, then pytest.",
    ],
)
def test_validate_shell_syntax_checks_refuses_multi_operand_in_prompt(cmd):
    spec = deepcopy(BASE)
    sess(spec, "s01")["prompt"] = f"Check scripts:\n{cmd}\n"
    with pytest.raises(ValueError, match=r"s01 prompt runs multi-operand.*bash -n a\.sh && bash -n b\.sh"):
        validate_spec.validate_shell_syntax_checks(spec)


def test_validate_shell_syntax_checks_refuses_multi_operand_in_verify_checks():
    spec = deepcopy(BASE)
    sess(spec, "s01")["verify"] = {
        "gates": ["code-review-gate"],
        "checks": [
            {
                "name": "startup-syntax",
                "evidence_path": "_evidence/s01/syntax.txt",
                "assert": "bash -n apps/api/fastapi-startup.sh apps/api/mcp-startup.sh passes",
            }
        ],
    }
    with pytest.raises(ValueError, match=r"s01 verify\.checks\[0\] runs multi-operand"):
        validate_spec.validate_shell_syntax_checks(spec)


@pytest.mark.parametrize(
    "cmd",
    [
        "bash -n apps/api/fastapi-startup.sh && bash -n apps/api/mcp-startup.sh",
        "bash -n a.sh && bash -n b.sh",
        "bash -n -x foo.sh",
        'bash -n "$f" 2>/dev/null',
        "bash -n foo.sh | head",
        "Run bash -n on them plus scripts/tests/*.sh",
    ],
)
def test_validate_shell_syntax_checks_allows_valid_single_operand(cmd):
    spec = deepcopy(BASE)
    sess(spec, "s01")["prompt"] = f"Check scripts:\n{cmd}\n"
    validate_spec.validate_shell_syntax_checks(spec)


def test_validate_spec_cli_refuses_multi_operand_and_accepts_split(tmp_path):
    bad_spec = deepcopy(BASE)
    sess(bad_spec, "s01")["prompt"] = "Run bash -n apps/api/fastapi-startup.sh apps/api/mcp-startup.sh."
    bad_path = tmp_path / "bad.json"
    bad_path.write_text(json.dumps(bad_spec), encoding="utf-8")
    res_bad = subprocess.run(
        [sys.executable, str(SCRIPTS_DIR / "validate_spec.py"), str(bad_path)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert res_bad.returncode == 1
    assert "multi-operand" in res_bad.stderr

    good_spec = deepcopy(BASE)
    sess(good_spec, "s01")["prompt"] = (
        "Run bash -n apps/api/fastapi-startup.sh && bash -n apps/api/mcp-startup.sh."
    )
    good_path = tmp_path / "good.json"
    good_path.write_text(json.dumps(good_spec), encoding="utf-8")
    res_good = subprocess.run(
        [sys.executable, str(SCRIPTS_DIR / "validate_spec.py"), str(good_path)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert res_good.returncode == 0, res_good.stderr
    assert "OK:" in res_good.stdout
