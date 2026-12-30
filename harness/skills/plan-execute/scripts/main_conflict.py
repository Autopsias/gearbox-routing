"""Say at `begin` whether newer work on main conflicts with the plan branch.

A fact for the orchestrator, never a stop. What git did not answer in time is ``unknown``, never
``none``. Nothing here changes HEAD, the index or the working tree.
"""
import contextlib
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import main_tip as mt
import plan_scope as ps
import run_state_io as rsi

TOTAL_SECONDS = 15     # it runs inside the run lock
FETCH_BUDGET = 10
MAX_FILES = 10
# A record needs both: a record place and a data suffix. Everything else counts as code.
RECORD_PLACES = re.compile(r"_plans/|_plans_index\.md\Z|evals/routing/outcomes[^/]*\Z"
                           r"|projects/[^/]+/memory/|docs/worth-adopting/")
RECORD_SUFFIXES = (".md", ".json", ".ndjson", ".jsonl", ".html")


class _Unknown(Exception):
    pass


def attach(plan_dir, out):
    """`out` plus `main_conflict` for a plan with its own worktree. Never raises."""
    try:
        tree = ps.plan_worktree(plan_dir)
        if not tree:
            return out
    except Exception as e:  # noqa: BLE001 -- the dispatch goes on
        _say(plan_dir, e)
        return out
    try:
        report = _compare(plan_dir, tree)
    except Exception as e:  # noqa: BLE001 -- the dispatch goes on
        _say(plan_dir, e)
        report = {"result": "unknown", "reason": str(e)[:300] if isinstance(e, _Unknown) else repr(e)}
    with contextlib.suppress(Exception):
        rsi.log_event(plan_dir, "main_conflict", **report)
    return {**out, "main_conflict": report}


def _say(plan_dir, exc):
    with contextlib.suppress(Exception):
        print(f"main conflict: not compared ({exc!r})", file=sys.stderr)
    with contextlib.suppress(Exception):
        rsi.log_event(plan_dir, "main_conflict_error", error=type(exc).__name__)


def _code(paths):
    """Without the record files, which every plan writes."""
    return sorted({p for p in paths if p and not (p.endswith(RECORD_SUFFIXES) and RECORD_PLACES.match(p))})


def _git(tree, env, deadline, *args, data=b""):
    """``(returncode, stdout, stderr)``; returncode None: git did not answer in time.

    No program that the repository names is started. Bytes: text mode would rewrite a carriage return in a name.
    """
    from plan_board._git_ops import clean_git_env  # noqa: PLC0415

    if deadline <= time.monotonic():
        return None, "", "no time left"
    try:
        proc = subprocess.run(["git", "-C", str(tree), *args], capture_output=True, check=False,
                              input=data, timeout=deadline - time.monotonic(), env=clean_git_env(env))
        return proc.returncode, proc.stdout.decode("utf-8"), proc.stderr.decode("utf-8", "replace").strip()
    except (OSError, subprocess.SubprocessError, UnicodeDecodeError) as exc:
        return None, "", str(exc)


def _ask(tree, env, deadline, *args, data=b""):
    rc, out, err = _git(tree, env, deadline, *args, data=data)
    if rc != 0:
        raise _Unknown(err or f"git {args[0]} exited {rc}")
    return out


