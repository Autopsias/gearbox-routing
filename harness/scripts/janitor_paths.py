"""Path-safety checks for agent_janitor's prune pass.

Extracted from agent_janitor.py (file-size ratchet) together with the
owner-only base check added after a security review.
"""
import getpass
import glob
import json
import os
import re
import shutil
import stat
import subprocess
import tempfile

from worktree_archive import git

UID = os.getuid()
HOME = os.path.expanduser("~")
# Every folder that can hold a `sessions/<pid>.json` list of open Claude Code sessions.
CONFIG_HOMES = (f"{HOME}/.claude*", f"{HOME}/Library/Application Support/orca/claude-profiles/*/home")
_NUMBER_RE = re.compile(rb"/s/(\d+)/scratchpad")
# The record where Claude Code states the session's own folder. Quoted in tool output, its quotes are escaped.
_OWN_NUMBER_RE = re.compile(rb'"scratchpadDirectory":"[^"]*/s/(\d+)/scratchpad"')
# git for a project that nobody checked, whose settings can name commands: write nothing, download
# nothing, start nothing. The owner's settings stay out, because their git-lfs filter reads commands
# from the settings of the project.
QUIET = ("--no-optional-locks", "--no-lazy-fetch", "-c", "core.fsmonitor=false", "-c", "core.hooksPath=/dev/null")
ONLY_PROJECT_SETTINGS = {"GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1"}
_NOT_SEARCHED = {".git", "node_modules", ".venv"}  # no project of our own starts in these
# gettempdir() reads TMPDIR, as pytest does.
TEMP_ROOT = tempfile.gettempdir()
PYTEST_ROOT = os.path.join(TEMP_ROOT, f"pytest-of-{getpass.getuser()}")
_PYTEST_NAME_RE = re.compile(r"pytest-\d+|garbage-.*")
AGE_PYTEST_S = 86400
# Per run, apart from prune's caps: one day made about 25 GB and 150 folders.
MAX_PYTEST_DIRS = 300
MAX_PYTEST_BYTES = 40 * 1024 ** 3
# Folders that the your-vault tests and the repo-health probes make in $TMPDIR. A killed run leaves
# them: 1,749 folders. They hold only what a test wrote.
_TEST_HOME_RE = re.compile(r"(brain-tests-(home|fakebin)|brain-child-index|repo-health-probe"
                           r"|probe-(vendor|gitleaks|semgrep|ruff|make|uvx))-.+")
MAX_TEST_HOMES = 3000
# PYTHONPYCACHEPREFIX in settings.json: Python keeps the bytecode of /a/b in PYCACHE_ROOT/a/b.
PYCACHE_ROOT = "/private/tmp/pycache"


def cwd_slug(cwd: str) -> str:
    """/Users/x/repo -> -Users-x-repo (how the scratchpad root is named)."""
    return cwd.replace("/", "-")


def _resolved_inside(path: str, root: str) -> bool:
    """True if the fully-resolved path is still inside the fully-resolved
    root. realpath() walks every symlink in the chain, so this alone also
    catches an ancestor directory (not just the leaf) being a symlink out."""
    rp = os.path.realpath(path)
    rr = os.path.realpath(root)
    return rp == rr or rp.startswith(rr + os.sep)


def _is_unsafe(path: str):
    """rule_id, or None if `path` itself is safe to delete.

    ponytail: st_nlink > 1 is refused unconditionally rather than proven
    unshared with a protected path -- proving an inode has no other name
    anywhere on the filesystem is unbounded work. Revisit only if a real
    hardlinked debris file shows up in the wild.
    """
    try:
        st_ = os.lstat(path)
    except OSError:
        return "veto-missing"
    if stat.S_ISLNK(st_.st_mode):
        return "veto-symlink"
    if not stat.S_ISDIR(st_.st_mode) and st_.st_nlink > 1:
        return "veto-hardlink"
    return None


