"""Shared production Git subprocess runner and low-level Git probes.

Every Git invocation strips inherited ``GIT_*`` environment variables before
applying command-specific overrides, and checks ``subprocess.run`` return codes
explicitly.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
import os
from pathlib import Path
import subprocess

from ._git_settings import LIST_DRIVERS, checked_out_submodule, drivers_off, settings_env

_PROBE_IDENTITY: dict[str, str] = {
    "GIT_AUTHOR_NAME": "plan-board",
    "GIT_AUTHOR_EMAIL": "plan-board@local",
    "GIT_COMMITTER_NAME": "plan-board",
    "GIT_COMMITTER_EMAIL": "plan-board@local",
}


@dataclass(frozen=True)
class GitResult:
    """Structured result of one Git subprocess call."""

    returncode: int
    stdout: str
    stderr: str

    @property
    def ok(self) -> bool:
        return self.returncode == 0


def clean_git_env(overrides: Mapping[str, str] | None = None) -> dict[str, str]:
    """Return process environment stripped of all inherited ``GIT_*`` keys."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    if overrides:
        env.update(overrides)
    return env


def _without_drivers(repo: Path | str) -> tuple[dict[str, str], str | None]:
    """``(overrides that switch off the filters and merge drivers of repo, None)`` or ``({}, error)``."""
    res = run_git(repo, LIST_DRIVERS)
    if res.returncode not in (0, 1):  # 1: there is none
        return {}, res.stderr.strip() or f"cannot read the git settings of {repo}"
    return drivers_off(res.stdout), None


def run_git(
    repo: Path | str, args: Sequence[str], *, env_overrides: Mapping[str, str] | None = None, timeout: float = 15.0,
) -> GitResult:
    """Run ``git -C <repo> <args...>`` with stripped ``GIT_*`` env and without programs that ``repo`` names."""
    cmd = ["git", "--no-optional-locks", "-C", str(repo), *args]  # a status killed at its time limit leaves an empty .git/index.lock
    try:
        proc = subprocess.run(
            cmd, capture_output=True, text=True, timeout=timeout, check=False,
            env=clean_git_env({**settings_env(), **(env_overrides or {})}),
        )
    except (OSError, subprocess.SubprocessError, UnicodeDecodeError) as exc:
        return GitResult(returncode=-1, stdout="", stderr=str(exc))
    if proc.returncode == 0:
        return GitResult(returncode=0, stdout=proc.stdout, stderr=proc.stderr)
    return GitResult(returncode=proc.returncode, stdout=proc.stdout, stderr=proc.stderr)


def is_git_repo(repo: Path | str) -> bool:
    """Return True if ``repo`` is inside a valid Git working tree."""
    res = run_git(repo, ["rev-parse", "--is-inside-work-tree"])
    return res.returncode == 0 and res.stdout.strip() == "true"


def rev_parse_commit_status(repo: Path | str, ref: str) -> tuple[str, str | None, str | None]:
    """Resolve ``ref`` to a commit SHA, distinguishing missing ref from probe error.

    Returns ``("ok", sha, None)``, ``("missing", None, None)``, or
    ``("error", None, detail)``.
    """
    res = run_git(repo, ["rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}"])
    if res.returncode == 0:
        sha = res.stdout.strip()
        if sha:
            return "ok", sha, None
        return "error", None, f"rev-parse returned empty sha for {ref}"
    if res.returncode == 1 and not res.stderr.strip():
        return "missing", None, None
    msg = res.stderr.strip() or f"rev-parse failed for {ref} (rc={res.returncode})"
    return "error", None, msg


def rev_parse_commit(repo: Path | str, ref: str) -> str | None:
    """Resolve ``ref`` to a 40-char commit SHA, or None if missing/invalid."""
    status, sha, _ = rev_parse_commit_status(repo, ref)
    return sha if status == "ok" else None


def branch_to_full_ref(name: str) -> str:
    """Return ``refs/heads/<name>`` unless ``name`` already starts with ``refs/``."""
    return name if name.startswith("refs/") else f"refs/heads/{name}"


