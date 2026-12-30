"""Git worktree root discovery, path canonicalization, and secret/sensitive path matching.

Re-exported through `auto_policy.py` so policy reads always anchor to the verified
non-linked main checkout root and nested linked worktrees cannot bypass root-anchored globs.
"""

from __future__ import annotations

from fnmatch import fnmatchcase
import os
from pathlib import Path, PurePosixPath
import posixpath
import stat
import subprocess
from typing import Any

SECRET_PATH_PATTERNS: tuple[str, ...] = (
    ".env", ".env.*", "*.pem", "*.key", "*.p12", "*.pfx",
    "id_rsa*", "id_ed25519*", "*credentials*", "*secret*",
    ".aws/*", ".ssh/*", ".netrc",
)

# Self-permission and policy files that --auto must never modify silently.
# High-leverage source paths (hooks/*, githooks/*, .github/workflows/*,
# scripts/gearbox*, model-routing.yaml, and .claude/sensitive-paths.txt entries)
# stay in sensitive_paths.py where they raise review depth to medium + adversarial-review.
HARD_RESTRICTED_PATTERNS: tuple[str, ...] = (
    "settings.json",
    "settings.local.json",
    ".claude/settings.json",
    ".claude/settings.local.json",
    ".claude/sensitive-paths.txt",
)