def newest_mtime(path: str):
    """Newest mtime in the whole tree, or None if unreadable.

    The session directory's OWN mtime is useless: measured, a live
    session's dir mtime was 27h stale while a file two levels down had been
    written seconds earlier.
    """
    try:
        newest = os.stat(path).st_mtime
    except OSError:
        return None
    for root, dirs, files in os.walk(path, onerror=lambda e: None):
        for name in dirs + files:
            try:
                newest = max(newest, os.lstat(os.path.join(root, name)).st_mtime)
            except OSError:
                continue
    return newest


def dir_size(path: str) -> int:
    """Total bytes of file CONTENT in a file or directory tree -- directory
    entries themselves are not counted, so the number matches what a human
    reading a reclaim total expects (bytes of data freed, not inode bookkeeping).
    No-follow: a symlinked subtree must never inflate the reported total."""
    try:
        st_ = os.lstat(path)
        total = st_.st_size if stat.S_ISREG(st_.st_mode) else 0
    except OSError:
        return 0
    for root, _dirs, files in os.walk(path, onerror=lambda e: None, followlinks=False):
        for name in files:
            try:
                total += os.lstat(os.path.join(root, name)).st_size
            except OSError:
                continue
    return total


def owner_only_dir(path: str) -> bool:
    """True if `path` is a real directory we own that no other user can write.

    A scratchpad base another local user created (or can write) lets them
    swap a parent for a symlink between the last check and rmtree, steering
    a delete out of the root -- so prune scans nothing under such a base.
    """
    try:
        st_ = os.lstat(path)
    except OSError:
        return False
    return (stat.S_ISDIR(st_.st_mode) and st_.st_uid == UID
            and not st_.st_mode & 0o022)


def owner_only_slugs(base: str):
    """(entries of `base`, vetoes): nothing under a base that fails owner_only_dir."""
    if not owner_only_dir(base):
        return [], [(base, "veto-base-not-owner-only")]
    try:
        return os.listdir(base), []
    except OSError:
        return [], []


