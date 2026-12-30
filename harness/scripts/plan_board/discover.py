"""Multi-root repository and plan discovery with git worktree deduplication.

Scans configured roots at depth 0..2, resolves git common-dir identity in pure
Python (with git rev-parse fallback), inspects registered linked worktrees via
``git worktree list --porcelain -z``, and retains every validated plan copy per
``(common_dir, slug)`` while populating ``BoardSnapshot.repos`` for every
discovered repository (including repos with zero plans).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
import json
import os
from pathlib import Path
from typing import Any

from ._fast_status import stat_token
from .model import RepoInfo

DEFAULT_ROOTS: tuple[str, ...] = (
    "~/code",
    "~/projects",
    "~/src",
    "~/orca/workspaces",
)
DEFAULT_CONFIG_PATH: Path = Path("~/.gearbox-state/plan-board/config.json").expanduser()
PRUNE_DIR_NAMES: frozenset[str] = frozenset({
    ".git",
    ".plan-worktrees",
    "node_modules",
    ".venv",
})


@dataclass(frozen=True)
class DiscoveredCopy:
    """One validated ``_plans/<slug>/manifest.json`` copy on disk."""

    slug: str
    plan_dir: str
    checkout_root: str
    canonical_primary_repo_root: str
    repo_id: str
    common_dir: str | None
    is_primary: bool
    worktree_name: str | None = None


@dataclass
class PlanGroup:
    """All validated copies sharing one ``(common_dir_or_root, slug)`` identity."""

    slug: str
    canonical_primary_repo_root: str
    repo_id: str
    common_dir: str | None
    copies: list[DiscoveredCopy] = field(default_factory=list)
    primary_plan_dir: str | None = None


def _clean_git_env() -> dict[str, str]:
    """Return environment stripped of inherited GIT_* variables."""
    return {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}


def load_board_config(
    config_path: Path | None = None,
) -> tuple[dict[str, Any], list[str]]:
    """Load optional ``~/.gearbox-state/plan-board/config.json`` without crashing."""
    path = DEFAULT_CONFIG_PATH if config_path is None else Path(config_path).expanduser()
    if not path.is_file():
        return {}, []
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return {}, [f"config unreadable ({path}): {exc}"]
    if not isinstance(raw, dict):
        return {}, [f"config is not a JSON object ({path})"]
    return raw, []


def _extract_aliases(config: Mapping[str, Any]) -> dict[str, str]:
    raw = config.get("repo_aliases")
    if not isinstance(raw, Mapping):
        raw = config.get("aliases")
    if not isinstance(raw, Mapping):
        return {}
    return {
        str(k).strip().lower(): str(v).strip().lower()
        for k, v in raw.items()
        if isinstance(k, str) and isinstance(v, str) and k.strip() and v.strip()
    }


def normalize_repo_id(
    name_or_path: str,
    aliases: Mapping[str, str] | None = None,
) -> str:
    """Normalize a repo path or name to case-insensitive canonical repo_id."""
    cleaned = name_or_path.rstrip("/\\")
    base = os.path.basename(cleaned) if ("/" in cleaned or "\\" in cleaned) else cleaned
    key = base.strip().lower()
    if aliases:
        return aliases.get(key, key)
    return key


def _resolve_common_dir_pure_python(repo_dir: Path) -> str | None:
    dot_git = repo_dir / ".git"
    if dot_git.is_dir():
        return os.path.realpath(dot_git)
    if not dot_git.is_file():
        return None
    try:
        text = dot_git.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    gitdir_raw: str | None = None
    for line in text.splitlines():
        if line.startswith("gitdir:"):
            gitdir_raw = line.split(":", 1)[1].strip()
            break
    if not gitdir_raw:
        return None
    gitdir_path = Path(gitdir_raw) if os.path.isabs(gitdir_raw) else (repo_dir / gitdir_raw)
    commondir_file = gitdir_path / "commondir"
    if commondir_file.is_file():
        try:
            cd_raw = commondir_file.read_text(encoding="utf-8", errors="replace").strip()
        except OSError:
            return None
        if cd_raw:
            cd_path = Path(cd_raw) if os.path.isabs(cd_raw) else (gitdir_path / cd_raw)
            return os.path.realpath(cd_path)
    return os.path.realpath(gitdir_path) if gitdir_path.exists() else None


def _resolve_common_dir_git(repo_dir: Path) -> str | None:
    import subprocess

    env = _clean_git_env()
    for args in (
        ["git", "-C", str(repo_dir), "rev-parse", "--path-format=absolute", "--git-common-dir"],
        ["git", "-C", str(repo_dir), "rev-parse", "--git-common-dir"],
    ):
        try:
            proc = subprocess.run(
                args, capture_output=True, text=True, timeout=10, check=False, env=env,
            )
        except (OSError, subprocess.SubprocessError):
            return None
        if proc.returncode == 0 and proc.stdout.strip():
            out = proc.stdout.strip()
            target = out if os.path.isabs(out) else os.path.join(str(repo_dir), out)
            return os.path.realpath(target)
    return None


def resolve_common_dir(repo_dir: Path) -> str | None:
    """Resolve canonical git common-dir in pure Python, with git CLI fallback."""
    if not (repo_dir / ".git").exists():
        return None
    resolved = _resolve_common_dir_pure_python(repo_dir)
    if resolved is not None:
        return resolved
    return _resolve_common_dir_git(repo_dir)


def _list_git_worktrees_pure_python(common_dir: str) -> list[tuple[str, bool]] | None:
    """Resolve registered worktrees from ``<common_dir>/worktrees/*/gitdir`` without spawning git."""
    if os.path.basename(common_dir) != ".git":
        return None
    entries: list[tuple[str, bool]] = [(os.path.realpath(os.path.dirname(common_dir)), False)]
    wt_root = Path(common_dir) / "worktrees"
    if not wt_root.is_dir():
        return entries
    try:
        wt_dirs = sorted(os.scandir(wt_root), key=lambda e: e.name)
    except OSError:
        return None
    for ent in wt_dirs:
        if not ent.is_dir(follow_symlinks=False):
            continue
        gd_file = Path(ent.path) / "gitdir"
        try:
            raw = gd_file.read_text(encoding="utf-8", errors="replace").strip()
        except OSError:
            return None
        if not raw:
            return None
        gd_path = Path(raw) if os.path.isabs(raw) else (Path(ent.path) / raw)
        entries.append((os.path.realpath(gd_path.parent), False))
    return entries


def _list_git_worktrees(repo_dir: Path) -> list[tuple[str, bool]]:
    """Return ``[(realpath, is_bare), ...]`` from ``git worktree list --porcelain -z``."""
    import subprocess

    try:
        proc = subprocess.run(
            ["git", "-C", str(repo_dir), "worktree", "list", "--porcelain", "-z"],
            capture_output=True, text=True, timeout=15, check=False, env=_clean_git_env(),
        )
    except (OSError, subprocess.SubprocessError):
        return []
    if proc.returncode != 0:
        return []
    entries: list[tuple[str, bool]] = []
    cur_path: str | None = None
    cur_bare = False
    for token in proc.stdout.split("\0"):
        if not token:
            if cur_path is not None:
                entries.append((os.path.realpath(cur_path), cur_bare))
            cur_path, cur_bare = None, False
        elif token.startswith("worktree "):
            cur_path = token[len("worktree "):]
        elif token == "bare":
            cur_bare = True
    if cur_path is not None:
        entries.append((os.path.realpath(cur_path), cur_bare))
    return entries


def _is_pruned(name: str) -> bool:
    return name in PRUNE_DIR_NAMES or name.startswith("zz-")


def _iter_candidates_depth_0_to_2(roots: Sequence[str]) -> list[Path]:
    """Visit candidate directories at depth 0..2 under each root, pruning excluded dirs."""
    candidates: list[Path] = []
    emitted: set[str] = set()
    visited_min_depth: dict[str, int] = {}
    for raw_root in roots:
        root = Path(os.path.expanduser(raw_root))
        if not root.is_dir():
            continue
        queue: list[tuple[Path, int]] = [(root, 0)]
        while queue:
            cur, depth = queue.pop(0)
            real = os.path.realpath(cur)
            if visited_min_depth.get(real, 999) <= depth:
                continue
            visited_min_depth[real] = depth
            if real not in emitted:
                emitted.add(real)
                candidates.append(cur)
            if depth >= 2:
                continue
            try:
                entries = sorted(os.scandir(cur), key=lambda e: e.name)
            except OSError:
                continue
            for entry in entries:
                if _is_pruned(entry.name):
                    continue
                if entry.is_dir(follow_symlinks=True):
                    queue.append((Path(entry.path), depth + 1))
    return candidates


def _resolve_primary_root(
    common_dir: str,
    worktrees: list[tuple[str, bool]],
    fallback_root: str,
) -> str:
    if os.path.basename(common_dir) == ".git":
        return os.path.realpath(os.path.dirname(common_dir))
    for wt_path, is_bare in worktrees:
        if not is_bare:
            return wt_path
    return worktrees[0][0] if worktrees else fallback_root


def _scan_plans_dir(
    checkout_root: str,
    canonical_primary_repo_root: str,
    repo_id: str,
    common_dir: str | None,
    *,
    is_primary: bool,
) -> list[DiscoveredCopy]:
    plans_root = Path(checkout_root) / "_plans"
    if not plans_root.is_dir():
        return []
    found: list[DiscoveredCopy] = []
    try:
        entries = sorted(os.scandir(plans_root), key=lambda e: e.name)
    except OSError:
        return []
    wt_name = None if is_primary else os.path.basename(checkout_root)
    for entry in entries:
        if entry.name.startswith("zz-"):
            continue
        if not entry.is_dir(follow_symlinks=True):
            continue
        manifest = Path(entry.path) / "manifest.json"
        if not manifest.is_file():
            continue
        found.append(DiscoveredCopy(
            slug=entry.name,
            plan_dir=os.path.realpath(entry.path),
            checkout_root=checkout_root,
            canonical_primary_repo_root=canonical_primary_repo_root,
            repo_id=repo_id,
            common_dir=common_dir,
            is_primary=is_primary,
            worktree_name=wt_name,
        ))
    return found


def _record_plans_dir_pre_sigs(checkout_root: str, pre_sigs: dict[str, Any]) -> None:
    plans_root = f"{checkout_root}/_plans"
    pre_sigs.setdefault(plans_root, stat_token(plans_root, include_size=False))
    try:
        with os.scandir(plans_root) as it:
            for entry in it:
                if not entry.name.startswith("zz-") and entry.is_dir(follow_symlinks=True):
                    real_sub = os.path.realpath(entry.path)
                    pre_sigs.setdefault(real_sub, stat_token(real_sub, include_size=False))
    except OSError:
        return


def _collect_git_repos(
    git_checkouts: Mapping[str, list[Path]],
    aliases: Mapping[str, str],
    pre_sigs: dict[str, Any] | None = None,
) -> tuple[list[RepoInfo], list[DiscoveredCopy], list[str]]:
    repos: list[RepoInfo] = []
    copies: list[DiscoveredCopy] = []
    all_checkouts: list[str] = []
    for common_dir in sorted(git_checkouts):
        sample_dirs = git_checkouts[common_dir]
        if pre_sigs is not None:
            for sub in (f"{common_dir}/worktrees", f"{common_dir}/plan-state"):
                pre_sigs.setdefault(sub, stat_token(sub, include_size=False))
        worktrees = _list_git_worktrees_pure_python(common_dir)
        if worktrees is None:
            worktrees = _list_git_worktrees(sample_dirs[0])
        fallback = os.path.realpath(sample_dirs[0])
        primary_root = _resolve_primary_root(common_dir, worktrees, fallback)
        repo_id = normalize_repo_id(primary_root, aliases)
        repos.append(RepoInfo(
            canonical_primary_repo_root=primary_root, repo_id=repo_id, common_dir=common_dir, is_git=True,
        ))
        checkout_set: set[str] = {primary_root, *(os.path.realpath(s) for s in sample_dirs)}
        for wt_path, is_bare in worktrees:
            if not is_bare and os.path.isdir(wt_path) and not os.path.basename(wt_path).startswith("zz-"):
                checkout_set.add(wt_path)
        for checkout_root in sorted(checkout_set):
            if not os.path.isdir(checkout_root):
                continue
            all_checkouts.append(checkout_root)
            if pre_sigs is not None:
                _record_plans_dir_pre_sigs(checkout_root, pre_sigs)
            copies.extend(_scan_plans_dir(
                checkout_root, primary_root, repo_id, common_dir, is_primary=(checkout_root == primary_root),
            ))
    return repos, copies, all_checkouts


def _group_copies(copies: Sequence[DiscoveredCopy]) -> list[PlanGroup]:
    groups: dict[tuple[str, str], PlanGroup] = {}
    seen_copy_paths: dict[tuple[str, str], set[str]] = {}
    for copy in copies:
        key = (copy.common_dir or copy.canonical_primary_repo_root, copy.slug)
        if key not in groups:
            groups[key] = PlanGroup(
                slug=copy.slug,
                canonical_primary_repo_root=copy.canonical_primary_repo_root,
                repo_id=copy.repo_id,
                common_dir=copy.common_dir,
            )
            seen_copy_paths[key] = set()
        if copy.plan_dir in seen_copy_paths[key]:
            continue
        seen_copy_paths[key].add(copy.plan_dir)
        groups[key].copies.append(copy)
        if copy.is_primary:
            groups[key].primary_plan_dir = copy.plan_dir
    for group in groups.values():
        group.copies.sort(key=lambda c: (0 if c.is_primary else 1, c.plan_dir))
    return sorted(
        groups.values(),
        key=lambda g: (g.repo_id, g.canonical_primary_repo_root, g.slug),
    )


def discover_workspace_with_inventory(
    roots: Sequence[str] | None = None,
    *,
    config_path: Path | None = None,
) -> tuple[list[RepoInfo], list[PlanGroup], list[str], list[str], dict[str, Any]]:
    """Discover repos and plans while capturing pre-scan dir sigs and checkout inventory."""
    config, diagnostics = load_board_config(config_path)
    aliases = _extract_aliases(config)
    effective_roots: Sequence[str]
    if roots is not None:
        effective_roots = list(roots)
    elif isinstance(config.get("roots"), list) and config["roots"]:
        effective_roots = [str(r) for r in config["roots"]]
    else:
        effective_roots = DEFAULT_ROOTS

    pre_sigs: dict[str, Any] = {}
    for raw_r in effective_roots:
        exp_r = os.path.expanduser(raw_r)
        pre_sigs.setdefault(exp_r, stat_token(exp_r, include_size=False))
    candidates = _iter_candidates_depth_0_to_2(effective_roots)
    for cand in candidates:
        c_str = str(cand)
        pre_sigs.setdefault(c_str, stat_token(c_str, include_size=False))

    git_checkouts: dict[str, list[Path]] = {}
    non_git_roots: set[str] = set()
    for candidate in candidates:
        common_dir = resolve_common_dir(candidate)
        if common_dir is not None:
            git_checkouts.setdefault(common_dir, []).append(candidate)
        elif (candidate / "_plans").is_dir():
            non_git_roots.add(os.path.realpath(candidate))

    repos, copies, checkouts = _collect_git_repos(git_checkouts, aliases, pre_sigs)
    git_roots_set = {r.canonical_primary_repo_root for r in repos}
    for root in sorted(non_git_roots):
        if root in git_roots_set:
            continue
        repo_id = normalize_repo_id(root, aliases)
        repos.append(RepoInfo(
            canonical_primary_repo_root=root, repo_id=repo_id, common_dir=None, is_git=False,
        ))
        checkouts.append(root)
        _record_plans_dir_pre_sigs(root, pre_sigs)
        copies.extend(_scan_plans_dir(root, root, repo_id, None, is_primary=True))

    repos.sort(key=lambda r: (r.repo_id, r.canonical_primary_repo_root))
    return repos, _group_copies(copies), diagnostics, sorted(set(checkouts)), pre_sigs


def discover_workspace(
    roots: Sequence[str] | None = None,
    *,
    config_path: Path | None = None,
) -> tuple[list[RepoInfo], list[PlanGroup], list[str]]:
    """Discover all repositories and grouped plan copies across configured roots."""
    repos, groups, diagnostics, _, _ = discover_workspace_with_inventory(roots=roots, config_path=config_path)
    return repos, groups, diagnostics
