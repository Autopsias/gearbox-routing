#!/usr/bin/env python3
"""review_packet_approvals.py — optional loader of the one client-approval parser.

Stdlib-only with zero hard imports of skills/plan-execute/scripts/*.
"""
from __future__ import annotations

import importlib.util
from pathlib import Path
from typing import Any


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
