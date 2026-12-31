#!/usr/bin/env python3
"""review_packet_approvals.py — optional loader of the one client-approval parser.

Stdlib-only with zero hard imports of skills/plan-execute/scripts/*.
"""
from __future__ import annotations

import importlib.util
import re
from pathlib import Path
from typing import Any


def own_client_names(path: Path | None = None) -> tuple[str, ...]:
    """The user's own client names, one per line, from a file that no update replaces (/council reads it too).

    A file that exists but cannot be read, or a name that the byte scan cannot find, raises:
    a review must not run with a part of the list."""
    path = path or Path.home() / ".claude" / "client-names.txt"
    try:
        text = path.read_text(encoding="utf-8-sig")
    except FileNotFoundError:
        if path.is_symlink():  # a broken link is not "no list"
            raise
        return ()
    names = [line.split("#", 1)[0].strip() for line in text.splitlines()]
    for name in filter(None, names):
        if not re.fullmatch(r"[A-Za-z0-9 .,&'+@_-]+", name):
            raise ValueError(f"{path}: {name!r} has a letter that the file scan cannot match. Write only the part "
                             "of the name with plain letters, for example 'chnica' for 'T\u00e9chnica'")
    return tuple(filter(None, names))


def load_client_approvals() -> Any | None:
    """Load the ONE approval parser from this skill's own install root, else from ~/.claude (Codex and Antigravity
    run a copy of this skill that has no plan-execute beside it). Never from a reviewed repository.

    Soft on purpose (this skill also runs alone): without the parser, no client is approved."""
    for root in (Path(__file__).resolve().parents[3], (Path.home() / ".claude").resolve()):
        path = root / "skills" / "plan-execute" / "scripts" / "ssot_policy.py"
        try:
            if not path.resolve(strict=True).is_relative_to(root):
                continue
            spec = importlib.util.spec_from_file_location("_opt_client_approvals", path)
            if spec is None or spec.loader is None:
                continue
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
        except (ImportError, OSError, SyntaxError):
            continue
        if hasattr(mod, "client_blocked_terms"):
            return mod
    return None
