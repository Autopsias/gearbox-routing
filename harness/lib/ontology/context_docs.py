"""Read forbidden bare words, glossary terms and ADR titles from CONTEXT docs for ontology discovery."""
from __future__ import annotations

import re
import subprocess
from pathlib import Path
from typing import Any

from lib.ontology import spec_extract as _spec
from lib.ontology.locator import _clean_git_env

_FORBIDDEN_BARE_RE = re.compile(
    r'["\']([A-Za-z][A-Za-z0-9_-]{1,30})["\'](?:\*\*)?\s+(?:is\s+forbidden(?:\s+bare)?|without\s+qualifier|alone\s+means)',
    re.IGNORECASE,
)
_GLOSSARY_TERM_RE = re.compile(r"^\*\*([A-Za-z][^*\n]{1,60})\*\*\s*(?:—|--|:)\s+(.+)$")
_CODE_RE = re.compile(r"`([^`]{2,45})`")


def _main_checkout_name(repo_root: Path) -> str:
    """Name the main checkout, not a worktree folder: the git common dir's parent."""
    proc = subprocess.run(
        ["git", "-C", str(repo_root), "rev-parse", "--path-format=absolute", "--git-common-dir"],
        capture_output=True, text=True, check=False, env=_clean_git_env(),
    )
    common = Path(proc.stdout.strip()) if proc.returncode == 0 and proc.stdout.strip() else None
    return common.parent.name if common is not None and common.name == ".git" else repo_root.name


def _collect_qualified_forms(lines: list[str], start_idx: int, term: str) -> list[str]:
    block = [lines[start_idx]]
    for j in range(start_idx + 1, min(len(lines), start_idx + 8)):
        if not lines[j].startswith(("  ", "\t")):
            break
        block.append(lines[j])
    # Pair ** markers by position: a regex over "**lead-in.** Always qualify: **X**" pairs the wrong markers.
    bold = [s.strip() for seg in block for s in seg.split("**")[1::2]]
    code = [s.strip() for seg in block for s in _CODE_RE.findall(seg) if term in s.lower()]
    forms = [
        cand for cand in bold + code
        if cand and len(cand) <= 45 and cand.strip("\"'").lower() != term and "forbidden" not in cand.lower() and not cand.endswith(":")
    ]
    return list(dict.fromkeys(forms))


def _parse_context_doc(repo_root: Path, relpath: str, bare_words: list[dict[str, Any]], seen: set[str], glossary: list[dict[str, str]]) -> None:
    if (text := _spec.read_contained_text(repo_root, relpath)) is None:
        return
    lines = text.splitlines()
    for idx, line in enumerate(lines, start=1):
        stripped = line.strip()
        if m := _FORBIDDEN_BARE_RE.search(stripped):
            term = m.group(1).lower()
            if term not in seen:
                seen.add(term)
                bare_words.append({"term": term, "allowed_qualified_forms": _collect_qualified_forms(lines, idx - 1, term), "canonical_source": f"{relpath}:{idx}", "status": "draft"})
        elif gm := _GLOSSARY_TERM_RE.match(stripped):
            glossary.append({"term": gm.group(1).strip(), "canonical_source": f"{relpath}:{idx}"})


def _scan_context_and_adrs(repo_root: Path, relpaths: list[str]) -> tuple[list[dict[str, Any]], list[dict[str, str]], list[dict[str, str]], str | None]:
    bare_words: list[dict[str, Any]] = []
    seen_terms: set[str] = set()
    glossary_terms: list[dict[str, str]] = []
    adr_titles: list[dict[str, str]] = []
    glossary_path: str | None = None
    for relpath in relpaths:
        fname = Path(relpath).name
        if fname in ("CONTEXT.md", "CONTEXT-MAP.md"):
            glossary_path = relpath if (glossary_path is None or fname == "CONTEXT.md") else glossary_path
            _parse_context_doc(repo_root, relpath, bare_words, seen_terms, glossary_terms)
        elif relpath.startswith("docs/adr/") and relpath.endswith(".md"):
            if (text := _spec.read_contained_text(repo_root, relpath)) is None:
                continue
            for idx, line in enumerate(text.splitlines(), start=1):
                if line.startswith("# "):
                    adr_titles.append({"title": line[2:].strip(), "canonical_source": f"{relpath}:{idx}"})
                    break
    return bare_words, glossary_terms, adr_titles, glossary_path