def _switched_off(tree, deadline):
    """Environment without the filters, merge drivers and hooks of the repository, and without a split index."""
    from plan_board._git_settings import LIST_DRIVERS, drivers_off  # noqa: PLC0415

    rc, listing, err = _git(tree, {}, deadline, *LIST_DRIVERS[:-1], r"^(filter|merge|hook)\..*\.")
    if rc not in (0, 1):  # 1: there is none
        raise _Unknown(err or f"cannot read the git settings of {tree}")
    env = drivers_off(listing)
    # core.hooksPath does not stop a hook that the settings name (`hook.<name>.command`)
    hooks = sorted({key.rpartition(".")[0] for key in listing.split("\0")[1::2] if key.startswith("hook.")})
    # a split index would write its shared part beside the real index; the fetch would start a cleanup of the repository
    more = [("core.splitIndex", "false"), ("maintenance.auto", "false"), *((f"{hook}.enabled", "false") for hook in hooks)]
    first = int(env["GIT_CONFIG_COUNT"])
    for i, (key, value) in enumerate(more, first):
        env |= {f"GIT_CONFIG_KEY_{i}": key, f"GIT_CONFIG_VALUE_{i}": value}
    return {**env, "GIT_CONFIG_COUNT": str(first + len(more))}


@contextlib.contextmanager
def _environ(env):
    """`main_tip` takes no environment, and its fetch starts the hooks of the repository."""
    before = dict(os.environ)
    os.environ.update(env)
    try:
        yield
    finally:
        os.environ.clear()
        os.environ.update(before)


def _merge_conflicts(tree, env, deadline, ours, theirs):
    """``(merged tree, conflicting paths)``. Writes loose objects only."""
    rc, out, err = _git(tree, env, deadline, "merge-tree", "--write-tree", "--name-only", "-z", ours, theirs)
    if rc not in (0, 1):
        raise _Unknown(err or f"merge-tree exited {rc}")
    # tree oid, then the conflicting paths, then an empty field before git's messages
    fields = out.split("\0")
    paths = fields[1:fields.index("", 1)] if rc == 1 and "" in fields[1:] else []
    if rc == 1 and not paths:
        raise _Unknown("merge-tree reported a conflict and named no file")
    # file against directory: git names the moved file `path~<side>`
    return fields[0], list(dict.fromkeys(p.removesuffix(f"~{ours}").removesuffix(f"~{theirs}") for p in paths))


def _layers(tree, env, deadline):
    """The trees of the uncommitted work: what is staged, then what is on disk. `env` names a copy of the index.

    The two differ after `git add` and a later edit, revert or delete, so one of them alone loses work.
    An index with unmerged files has no tree: git refuses, and the answer is unknown.
    """
    from plan_board._git_settings import checked_out_submodule  # noqa: PLC0415

    # `H 100644 <oid> 0\t<path>`; the letter is small: assume-unchanged; S: skip-worktree
    entries = [e for e in _ask(tree, env, deadline, "ls-files", "-s", "-v", "-z").split("\0") if e]
    # a submodule has settings, and filters, of its own
    inner = checked_out_submodule("\0".join(e[2:] for e in entries), tree)
    if inner:
        raise _Unknown(f"nobody looked into the submodule {inner}")
    staged = _ask(tree, env, deadline, "write-tree").strip()

    # `add` passes over a file with one of these marks. A skipped file that is not on disk is no delete: it keeps its mark.
    marks = [(e[0], e.split("\t", 1)[1]) for e in entries if e[0] in "Ss" or e[0].islower()]
    for option, paths in (("--no-assume-unchanged", [p for mark, p in marks if mark.islower()]),
                          ("--no-skip-worktree", [p for mark, p in marks
                                                  if mark in "Ss" and os.path.lexists(os.path.join(tree, p))])):
        if paths:
            _ask(tree, env, deadline, "update-index", option, "-z", "--stdin", data="\0".join(paths).encode())
    rc, _, err = _git(tree, {**env, "LC_ALL": "C"}, deadline, "add", "-A", "--sparse")
    if rc != 0 or "could not open directory" in err:  # git only warns about a directory that it cannot read
        raise _Unknown(err or f"git add exited {rc}")
    return staged, _ask(tree, env, deadline, "write-tree").strip()


