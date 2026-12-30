#!/usr/bin/env python3
"""Write plan files the way the repo pre-commit hooks require.

Split out of build_plan.py to keep it under its size baseline.
"""
import os
import shlex
from pathlib import Path


def clean_text(text):
    """`text` with no trailing whitespace on any line and one final newline.

    Repo pre-commit hooks (trailing-whitespace, end-of-file-fixer) rewrite any plan
    file that breaks those rules and block the commit, so every plan commit failed once.
    The PLAN.html render applies it too, so a re-render (plan_mutate's drift check)
    matches the page on disk byte for byte.
    """
    lines = [line.rstrip() for line in text.split("\n")]
    return "\n".join(lines).rstrip("\n") + "\n"


def write_clean_text(path, text):
    Path(path).write_text(clean_text(text))


def open_hint(plan_html: Path) -> str:
    """The command that opens the plan page, on its own line, when an Orca terminal runs the build.
    Said here because sessions missed the same step in the reference file (7 sessions)."""
    if not os.environ.get("ORCA_TERMINAL_HANDLE"):
        return ""
    opener = Path(__file__).resolve().with_name("open_plan_orca.py")
    return f"\nWhen the plan is final, open it: python3 {shlex.quote(str(opener))} {shlex.quote(str(plan_html.resolve()))}"