def _is_running(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        pass
    return True


def live_scratch_names(config_homes=CONFIG_HOMES):
    """Names of the scratchpad folders that open Claude Code sessions own: each session id, and
    each ``s/<number>`` that its transcripts state as its own. A folder that a session only mentions
    is not its own; a session that states none keeps all that it mentions. No process argument shows
    that number, so the process registry cannot see it. None when a list or a transcript cannot be read: the
    caller then keeps every folder."""
    names = set()
    homes = [glob.escape(h) for pattern in config_homes for h in glob.glob(pattern)]
    try:
        for entry in (e for home in homes for e in glob.glob(f"{home}/sessions/*.json")):
            with open(entry, encoding="utf-8") as fh:
                row = json.load(fh)
            if not _is_running(int(row["pid"])):
                continue
            sid = row["sessionId"]
            names.add(sid.lower())
            own_numbers, mentioned = set(), set()
            for home in homes:  # a profile can share the projects folder of another one
                own = f"{home}/projects/*/{glob.escape(sid)}"
                for path in glob.glob(f"{own}.jsonl") + glob.glob(f"{own}/**/*.jsonl", recursive=True):
                    with open(path, "rb") as fh:
                        for line in fh:
                            own_numbers.update(n.decode() for n in _OWN_NUMBER_RE.findall(line))
                            mentioned.update(n.decode() for n in _NUMBER_RE.findall(line))
            names |= own_numbers or mentioned
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None
    return names


def _repo_has_unsaved_work(root, top):
    def run(*args):
        return git([*QUIET, *args], root, env={**os.environ, **ONLY_PROJECT_SETTINGS})

    # A content filter is a command with no switch to turn it off: keep a project that sets one.
    # Never build a git argument from the project's own text.
    if any(key.startswith("filter.") for key in run("config", "--list", "--name-only").splitlines()):
        return True
    unsaved = ["HEAD", "--not", "--branches", "--remotes"]
    if _resolved_inside(run("rev-parse", "--path-format=absolute", "--git-common-dir").rstrip("\n"), top):
        if not run("remote").strip():
            return False
        unsaved = ["HEAD", "--branches", "--glob=refs/stas[h]", "--not", "--remotes"]
    return bool(run("status", "--porcelain", "--ignore-submodules=all", "--untracked-files=normal")
                or run("rev-list", "-1", *unsaved))  # not `log`: a setting makes it start a signature program


def _repos_under(top):
    for root, dirs, files in os.walk(top):
        is_repo = ".git" in files or ".git" in dirs
        dirs[:] = [d for d in dirs if d not in _NOT_SEARCHED]
        if is_repo:
            yield root


def unsaved_git_work(top, repos=None):
    """True when a repository copy under `top` holds work that git has nowhere else: an edit, a
    commit on no branch (its history is outside `top`: linked worktree) or a commit on no remote
    (its history is inside: clone, submodule). A repository with no remote is a test fixture. A
    git error, or a project that sets its own content filter, counts as unsaved work.
    ``repos``: the folders that hold a ``.git``, when the caller already walked ``top``."""
    for root in _repos_under(top) if repos is None else repos:
        try:
            if _repo_has_unsaved_work(root, top):
                return True
        except (OSError, RuntimeError, ValueError, subprocess.TimeoutExpired):
            return True
    return False


# Absolute on the Mac (launchd's PATH may lack /usr/sbin); the Linux CI runner keeps it on PATH.
_LSOF = "/usr/sbin/lsof" if os.path.exists("/usr/sbin/lsof") else "lsof"


def _open_paths():
    """Every file and working folder that a process of this user holds, from one lsof call.
    None when lsof gives no answer."""
    try:
        r = subprocess.run([_LSOF, "-nPw", "-Fn", "-u", str(UID)],
                           capture_output=True, text=True, errors="replace", timeout=120)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if r.returncode not in (0, 1):  # 1: lsof could not read something and lists the rest
        return None
    return [line[1:] for line in r.stdout.split("\n") if line.startswith("n/")] or None


def _survey(top, cutoff):
    """(rule, bytes, repos) for one pytest folder, from ONE walk that follows no link. ``rule``
    is None, "fresh" (something changed after ``cutoff``; the walk stops there) or a veto.
    A hardlinked file is allowed when all its names are inside ``top``: nothing outside shares it."""
    total, repos, unseen, todo = 0, [], {}, [top]  # unseen: inode -> names not met yet
    try:
        if os.lstat(top).st_mtime > cutoff:
            return "fresh", 0, repos
        while todo:
            folder = todo.pop()
            with os.scandir(folder) as entries:
                for entry in entries:
                    st_ = entry.stat(follow_symlinks=False)
                    if st_.st_mtime > cutoff:
                        return "fresh", 0, repos
                    if entry.name == ".git" and not _NOT_SEARCHED & set(folder[len(top):].split(os.sep)):
                        repos.append(folder)
                    if stat.S_ISDIR(st_.st_mode):
                        todo.append(entry.path)
                    elif not stat.S_ISLNK(st_.st_mode):
                        inode = (st_.st_dev, st_.st_ino)
                        if inode not in unseen:  # count the bytes of a file once
                            total += st_.st_size
                        if st_.st_nlink > 1:
                            unseen[inode] = unseen.get(inode, st_.st_nlink) - 1
    except OSError:
        return "veto-unreadable", 0, repos
    return ("veto-hardlink" if any(unseen.values()) else None), total, repos


def scan_pytest(now, root, item, names_re=_PYTEST_NAME_RE, max_dirs=None, check_git=True):
    """``pytest-<number>`` and ``garbage-*`` folders directly in ``root`` with no change for
    AGE_PYTEST_S. -> (items, vetoed, fresh), as the other prune scanners. pytest keeps only its
    last 3, but the ``.lock`` of a killed or parallel run keeps a folder for 3 days: about
    25 GB a day. Links inside go with the folder, never their targets."""
    max_dirs = MAX_PYTEST_DIRS if max_dirs is None else max_dirs
    items, vetoed, fresh, planned = [], [], [], 0
    if not os.path.lexists(root):
        return items, vetoed, fresh
    names, vetoed = owner_only_slugs(root)
    names = sorted(n for n in names if names_re.fullmatch(n))
    held = _open_paths() if names else []
    prefix = os.path.realpath(root) + os.sep  # lsof names /private/var, TMPDIR says /var
    in_use = {p[len(prefix):].split(os.sep)[0] for p in held or () if p.startswith(prefix)}
    for name in names:
        path = os.path.join(root, name)
        unsafe = _is_unsafe(path)
        if unsafe or not os.path.isdir(path):
            vetoed.append((path, unsafe or "veto-not-a-folder"))
            continue
        rule, nbytes, repos = _survey(path, now - AGE_PYTEST_S)
        if rule == "fresh":
            fresh.append(path)
            continue
        if held is None:
            rule = "veto-open-unknown"
        elif name in in_use:
            rule = "veto-open-file"
        elif rule is None and check_git and unsaved_git_work(path, repos):
            rule = "veto-unsaved-git-work"
        if rule is None and (len(items) >= max_dirs or planned + nbytes > MAX_PYTEST_BYTES):
            rule = "veto-next-run"
        if rule:
            vetoed.append((path, rule))
            continue
        planned += nbytes
        items.append(item(path, True, nbytes, root))
    return items, vetoed, fresh


def scan_test_homes(now, root, item):
    """Old test folders directly in ``root`` ($TMPDIR), by name, with the checks of ``scan_pytest``.
    A git project inside is a test fixture, so its commits are not work to keep."""
    return scan_pytest(now, root, item, _TEST_HOME_RE, MAX_TEST_HOMES, check_git=False)


def sweep_pycache(out, log, root=None):
    """Delete the bytecode of source folders that no longer exist, such as test folders and removed
    worktrees: Python never deletes it, and it grew by 9 GB in 3 days. Bytecode of a
    folder that exists stays, so no program has to compile again."""
    root = root or PYCACHE_ROOT
    if not owner_only_dir(root):
        return
    folders, freed, todo = 0, 0, [root]
    while todo:
        folder = todo.pop()
        try:
            with os.scandir(folder) as entries:
                children = [e.path for e in entries if e.is_dir(follow_symlinks=False)]
        except OSError:
            continue
        for path in children:
            if os.path.isdir(path[len(root):]):
                todo.append(path)
                continue
            nbytes = dir_size(path)
            shutil.rmtree(path, ignore_errors=True)
            if not os.path.lexists(path):
                folders, freed = folders + 1, freed + nbytes
    log("INFO", "pycache-sweep", folders=folders, bytes=freed)
    print(f"Python bytecode of {folders} removed folders: {freed / 1024 ** 2:.1f} MB deleted", file=out)


def _prune_empty_dirs(sessions_dir: str):
    """After rollout removal, rmdir now-empty YYYY/MM/DD dirs, bottom-up."""
    removed = []
    if not os.path.isdir(sessions_dir):
        return removed
    for dirpath, dirnames, filenames in os.walk(sessions_dir, topdown=False, followlinks=False):
        if dirpath == sessions_dir:
            continue
        try:
            if os.path.islink(dirpath) or os.listdir(dirpath):
                continue
            if not _resolved_inside(dirpath, sessions_dir):
                continue
            os.rmdir(dirpath)
            removed.append(dirpath)
        except OSError:
            continue
    return removed


def lock_holder_is_dead(lock_dir):
    """True when the pid in ``<lock_dir>/pid`` no longer runs, as ``take_lock`` in
    scripts/gearbox decides it. On 2026-12-22 a dead deploy's lock stopped every janitor run
    for hours. No pid yet, an unreadable file or another user's process counts as held."""
    try:
        with open(os.path.join(lock_dir, "pid"), encoding="utf-8") as fh:
            os.kill(int(fh.read()), 0)
    except ProcessLookupError:
        return True
    except (OSError, ValueError, OverflowError):
        return False
    return False