def resolve_branch_tips(
    repo: Path | str,
    branch_names: Sequence[str],
    explicit_refs: set[str],
) -> tuple[list[tuple[str, str, str]], bool, list[str]]:
    """Resolve candidate branch refs, flagging probe errors and missing explicit refs."""
    tip_specs: list[tuple[str, str, str]] = []
    incomplete = False
    reasons: list[str] = []
    for name in branch_names:
        full_ref = branch_to_full_ref(name)
        st, sha, err = rev_parse_commit_status(repo, full_ref)
        if st == "ok" and sha is not None:
            tip_specs.append((name, full_ref, sha))
        elif st == "error":
            incomplete = True
            reasons.append(f"branch_probe_failed: {name}: {err}")
        elif full_ref in explicit_refs:
            incomplete = True
            reasons.append(f"unresolved_recorded_branch: {name}")
    return tip_specs, incomplete, reasons


def rev_parse_tree(repo: Path | str, ref: str) -> str | None:
    """Resolve ``ref`` to its tree OID, or None on failure."""
    res = run_git(repo, ["rev-parse", "--verify", "--quiet", f"{ref}^{{tree}}"])
    if res.returncode != 0:
        return None
    oid = res.stdout.strip()
    return oid if oid else None


def symbolic_ref(repo: Path | str, ref: str) -> str | None:
    """Return full refname targeted by symbolic ``ref`` (e.g. ``HEAD``), or None."""
    res = run_git(repo, ["symbolic-ref", "--quiet", ref])
    if res.returncode != 0:
        return None
    out = res.stdout.strip()
    return out if out else None


def is_ancestor(repo: Path | str, ancestor: str, descendant: str) -> bool | None:
    """Return True if ancestor<=descendant, False if not, None on probe error."""
    res = run_git(repo, ["merge-base", "--is-ancestor", ancestor, descendant])
    if res.returncode == 0:
        return True
    if res.returncode == 1:
        return False
    return None


def merge_base(repo: Path | str, ref_a: str, ref_b: str) -> str | None:
    """Return merge-base commit SHA of two refs, or None."""
    res = run_git(repo, ["merge-base", ref_a, ref_b])
    if res.returncode != 0:
        return None
    sha = res.stdout.strip()
    return sha if sha else None


def commit_tree(
    repo: Path | str,
    tree_oid: str,
    parents: Sequence[str],
    message: str = "probe",
) -> str | None:
    """Create a synthetic commit object in the object DB without touching refs."""
    args: list[str] = ["commit-tree", tree_oid]
    for parent in parents:
        args.extend(["-p", parent])
    args.extend(["-m", message])
    res = run_git(repo, args, env_overrides=_PROBE_IDENTITY)
    if res.returncode != 0:
        return None
    sha = res.stdout.strip()
    return sha if sha else None


def git_cherry(repo: Path | str, upstream: str, head: str) -> list[tuple[str, str]] | None:
    """Run ``git cherry <upstream> <head>`` and return ``[(sign, sha), ...]`` or None."""
    res = run_git(repo, ["cherry", upstream, head])
    if res.returncode != 0:
        return None
    rows: list[tuple[str, str]] = []
    for line in res.stdout.splitlines():
        parts = line.strip().split()
        if len(parts) >= 2 and parts[0] in ("+", "-"):
            rows.append((parts[0], parts[1]))
    return rows


def merge_tree_write_tree(
    repo: Path | str,
    branch1: str,
    branch2: str,
) -> tuple[str, str | None]:
    """Run ``git merge-tree --write-tree <branch1> <branch2>``.

    Returns ``("clean", tree_oid)``, ``("conflict", None)``, or ``("error", stderr)``.
    """
    off, err = _without_drivers(repo)
    if err:
        return "error", err
    res = run_git(repo, ["merge-tree", "--write-tree", branch1, branch2], env_overrides=off)
    if res.returncode == 0:
        lines = [ln.strip() for ln in res.stdout.splitlines() if ln.strip()]
        if lines:
            return "clean", lines[0]
        return "error", "empty merge-tree output"
    if res.returncode == 1:
        return "conflict", None
    return "error", res.stderr.strip() or f"merge-tree exited {res.returncode}"