def _uncommitted(tree, off, deadline, head, tip, merged, committed, theirs):
    """Uncommitted work that a merge of `tip` touches. Git answers, on one commit for each layer of that work.

    The commits are built in a copy of the index: the real index, HEAD and the files stay as they are.
    """
    real = _ask(tree, off, deadline, "rev-parse", "--path-format=absolute", "--git-path", "index").rstrip("\n")
    if os.path.exists(os.path.join(os.path.dirname(real), "MERGE_HEAD")):
        raise _Unknown("a merge is in progress in the plan worktree")  # its commit gets a second parent
    with tempfile.TemporaryDirectory() as tmp:
        env = {**off, "GIT_INDEX_FILE": os.path.join(tmp, "index")}
        # copy2 keeps the time of the index: git then rehashes the same files as it would in place
        shutil.copy2(real, env["GIT_INDEX_FILE"])

        def changed(a, b):
            out = _ask(tree, env, deadline, "diff-tree", "-r", "--no-renames", "--ignore-submodules=none",
                       "--name-only", "-z", a, b)
            return set(out.split("\0")) - {""}

        landed = changed(head, merged)
        # main's changes that the commits hold already: a merge of `tip` leaves these files alone
        done = theirs - landed - set(committed)
        found = set()
        for layer in dict.fromkeys(_layers(tree, env, deadline)):
            mine = changed(head, layer) & changed(tip, layer)  # main's own content here: nothing to lose
            if not mine:
                continue
            work = _ask(tree, env, deadline, "-c", "user.name=probe", "-c", "user.email=probe@localhost",
                        "commit-tree", layer, "-p", head, "-m", "probe").strip()
            merged_work, paths = _merge_conflicts(tree, env, deadline, work, tip)
            # main's own names; what a merge would overwrite here; what it would change in this layer
            touched = theirs | landed | changed(work, merged_work)
            found |= (mine & touched | set(paths) - set(committed)) - done
        return _code(found)


def _compare(plan_dir, tree):
    deadline = time.monotonic() + TOTAL_SECONDS

    def git(*args):
        rc, out = mt.run_git(tree, list(args), deadline - time.monotonic())
        return out if rc == 0 else None

    if (git("symbolic-ref", "--short", "HEAD") or "").strip() != ps.plan_branch(plan_dir):
        raise _Unknown("the plan worktree is not known to be on the plan branch")
    head = (git("rev-parse", "HEAD") or "").strip()
    if not head:
        raise _Unknown("git did not give the plan branch HEAD")
    branch = ps.claim(plan_dir).get("default_branch") or (
        git("symbolic-ref", "--short", "refs/remotes/origin/HEAD") or "origin/main").strip().split("/", 1)[-1]
    sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts"))
    off = _switched_off(tree, deadline)
    with _environ(off):
        tip, fetched, date = mt.main_tip(tree, branch, min(FETCH_BUDGET, deadline - time.monotonic()))
    if not tip:
        raise _Unknown(f"no known origin/{branch}" + ("" if fetched else ", and the fetch failed"))

    merged, paths = _merge_conflicts(tree, off, deadline, head, tip)
    conflicts = _code(paths)

    try:
        theirs = set(_ask(tree, off, deadline, "diff", "--no-renames", "--name-only", "-z",
                          f"{head}...{tip}", "--").split("\0")) - {""}
        overlap = _uncommitted(tree, off, deadline, head, tip, merged, paths, theirs)
    except (_Unknown, OSError) as exc:
        if not conflicts:
            raise _Unknown(f"git did not compare the uncommitted files: {exc}") from exc
        overlap = None

    report = {"result": "conflict" if conflicts else "possible" if overlap else "none",
              "files": conflicts[:MAX_FILES], "total": len(conflicts),
              # None: not compared
              "uncommitted_overlap": None if overlap is None else overlap[:MAX_FILES],
              "uncommitted_total": None if overlap is None else len(overlap),
              "head": head, "main": tip, "main_date": date, "fetched": fetched}
    if not fetched:
        report["reason"] = f"The fetch failed. The known origin/{branch} ends at {date}."
    return report