def _git_stdout(cwd: Path, *args: str) -> str | None:
    try:
        proc = subprocess.run(
            ["git", "-C", str(cwd), *args],
            capture_output=True, text=True, timeout=30, check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return proc.stdout if proc.returncode == 0 else None


def resolve_main_checkout_root(path: str | Path | None) -> Path | None:
    """Resolve verified non-linked main checkout root via `git rev-parse --git-common-dir`."""
    if not isinstance(path, (str, Path)):
        return None
    try:
        target = Path(path)
        cwd = target if target.is_dir() else target.parent
        if not cwd.exists():
            return None
    except OSError:
        return None
    out = _git_stdout(cwd, "rev-parse", "--git-common-dir")
    if not out or not out.strip():
        return None
    raw = Path(out.strip())
    common = (raw if raw.is_absolute() else (cwd / raw)).resolve()
    if common.name != ".git":
        return None
    main_root = common.parent
    try:
        st = os.lstat(main_root / ".git")
    except OSError:
        return None
    return main_root if stat.S_ISDIR(st.st_mode) and (main_root / ".git").resolve() == common else None


def _plan_checkout_root(plan_dir: str | Path | None) -> Path | None:
    if not isinstance(plan_dir, (str, Path)):
        return None
    try:
        target = Path(plan_dir)
        cwd = target if target.is_dir() else target.parent
        top = _git_stdout(cwd, "rev-parse", "--show-toplevel") if cwd.exists() else None
        return Path(top.strip()).resolve() if top and top.strip() else None
    except OSError:
        return None


def _checkout_roots(main_root: Path, base_roots: tuple[Path, ...]) -> tuple[Path, ...] | None:
    """Discover all git checkout/worktree roots for the repo, sorted deepest path first."""
    out = _git_stdout(main_root, "worktree", "list", "--porcelain")
    if out is None:
        return None
    roots: set[Path] = set(base_roots)
    for line in out.splitlines():
        if line.startswith("worktree "):
            wt_raw = line[len("worktree "):].strip()
            if wt_raw:
                try:
                    roots.add(Path(wt_raw).resolve())
                except OSError:
                    pass
    return tuple(sorted(roots, key=lambda r: (len(r.parts), len(str(r))), reverse=True))


def resolve_root_context(
    plan_dir: str | Path | None, tree: str | Path | None = None,
) -> tuple[tuple[Path, ...], tuple[Path, ...]] | None:
    """Resolve `(all_roots, base_roots)` once; None (fail closed) when git cannot name a checkout.

    `tree` is the worktree the paths were read from. A link that exists only there is invisible from
    the main and plan checkouts, so every caller that knows its tree must pass it (PR 732 regression).
    """
    main_root = resolve_main_checkout_root(plan_dir)
    if main_root is None:
        return None
    tops = [_plan_checkout_root(p) for p in ((plan_dir,) if tree is None else (plan_dir, tree))]
    if tree is not None and tops[1] != Path(tree).resolve():
        return None  # a removed worktree: git answers with the checkout AROUND it
    base_roots = tuple(dict.fromkeys([main_root, *(t for t in tops if t is not None)]))
    all_roots = _checkout_roots(main_root, base_roots)
    return None if None in tops or not all_roots else (all_roots, base_roots)


def _rels_for_resolved(cand: Path, roots: tuple[Path, ...]) -> list[str] | None:
    """The path inside each checkout that holds it, deepest checkout first."""
    rels: list[str] = []
    for root in roots:
        if cand.is_relative_to(root):
            rel = cand.relative_to(root).as_posix()
            if rel in {"", "."}:
                return None
            rels.append(rel)
    return rels if rels else None


def _resolve_under_roots(
    text: str,
    roots: tuple[Path, ...],
    base_roots: tuple[Path, ...] | None = None,
) -> list[list[str]] | None:
    out: list[list[str]] = []
    for root in base_roots or roots:
        try:
            rels = _rels_for_resolved((root / text).resolve(), roots)
        except (OSError, RuntimeError):
            return None
        if rels is None:
            return None
        out.append(rels)
    return out


def _lexical_rels_for_abs(text: str, roots: tuple[Path, ...]) -> list[str] | None:
    lex = Path(posixpath.normpath(text))
    root_set = set(roots)
    rels: list[str] = []
    for anc in lex.parents:
        try:
            anc_res = anc.resolve()
        except (OSError, RuntimeError):
            return None
        if anc_res in root_set:
            rels.append(lex.relative_to(anc).as_posix())
    return rels if rels else None


def _canonicalize_rel_paths(
    raw: Any,
    roots: tuple[Path, ...],
    base_roots: tuple[Path, ...] | None = None,
) -> tuple[tuple[str, ...], tuple[str, ...]] | None:
    """`(own, outer)`: names inside the file's own checkout, and names seen from a checkout around it."""
    if not isinstance(raw, str) or not raw.strip() or raw != raw.strip() or "\x00" in raw or "\\" in raw:
        return None  # outer spaces: the check would read another file than the one git names
    if raw.startswith('"') or raw.endswith('"'):
        return None
    text = raw
    if text.startswith("/"):
        try:
            cand = Path(text).resolve()
        except (OSError, RuntimeError):
            return None
        lex_rels = _lexical_rels_for_abs(text, roots)
        res_rels = _rels_for_resolved(cand, roots)
        if not lex_rels or not res_rels:
            return None
        return (lex_rels[0], res_rels[0]), (*lex_rels[1:], *res_rels[1:])
    norm = posixpath.normpath(text)
    if norm in {"", ".", ".."} or norm.startswith("../") or norm.startswith("/"):
        return None
    resolved = _resolve_under_roots(text, roots, base_roots=base_roots)
    if resolved is None:
        return None
    return (norm, *(rels[0] for rels in resolved)), tuple(r for rels in resolved for r in rels[1:])


def _matches_secret_pattern(norm_path: str, *, whole: bool = True) -> bool:
    """`whole=False` skips the name patterns on the folders: a worktree called `secret-scan` is no secret."""
    low, base_low = norm_path.lower(), PurePosixPath(norm_path).name.lower()
    probe = f"{low}/_"
    for pat in SECRET_PATH_PATTERNS:
        p = pat.lower()
        if "/" in p:
            if fnmatchcase(low, p) or fnmatchcase(low, f"*/{p}"):
                return True
            if p.endswith(("/*", "/**")) and (fnmatchcase(probe, p) or fnmatchcase(probe, f"*/{p}")):
                return True
        elif fnmatchcase(base_low, p) or (whole and fnmatchcase(low, p)):
            return True
    return False


def _matches_sensitive_pattern(norm_path: str, patterns: tuple[str, ...]) -> bool:
    low = norm_path.lower()
    probe = f"{low}/_"
    for pat in patterns:
        p = pat.lower()
        if fnmatchcase(low, p):
            return True
        if p.endswith(("/*", "/**")) and fnmatchcase(probe, p):
            return True
    return False


def _matches_any_pattern(cands: tuple[tuple[str, ...], tuple[str, ...]], patterns: tuple[str, ...]) -> bool:
    own, outer = cands
    return (any(_matches_secret_pattern(c) for c in own)
            or any(_matches_secret_pattern(c, whole=False) for c in outer)
            or any(_matches_sensitive_pattern(c, patterns) for c in own + outer))


def _existing_dirs_for_path(
    text: str,
    roots: tuple[Path, ...],
    base_roots: tuple[Path, ...] | None = None,
) -> list[Path]:
    if text.startswith("/"):
        p = Path(text)
        return [p] if p.is_dir() else []
    return [root / text for root in (base_roots or roots) if (root / text).is_dir()]


def _screen_directory(dir_path: Path, roots: tuple[Path, ...], patterns: tuple[str, ...]) -> bool:
    """Walk `dir_path` recursively; return True (block) on restricted descendants, escapes, cycles, or errors."""
    try:
        visited: set[Path] = {dir_path.resolve(strict=True)}
    except (OSError, RuntimeError):
        return True
    stack: list[Path] = [dir_path]
    while stack:
        try:
            entries = list(stack.pop().iterdir())
        except OSError:
            return True
        for entry in entries:
            cands = _canonicalize_rel_paths(str(entry), roots)
            if cands is None or _matches_any_pattern(cands, patterns):
                return True
            if entry.is_dir():
                try:
                    entry_res = entry.resolve(strict=True)
                except (OSError, RuntimeError):
                    return True
                if entry_res in visited:
                    return True
                visited.add(entry_res)
                stack.append(entry)
    return False


_UNSET: Any = object()


def _path_is_restricted(
    raw: Any,
    roots: tuple[Path, ...],
    patterns: tuple[str, ...],
    base_roots: tuple[Path, ...] | None = None,
) -> bool:
    cands = _canonicalize_rel_paths(raw, roots, base_roots=base_roots)
    if cands is None or _matches_any_pattern(cands, patterns):
        return True
    text = raw.strip()
    dirs = _existing_dirs_for_path(text, roots, base_roots=base_roots)
    if text.endswith("/") and not dirs:
        return True
    return any(_screen_directory(d, roots, patterns) for d in dirs)


def find_restricted_or_secret_paths(
    paths: Any,
    plan_dir: str | Path | None,
    *,
    tree: str | Path | None = None,
    root_context: Any = _UNSET,
) -> list[str] | None:
    """Return matching secret/self-permission paths, or None on fail-closed resolution/input error."""
    if not isinstance(paths, (list, tuple, set)):
        return None
    ctx = resolve_root_context(plan_dir, tree) if root_context is _UNSET else root_context
    if ctx is None:
        return None
    all_roots, base_roots = ctx
    return [
        str(raw)
        for raw in paths
        if _path_is_restricted(raw, all_roots, HARD_RESTRICTED_PATTERNS, base_roots=base_roots)
    ]


def is_restricted_or_secret_path(
    paths: Any,
    plan_dir: str | Path | None,
    *,
    tree: str | Path | None = None,
    root_context: Any = _UNSET,
) -> bool:
    """True if any path hits `SECRET_PATH_PATTERNS` or `HARD_RESTRICTED_PATTERNS`; fails closed."""
    hits = find_restricted_or_secret_paths(paths, plan_dir, tree=tree, root_context=root_context)
    return hits is None or bool(hits)


def auto_commit_warning(manifest: dict, statuses: dict, plan_dir: str | Path) -> dict:
    """Under `--auto`, name every open session whose declared files auto mode will refuse to commit."""
    from touch_guard import declared_paths  # noqa: PLC0415

    touches = {i.get("id"): i.get("touches") for i in manifest.get("items") or []}
    root_context = resolve_root_context(plan_dir)
    refused = {}
    for session in manifest.get("sessions") or []:
        if statuses.get(session["id"]) in ("DONE", "DEFERRED", "WONTFIX"):
            continue
        paths = [p for item in session.get("items") or [] for p in declared_paths(touches.get(item) or "")[0]]
        hits = find_restricted_or_secret_paths(paths, plan_dir, root_context=root_context) if paths else []
        if hits is None or hits:
            refused[session["id"]] = hits or ["(could not check the declared files)"]
    if not refused:
        return {}
    return {"auto_commit_refusals": refused,
            "auto_commit_hint": "auto mode will refuse to commit these files: ask the owner BEFORE the first dispatch"}