def rev_list(repo: Path | str, args: Sequence[str]) -> list[str] | None:
    """Run ``git rev-list <args...>`` and return commit SHAs, or None on error."""
    res = run_git(repo, ["rev-list", *args])
    if res.returncode != 0:
        return None
    return [ln.strip() for ln in res.stdout.splitlines() if ln.strip()]


def worktree_head_sha(wt_path: Path | str) -> tuple[str | None, str | None]:
    """Resolve ``HEAD^{commit}`` for a worktree; return ``(sha, error)``."""
    res = run_git(wt_path, ["rev-parse", "--verify", "--quiet", "HEAD^{commit}"])
    if res.returncode != 0:
        msg = res.stderr.strip() or f"unresolvable HEAD in {wt_path}"
        return None, msg
    sha = res.stdout.strip()
    if not sha:
        return None, f"empty HEAD in {wt_path}"
    return sha, None


def _is_untracked_plan_board_marker(status_line: str) -> bool:
    if not status_line.startswith("?? "):
        return False
    raw = status_line[3:].strip()
    if len(raw) >= 2 and raw[0] == '"' and raw[-1] == '"':
        raw = raw[1:-1]
    parts = raw.split("/")
    if len(parts) != 3 or parts[0] != "_plans" or not parts[1]:
        return False
    name = parts[2]
    if name in ("CLOSEOUT.md", "SUPERSEDED.md"):
        return True
    return name.endswith(".tmp") and (name.startswith(".CLOSEOUT.md.") or name.startswith(".SUPERSEDED.md."))


def worktree_status_dirty(wt_path: Path | str) -> tuple[bool | None, str | None]:
    """Check whether ``wt_path`` has tracked or untracked changes.

    Returns ``(True, detail)`` if dirty, ``(False, None)`` if clean, or
    ``(None, error)`` if the status probe failed.
    """
    off, err = _without_drivers(wt_path)
    if err:
        return None, err
    res = run_git(wt_path, ["status", "--porcelain=v1", "-uall", "--ignore-submodules=dirty"], env_overrides=off)
    if res.returncode != 0:
        msg = res.stderr.strip() or f"git status failed in {wt_path} (rc={res.returncode})"
        return None, msg
    dirty_lines = [ln for ln in res.stdout.splitlines() if ln.strip() and not _is_untracked_plan_board_marker(ln)]
    if dirty_lines:
        return True, f"{wt_path}: {dirty_lines[0]}"
    res = run_git(wt_path, ["ls-files", "-s", "-z"])
    if res.returncode != 0:
        return None, res.stderr.strip() or f"git ls-files failed in {wt_path}"
    inner = checked_out_submodule(res.stdout, wt_path)
    return (None, f"{wt_path}: nobody looked into the submodule {inner}") if inner else (False, None)


def list_worktrees_with_branches(repo: Path | str) -> list[tuple[str, str | None]] | None:
    """Return ``[(realpath, branch_full_ref_or_None), ...]`` for non-bare worktrees."""
    res = run_git(repo, ["worktree", "list", "--porcelain", "-z"])
    if res.returncode != 0:
        return None
    out: list[tuple[str, str | None]] = []
    cur_path: str | None = None
    cur_branch: str | None = None
    cur_bare = False
    for token in res.stdout.split("\0"):
        if not token:
            if cur_path is not None and not cur_bare:
                out.append((os.path.realpath(cur_path), cur_branch))
            cur_path, cur_branch, cur_bare = None, None, False
        elif token.startswith("worktree "):
            cur_path = token[len("worktree "):]
        elif token.startswith("branch "):
            cur_branch = token[len("branch "):]
        elif token == "bare":
            cur_bare = True
    if cur_path is not None and not cur_bare:
        out.append((os.path.realpath(cur_path), cur_branch))
    return out


