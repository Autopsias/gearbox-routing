"""What a snapshot may hold, for a repository that keeps files or its history on this machine (contract section 6, step 4b).

Two keys of the target file, read ONLY from the default branch of the test repository, so a branch cannot widen its own limit:

- `only`: the folders and files that may leave; "!*.md" keeps the files with such a path. The snapshot then holds these, the target
  file and the workflow, and has no parent.
- `before_push`: a command of the repository, such as its own data check. It gets the sha of the finished snapshot as its last
  argument and runs in the top folder. Any exit but 0 stops the push. The program is the one of the tree, as in a commit hook: it
  guards against an accident, and `only` holds also when a branch changes that program.
"""
import json
import os
import re
import subprocess
import tempfile
from fnmatch import fnmatchcase

import cirun_lib as L
from cirun_lib import Fail


SETTINGS = r"(^|/)(setup\.cfg|pyproject\.toml|\.?pytest\.(ini|toml)|tox\.ini)$"  # pytest reads these


def _words(v):
    return isinstance(v, list) and bool(v) and all(isinstance(w, str) and w for w in v)


def rules(text):
    """(only, before_push) of a target file; None for a key that is not there. A key with a wrong value stops the run."""
    try:
        obj = json.loads(text)
        only, before = obj.get("only"), obj.get("before_push")
    except (ValueError, AttributeError) as e:
        raise Fail(2, "bad_target_file", f"{L.TARGET_FILE}: {e}")
    if "only" in obj and not (_words(only) and not all(p.startswith("!") for p in only)
                              and all(part not in ("", ".", "..") for p in only for part in p.lstrip("!").rstrip("/").split("/"))):
        raise Fail(2, "bad_target_file", "only must be a non-empty list of paths from the top folder, with no '.' or '..' part")
    if "before_push" in obj and not _words(before):
        raise Fail(2, "bad_target_file", "before_push must be a non-empty list of words")
    return only, before


def _at(top, rev):
    """The rules in the target file of `rev`. A git error raises: it must not read as "no rules"."""
    return rules(L.git(top, "show", f"{rev}:{L.TARGET_FILE}")) if L.git(top, "ls-tree", rev, "--", L.TARGET_FILE) else (None, None)


def _keep(only, workflow):
    """The folders and files that may leave, as Git path arguments."""
    return [*(p for p in only if p[0] != "!"), L.TARGET_FILE, f".github/workflows/{workflow}"]


def _stays(path, only):
    """True when a "!" entry of `only` keeps this file here. A folder name covers what is in it."""
    return any(fnmatchcase(path, q) for p in only if p[0] == "!" for q in (p[1:].rstrip("/"), p[1:].rstrip("/") + "/*"))


def new_files_that_count(top, workflow="cirun.yml"):
    """The files not in Git that keep a full run here, or None when the default branch has no `only`. An error raises.
    Those are the files that `only` would send, and each new file that can be a test (Python, bats, or "test"/"spec" in its path, each new pytest
    settings file; every file when
    a settings or command file has --doctest-glob): a run here can find it, and AWS never gets it.
    shortcut: the default branch as last fetched, with no network call; fetch here if a stale list ever sends a run without a new file."""
    r = L.remote(top)
    head = L.run(["git", "symbolic-ref", "--short", f"refs/remotes/{r}/HEAD"], cwd=top).stdout.strip()
    rev = next((c for c in ([head] if head else [f"{r}/main", f"{r}/master"])
                if L.run(["git", "rev-parse", "--verify", "-q", c], cwd=top).returncode == 0), None)
    only = _at(top, rev)[0] if rev else None
    if not only:
        return None
    others = ("--literal-pathspecs", "ls-files", "--others", "--exclude-standard", "-z")
    sent = [p for p in L.git(top, *others, "--", *_keep(only, workflow)).split("\0") if p and not _stays(p, only)]
    # Any file that can hold a pytest setting or a gate command. shortcut: a flag that is only typed is not seen; pass argv here then.
    elsewhere = (":(exclude)*.py", ":(exclude)*.md", ":(exclude)_plans")
    grep = L.run(["git", "grep", "-q", "--untracked", "-e", "--doctest-glob", "--", *elsewhere], cwd=top)
    if grep.returncode not in (0, 1):  # 1: no match. All else: the search did not run
        raise RuntimeError(f"git grep for --doctest-glob failed: {grep.stderr.strip()[-200:]}")
    docs = grep.returncode == 0
    return sent + [p for p in L.git(top, *others).split("\0")
                   if p and (docs or re.search(r"(?i)\.(py|bats)$|test|spec|" + SETTINGS, p)) and p not in sent]


def _cut(st, only):
    """A commit with no parent that holds the allowed files of st.sha."""
    rows = L.git(st.top, "ls-tree", "-r", "-z", "--full-tree", st.sha, "--", *_keep(only, st.workflow)).split("\0")
    files = "\0".join(r for r in rows if not _stays(r.split("\t", 1)[-1], only))
    who = {f"GIT_{w}_{k}": v for w in ("AUTHOR", "COMMITTER") for k, v in (("NAME", "cirun"), ("EMAIL", "cirun@localhost"))}
    with tempfile.TemporaryDirectory(prefix="cirun-only-") as d:
        env = L.clean_env({"GIT_INDEX_FILE": os.path.join(d, "index"), **who})
        subprocess.run(["git", "update-index", "-z", "--index-info"], cwd=st.top, env=env, input=files, text=True, check=True, capture_output=True)
        tree = L.git(st.top, "write-tree", env=env)
        return L.git(st.top, "-c", "commit.gpgsign=false", "commit-tree", tree, "-m", f"cirun {st.key} {st.attempt}", env=env)


def limit(st):
    """Step 4b. It runs after check_judge, which fetched the default branch, and before the scan and the push."""
    only, before = _at(st.top, st.default)
    if (only is None and _at(st.top, st.sha)[0]) or (before is None and _at(st.top, st.sha)[1]):
        raise Fail(75, "snapshot_refused", f"this tree limits what may leave, and {st.default} does not: send the settings there first")
    if only:
        st.sha = _cut(st, only)
        st.led.update(st.attempt, sha=st.sha)
    if before:
        try:
            cp = L.run([*before, st.sha], cwd=st.top, merge=True)
        except (OSError, subprocess.SubprocessError) as e:
            raise Fail(75, "snapshot_refused", f"before_push did not run: {type(e).__name__}")
        if cp.returncode:
            raise Fail(75, "snapshot_refused", f"before_push ended with {cp.returncode}: " + "\n".join(cp.stdout.strip().splitlines()[-5:]))
