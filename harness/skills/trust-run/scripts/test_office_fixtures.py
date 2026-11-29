"""Run the Office Trust Layer `fixture_*.py` scripts under pytest.

The scripts are standalone (exit 0 = pass) and not named `test_*`, so pytest collected
none of them. Each runs here as its own process, from a throwaway copy of the skills
tree (several write next to their own file), with an empty HOME.

An optional third-party package that is absent skips that one script. Anything else
non-zero fails. `fixture_recalc.py` also needs SKILLS_ROOT (the external xlsx skill)
and skips without it.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
FIXTURES = sorted(p.relative_to(ROOT).as_posix() for p in ROOT.glob("skills/*/tests/fixture_*.py"))
SKILLS = sorted({f.split("/")[1] for f in FIXTURES} | {"trust-review", "trust-run"})

OPTIONAL = {"openpyxl", "docx", "pptx", "reportlab", "img2pdf", "PIL", "pypdf", "markitdown"}

# Scripts that catch the ImportError themselves, so no traceback names the package.
SELF_REPORTED = {
    "FAIL markitdown: binary not on PATH": "markitdown",
    "FAIL pptx-notes: python-pptx not importable": "pptx",
    "FAIL DA-03: could not open rendered deck: No module named 'pptx'": "pptx",
}

# The floor: these need only the standard library, so a skip here is a failure.
NEVER_SKIP = {f"skills/{path}.py" for path in (
    "deck-architect/tests/fixture_deck_binding_guard",
    "document-doctor/tests/fixture_doc_trust_review",
    "document-doctor/tests/fixture_document_verdict",
    "office-source-packet/tests/fixture_source_packet",
    "office-update/tests/fixture_claim_identity",
    "office-update/tests/fixture_diff_reverification",
    "office-update/tests/fixture_migration_gate",
    "office-update/tests/fixture_office_update",
    "office-update/tests/fixture_surface_adapters",
    "workbook-doctor/tests/fixture_doc_loop_cli_surface",
)}


def _missing_optional(returncode: int, out: str) -> str | None:
    """The reason to skip, or None when the exit code stands."""
    if returncode == 0:
        # Some scripts skip themselves with exit 0; do not count that as a pass.
        own = re.search(r"^SKIP\b.*", out, re.M)
        return own.group(0) if own else None
    if "AssertionError" in out:
        return None
    # A later error is the real failure, even after a missing-package message.
    raised = re.findall(r"^(?:\w+\.)*(\w+(?:Error|Exception))\b", out, re.M)
    if raised and raised[-1] not in ("ModuleNotFoundError", "ImportError"):
        return None
    for name in re.findall(r"ModuleNotFoundError: No module named '([\w.]+)'", out):
        if name.split(".")[0] in OPTIONAL:
            return f"optional dep missing: {name.split('.')[0]}"
    for report, name in SELF_REPORTED.items():
        if report in out:
            return f"optional dep missing: {name}"
    return None


def test_all_fixtures_discovered():
    assert len(FIXTURES) >= 27
    assert NEVER_SKIP <= set(FIXTURES)


@pytest.mark.parametrize(
    ("returncode", "out", "skips"),
    [
        (1, "ModuleNotFoundError: No module named 'openpyxl'", True),
        (1, "child stderr: ModuleNotFoundError: No module named 'docx.shared'\nFAIL x", True),
        (0, "SKIP fixture_x: pypdf unavailable", True),
        (1, "ModuleNotFoundError: No module named 'claim_identity'", False),
        (1, "SyntaxError: invalid syntax", False),
        (1, "AssertionError\nModuleNotFoundError: No module named 'openpyxl'", False),
        (0, "PASS", False),
        (1, "ModuleNotFoundError: No module named 'openpyxl'\nTraceback (most recent call last):\n"
            "RuntimeError: output document is invalid", False),
        (1, "FAIL markitdown: binary not on PATH\nValueError: bad cell", False),
    ],
)
def test_skip_rule(returncode, out, skips):
    assert (_missing_optional(returncode, out) is not None) is skips


@pytest.mark.parametrize("fixture", FIXTURES)
def test_office_fixture(fixture: str, tmp_path: Path):
    if fixture.endswith("/fixture_recalc.py") and not os.environ.get("SKILLS_ROOT"):
        pytest.skip("needs SKILLS_ROOT: the external xlsx skill and LibreOffice")
    for skill in SKILLS:
        shutil.copytree(ROOT / "skills" / skill, tmp_path / "skills" / skill,
                        ignore=shutil.ignore_patterns("__pycache__"))
    home, work = tmp_path / "home", tmp_path / "work"
    home.mkdir()
    work.mkdir()
    env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
    env.update(HOME=str(home), TMPDIR=str(work), PYTHONDONTWRITEBYTECODE="1",
               # console scripts (markitdown) installed beside this interpreter
               PATH=os.pathsep.join([os.path.dirname(sys.executable), env.get("PATH", "")]))
    proc = subprocess.run([sys.executable, str(tmp_path / fixture)], cwd=work, env=env,
                          capture_output=True, text=True, timeout=300, check=False)
    out = proc.stdout + proc.stderr
    reason = _missing_optional(proc.returncode, out)
    if reason:
        assert fixture not in NEVER_SKIP, f"stdlib-only fixture skipped: {reason}"
        pytest.skip(reason)
    assert proc.returncode == 0, out[-4000:]