_MAX_SQUASH_SCAN = 200


def _fork_reverted_before_merge(repo: Path | str, fork: str, p1: str) -> bool:
    """Return True if ``fork`` or a recent first-parent ancestor was reverted in ``fork..p1``."""
    if fork == p1:
        return False
    ancestors = rev_list(repo, ["--first-parent", "--max-count=10", fork]) or []
    for anc in ancestors:
        anc_p1 = rev_parse_commit(repo, f"{anc}^1")
        if not anc_p1:
            break
        anc_p1_tree = rev_parse_tree(repo, anc_p1)
        if not anc_p1_tree:
            continue
        rev_syn = commit_tree(repo, anc_p1_tree, [anc], "rev-probe")
        if not rev_syn:
            continue
        rows = git_cherry(repo, p1, rev_syn)
        if rows and all(sign == "-" for sign, _ in rows):
            return True
        anc_files = _changed_files_set(repo, anc_p1, anc)
        if anc_files:
            p1_files = _changed_files_set(repo, anc_p1, p1)
            if p1_files is not None and not (anc_files <= p1_files):
                return True
    return False


def find_verified_pre_plan_fork(
    repo: Path | str, tip_sha: str, base_sha: str, fork_hints: Sequence[str],
) -> str | None:
    """Locate and verify the earliest pre-plan fork commit for an ancestor ``tip_sha``."""
    for hint in fork_hints:
        h_sha = rev_parse_commit(repo, hint)
        if _is_valid_fork(repo, h_sha, tip_sha, base_sha):
            return h_sha
    best_fork: str | None = None
    best_p1: str | None = None
    cur_tip, cur_base = tip_sha, base_sha
    seen: set[str] = {cur_tip}
    for _ in range(32):
        merges = rev_list(repo, ["--merges", "--ancestry-path", "--reverse", f"{cur_tip}..{cur_base}"])
        next_step: tuple[str, str] | None = None
        for m_sha in merges or []:
            p1 = rev_parse_commit(repo, f"{m_sha}^1")
            if p1 and is_ancestor(repo, cur_tip, p1) is False:
                fork = merge_base(repo, p1, cur_tip)
                if _is_valid_fork(repo, fork, tip_sha, base_sha):
                    assert fork is not None
                    best_fork, best_p1, next_step = fork, p1, (fork, p1)
                    break
        if next_step is None or next_step[0] in seen:
            break
        seen.add(next_step[0])
        cur_tip, cur_base = next_step
    if best_fork is not None and best_p1 is not None and _fork_reverted_before_merge(repo, best_fork, best_p1):
        return None
    return best_fork


def _is_valid_fork(repo: Path | str, fork: str | None, tip_sha: str, base_sha: str) -> bool:
    return bool(
        fork
        and fork != tip_sha
        and is_ancestor(repo, fork, tip_sha) is True
        and is_ancestor(repo, fork, base_sha) is True
    )


def _historical_patch_match(repo: Path | str, base_sha: str, tip_sha: str) -> str | None:
    mb = merge_base(repo, base_sha, tip_sha)
    tip_tree = rev_parse_tree(repo, tip_sha)
    if mb and tip_tree:
        syn = commit_tree(repo, tip_tree, [mb], "probe")
        if syn:
            rows = git_cherry(repo, base_sha, syn)
            if rows and all(sign == "-" for sign, _ in rows):
                return "synthetic_cherry"

    direct_rows = git_cherry(repo, base_sha, tip_sha)
    if direct_rows and all(sign == "-" for sign, _ in direct_rows):
        return "direct_cherry"

    if mb:
        return _replay_squash_match(repo, mb, base_sha, tip_sha)
    return None


def _changed_files_set(repo: Path | str, rev_a: str, rev_b: str) -> set[str] | None:
    res = run_git(repo, ["diff", "--no-renames", "--name-only", "-z", rev_a, rev_b])
    if res.returncode != 0:
        return None
    return {p for p in res.stdout.split("\0") if p}


