"""Warn when the land review surface holds data files main does not exclude.

On 2026-12-06, 34 test-fixture files (.xml, .txt, .exit) under
``skills/repo-health/scripts/proof_fixtures/`` inflated the land review surface
to 56 files while the reviewer read 15-18 code files, causing 3 consecutive
INDETERMINATE verdicts under ``llm_review_gate.surface_attested`` (slack
``max(2, int(expected * 0.34))``).

Owner pick: this guard only WARNS — it never removes a path from
the review surface or mutates its input.
"""

from __future__ import annotations

import re
from pathlib import PurePosixPath

from worktree import git

DATA_EXTENSIONS = frozenset({".xml", ".txt", ".exit", ".csv", ".ndjson", ".log", ".snap"})
FIXTURE_DIRS = frozenset({"fixtures", "proof_fixtures"})
MAX_PATHS = 20
FIX_HINT = "Add the folder to `.review-exclude` on main in a separate PR, then run `land` again."


def _norm(path: str) -> str:
    """Drop leading ``./`` prefixes without stripping leading dots from dotfiles."""
    return re.sub(r"^(\./)+", "", str(path).strip())


def _norm_prefixes(base_excludes) -> list[str]:
    out = []
    for raw in base_excludes or ():
        s = _norm(raw)
        if not s or s.startswith("#"):
            continue
        s = s.rstrip("/")
        if s:
            out.append(s)
    return out


def _is_covered(norm_path: str, prefixes: list[str]) -> bool:
    """Whole-component prefix match (``skills/x`` never swallows ``skills/xy``)."""
    return any(norm_path == pre or norm_path.startswith(pre + "/") for pre in prefixes)


def _is_data_file(norm_path: str) -> bool:
    """True when the path has a data extension anywhere or sits under a fixture folder."""
    p = PurePosixPath(norm_path)
    if p.suffix.lower() in DATA_EXTENSIONS:
        return True
    return any(part in FIXTURE_DIRS for part in p.parts[:-1])


def uncovered(surface, base_excludes) -> list[str]:
    """Return surface paths that look like data and are not covered by ``base_excludes``.

    Never mutates ``surface``.
    """
    prefixes = _norm_prefixes(base_excludes)
    return [f for f in surface if (np := _norm(f)) and _is_data_file(np) and not _is_covered(np, prefixes)]


def base_excludes(cwd: str, base: str) -> list[str]:
    """Read ``.review-exclude`` path prefixes from ``base`` (never the plan branch)."""
    rc, out, _ = git(["show", f"{base}:.review-exclude"], cwd)
    if rc != 0:
        return []
    return [x.strip() for x in out.splitlines() if x.strip() and not x.lstrip().startswith("#")]


def directive_payload(paths, *, limit: int = MAX_PATHS) -> dict:
    """Shape ``uncovered_data_files`` for the ``invoke-skill`` directive."""
    items = list(paths)
    payload = {"count": len(items), "paths": items[:limit]}
    if items:
        payload["fix"] = FIX_HINT
    return payload
