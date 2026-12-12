"""Sensitive-path list: a session whose change touches one of these paths gets
the medium review instead of the low one, plus the adversarial review.

The built-in list is edited BY HAND (`evals/review/COUNTS.md`). A repo may add
extra repo-root globs in `<repo-root>/.claude/sensitive-paths.txt` (merged
additively with `SENSITIVE`). `verify.compute_gates` calls `raise_gates`.

THE GATE ID CHANGES, not a level field: the review ledger keys on the id (fixed
in 969feba, see `llm_review_surface.prepare_surface`). Unreadable file set or
policy (`None`) fails closed (raised); empty list or non-git tree does not.
"""
from fnmatch import fnmatchcase
import os
from pathlib import Path
import stat
import subprocess

#: Repo-root-anchored globs. `*` crosses `/`, so `hooks/*` covers nested files.
SENSITIVE = ("hooks/*", "settings.json", "githooks/*", "scripts/gearbox*",
             "model-routing.yaml", ".github/workflows/*",
             ".claude/sensitive-paths.txt")

#: Low review gate id -> its medium id.
RAISE = {"llm-review-low": "llm-review-medium",
         "llm-review-low-canary": "llm-review-medium-canary",
         "cross-family-review-low": "cross-family-review-medium",
         "cross-family-review-low-canary": "cross-family-review-medium-canary"}

ADVERSARIAL = "adversarial-review"
_UNSET = object()


def _resolve_repo_root(plan_dir):
    import worktree as wt
    try:
        root = wt.repo_root(plan_dir)
    except (OSError, subprocess.SubprocessError):
        return None, True
    if root is not None:
        return root, False
    try:
        here = Path(plan_dir).resolve()
        return None, any((d / ".git").exists() or (d / ".git").is_symlink()
                         for d in (here, *here.parents))
    except OSError:
        return None, True


def _read_policy_text(root):
    # lstat requires a real .claude dir (never a symlink, even valid) to prove absence; else None.
    claude_dir, policy_path = root / ".claude", root / ".claude" / "sensitive-paths.txt"
    for path, check in ((claude_dir, stat.S_ISDIR), (policy_path, stat.S_ISREG)):
        try:
            st = os.lstat(path)
        except FileNotFoundError:
            return ""
        except OSError:
            return None
        if not check(st.st_mode):
            return None
    try:
        return policy_path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None


def _parse_policy_text(text):
    globs = []
    for line in (raw.strip() for raw in text.splitlines()):
        if not line or line.startswith("#"):
            continue
        if line.startswith("!"):
            return None
        line = line.lstrip("/")
        if line:
            globs.append(line + "*" if line.endswith("/") else line)
    return tuple(globs)


def load_patterns(plan_dir=None):
    """Built-in `SENSITIVE` merged with `<repo-root>/.claude/sensitive-paths.txt`.

    Reads from `plan_dir`'s main checkout (tamper-safe against worktree edits).
    Returns `SENSITIVE` when `plan_dir` is None, outside git, or policy absent;
    `None` (fail closed) on errors, symlinks, non-regular files, or `!` lines.
    """
    if plan_dir is None:
        return SENSITIVE
    root, failed = _resolve_repo_root(plan_dir)
    if root is None:
        return None if failed else SENSITIVE
    text = _read_policy_text(root)
    repo_globs = None if text is None else (_parse_policy_text(text) if text else ())
    if repo_globs is None:
        return None
    return tuple(dict.fromkeys((*SENSITIVE, *repo_globs))) if repo_globs else SENSITIVE


def hits(paths, patterns=SENSITIVE):
    """The changed paths that match a sensitive pattern, in input order."""
    return [p for p in paths or () if any(fnmatchcase(p, pat) for pat in patterns)]


def raise_gates(paths, gate_ids, patterns=_UNSET, plan_dir=None):
    """`gate_ids` unchanged on no hit (or an empty list); else each low review id
    swapped for its medium id and `adversarial-review` appended. No duplicates.
    Unreadable (`paths is None` or `patterns is None`) -> fail closed (raised)."""
    if patterns is _UNSET:
        patterns = load_patterns(plan_dir)
    if paths is not None and patterns is not None and not hits(paths, patterns):
        return list(gate_ids)
    out = []
    for gid in list(gate_ids) + [ADVERSARIAL]:
        gid = RAISE.get(gid, gid)
        if gid not in out:
            out.append(gid)
    return out


def session_paths(plan_dir, session_id, cwd=None):
    """The session's FULL changed file set (before `review_scope` filtering), read
    in the gate's tree from the session's review base. None if unreadable (git
    failed, worktree gone): fail closed (raised). [] if no `.git` sits at or
    above the tree (checked on disk, not via git)."""
    import gate_files as gf
    import review_context as rvs
    import shipping as shp
    if cwd is None:
        try:
            cwd = shp._resolve_cwd(plan_dir, None, session_id)
        except (shp.pship.wt.WorktreeError, OSError, subprocess.SubprocessError):
            return None
    here = Path(cwd).resolve()
    if not any((d / ".git").exists() for d in (here, *here.parents)):
        return []
    return gf.changed_files(cwd, rvs.get_base(plan_dir, session_id, cwd))


def effective_verify(plan_dir, session_id, vb):
    """`vb` unchanged when declared; else, on a sensitive hit, a synthesized block
    so a session with NO verify block still gets the adversarial review (apply
    marks it verify-pending). Unreadable (`paths is None` or `patterns is None`)
    -> fail closed (raised)."""
    if vb:
        return vb
    paths = session_paths(plan_dir, session_id)
    patterns = load_patterns(plan_dir)
    if paths is not None and patterns is not None and not hits(paths, patterns):
        return vb
    return {"gates": [ADVERSARIAL], "max_rework": 1}