def _first_parent_commit_files(repo: Path | str, mb: str, base_sha: str) -> list[tuple[str, set[str]]] | None:
    res = run_git(
        repo,
        [
            "log", "-m", "--first-parent", f"--max-count={_MAX_SQUASH_SCAN}",
            "--no-renames", "--name-only", "-z", "--format=%x1e%H%x00", f"{mb}..{base_sha}",
        ],
    )
    if res.returncode != 0:
        return None
    out: list[tuple[str, set[str]]] = []
    for chunk in res.stdout.split("\x1e"):
        if not chunk:
            continue
        parts = chunk.split("\0")
        sha = parts[0].strip()
        if sha:
            out.append((sha, {f for p in parts[1:] if (f := p.lstrip("\r\n"))}))
    return out


def _replay_squash_match(repo: Path | str, mb: str, base_sha: str, tip_sha: str) -> str | None:
    tip_files = _changed_files_set(repo, mb, tip_sha)
    if tip_files is not None and not tip_files:
        return None
    commit_files = _first_parent_commit_files(repo, mb, base_sha)
    if commit_files is None:
        commits = rev_list(repo, ["--first-parent", f"--max-count={_MAX_SQUASH_SCAN}", f"{mb}..{base_sha}"])
        candidates = commits or []
    else:
        candidates = [
            sha for sha, sq_files in commit_files
            if tip_files is None or (bool(sq_files) and sq_files <= tip_files)
        ]
    for sq in candidates:
        sq_p1 = rev_parse_commit(repo, f"{sq}^1")
        if not sq_p1:
            continue
        sq_p1_tree = rev_parse_tree(repo, sq_p1)
        sq_tree = rev_parse_tree(repo, sq)
        if not sq_p1_tree or not sq_tree:
            continue
        st, mt = merge_tree_write_tree(repo, sq_p1, tip_sha)
        if st == "clean" and mt == sq_tree and mt != sq_p1_tree:
            return "squash_replay"
    return None


def _verify_ancestor_tip(
    repo: Path | str,
    base_sha: str,
    base_tree: str,
    tip_sha: str,
    fork_hints: Sequence[str],
) -> tuple[bool, bool, str]:
    fork_sha = find_verified_pre_plan_fork(repo, tip_sha, base_sha, fork_hints)
    if fork_sha is None:
        return False, True, "unavailable_pre_plan_fork"
    tip_tree = rev_parse_tree(repo, tip_sha)
    if not tip_tree:
        return False, True, "tip_tree_probe_failed"
    syn = commit_tree(repo, tip_tree, [fork_sha], "probe")
    if not syn:
        return False, True, "synthetic_commit_failed"
    st, mt = merge_tree_write_tree(repo, base_sha, syn)
    if st == "error":
        return False, True, f"merge_tree_error:{mt}"
    if st == "clean" and mt == base_tree:
        return True, False, "regular_merge_verified"
    return False, False, "reverted_regular_merge"


def verify_tip_integrated(
    repo: Path | str,
    base_sha: str,
    base_tree: str,
    tip_sha: str,
    fork_hints: Sequence[str],
) -> tuple[bool, bool, str]:
    """Return ``(integrated, incomplete, detail)`` for one tip commit."""
    if tip_sha == base_sha:
        return True, False, "identical_to_base"
    anc = is_ancestor(repo, tip_sha, base_sha)
    if anc is None:
        return False, True, "is_ancestor_probe_failed"
    if anc is True:
        return _verify_ancestor_tip(repo, base_sha, base_tree, tip_sha, fork_hints)
    st, mt = merge_tree_write_tree(repo, base_sha, tip_sha)
    if st == "error":
        return False, True, f"merge_tree_error:{mt}"
    if st != "clean" or mt != base_tree:
        return False, False, "unmerged_tip"
    hist = _historical_patch_match(repo, base_sha, tip_sha)
    if hist is None:
        return False, False, "unmerged_tip"
    return True, False, hist
