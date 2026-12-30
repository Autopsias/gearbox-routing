"""Save what a git worktree holds and git does not, so that its removal loses nothing.

Why: finished worktrees stayed for weeks because of a few ignored files (session memory, plan
records, release notes). Such small files can keep many gigabytes of merged worktrees. Now
the files are copied first, and the worktree goes.

Users: scripts/worktree_report.py (daily job, /repo-tidy) and plan-execute's plan_teardown.py.
The copy is `~/.gearbox-state/worktree-archive/<repo>/<worktree>-<sha>/`: `files/` holds the files,
`SAVED.txt` says where they came from and how to restore, and unmerged work adds
`branch.bundle` and `uncommitted.patch`, which are restored once in an empty repository and
compared with the work (_prove). Nothing here deletes anything.
"""
import fcntl
import filecmp
import os
import re
import shlex
import shutil
import subprocess
import tempfile

ARCHIVE = os.path.expanduser("~/.gearbox-state/worktree-archive")  # WORKTREE_ARCHIVE overrides it (tests)
MAX_SAVE_BYTES = 2 * 2**30  # more than this is data, not records: a person decides
# Never copied, never dropped: a worktree that holds one stays.
SECRET = re.compile(r"(\.env(\..+)?|\.netrc|.+\.(pem|key|p12)|id_(rsa|ed25519|ecdsa).*|credentials(\..+)?)", re.I)
# A path is rebuildable when any of its parts is one of these names, or its name ends so. Only
# what a tool makes again by itself: `logs`, `build` or `dist` can hold the only copy of
# evidence, so they are saved.
REBUILDABLE_PARTS = {
    "__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache", ".hypothesis", ".tox",
    ".nox", ".cache", ".venv", "venv", ".direnv", "node_modules", ".next", ".turbo",
    ".parcel-cache", ".terraform", ".DS_Store",
}
REBUILDABLE_SUFFIXES = (".pyc", ".pyo", ".egg-info", ".egg-info/", ".tsbuildinfo")


class CannotSave(RuntimeError):
    """The worktree must stay: its files cannot be saved. The message says why."""


def git(args, cwd, timeout=120, env=None):
    # timeout-ok: plan_teardown.py and worktree_report.py catch SubprocessError
    r = subprocess.run(["git", "-C", cwd, *args], capture_output=True, text=True, timeout=timeout, env=env)
    if r.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)}: {r.stderr.strip()[:200]}")
    return r.stdout


def rebuildable(rel):
    rel = rel.rstrip("/")
    parts = rel.split("/")
    if ".git" in parts:  # a repository inside: a branch there can have any name
        return False
    return rel.endswith(REBUILDABLE_SUFFIXES) or any(
        p in REBUILDABLE_PARTS or p.startswith(".mypy_cache") for p in parts)


def _raise(err):
    raise err


def _files(path, rel):
    """Every file or link below `rel`, rebuildable ones left out. An unreadable folder raises."""
    full = os.path.join(path, rel)
    if os.path.islink(full) or not os.path.isdir(full):
        yield rel.rstrip("/")
        return
    for base, dirs, files in os.walk(full, onerror=_raise):
        here = os.path.relpath(base, path)
        links = [d for d in dirs if os.path.islink(os.path.join(base, d))]
        dirs[:] = [d for d in dirs if d not in links and not rebuildable(os.path.join(here, d))]
        yield from (r for r in (os.path.join(here, n) for n in files + links) if not rebuildable(r))


def _same(a, b):
    if os.path.islink(a) or os.path.islink(b):
        return os.path.islink(a) and os.path.islink(b) and os.readlink(a) == os.readlink(b)
    return os.path.isfile(b) and filecmp.cmp(a, b, shallow=False)


def changes(path):
    """[(XY, path)] for everything git does not hold, ignored files too (XY is "!!"). Raises
    CannotSave when git hides changes from that list: index flags, or submodules."""
    for ln in git(["ls-files", "-v", "-z"], path).split("\0"):
        if ln and (ln[0] == "S" or ln[0].islower()) and os.path.lexists(os.path.join(path, ln[2:])):
            raise CannotSave(f"git is told to hide changes of a file in it ({ln[2:]})")
    own = git(["rev-parse", "--absolute-git-dir"], path).strip()
    if any(os.path.exists(os.path.join(own, x)) for x in ("rebase-merge", "rebase-apply", "MERGE_HEAD")):
        raise CannotSave("a rebase or a merge in it is not finished")  # --autostash hides edits there
    # An inner repository can be tracked without .gitmodules; git status does not list what is in its folder.
    inner = [e.split("\t", 1)[1] for e in git(["ls-files", "-s", "-z"], path).split("\0") if e.startswith("160000 ")]
    if os.path.exists(os.path.join(path, ".gitmodules")) or any(
            os.path.isdir(d) and os.listdir(d) for d in (os.path.join(path, i) for i in inner)):
        raise CannotSave("it has submodules")
    out = []
    entries = iter(git(["status", "--porcelain", "-z", "--ignored", "--untracked-files=normal"], path).split("\0"))
    for entry in entries:
        if entry:
            out.append((entry[:2], entry[3:]))
            if entry[0] in "RC" or entry[1] in "RC":
                next(entries, None)  # the old name of a rename
    return out


def _left_out(path, entries):
    """An inner repository that the copy would not hold: in a cache folder, or in a folder with tracked
    files, where git status does not show it. None when there is none."""
    copied = tuple(rel for xy, rel in entries if xy in ("!!", "??") and rel.endswith("/"))
    for base, dirs, files in os.walk(path, onerror=_raise):
        rel = os.path.relpath(base, path) + "/"
        parts = rel.split("/")
        if rel != "./" and ".git" in dirs + files and (
                not rel.startswith(copied) or any(rebuildable("/".join(parts[:n])) for n in range(1, len(parts)))):
            return rel
        dirs[:] = [d for d in dirs if d != ".git"]
    return None


def _check_filters(path):
    """A Git filter can strip text (notebook output) before git compares or saves a file."""
    for rel in git(["ls-files", "-z", "--", ":(exclude,attr:!filter)"], path).split("\0"):
        if rel and os.path.isfile(full := os.path.join(path, rel)):
            whole = subprocess.run(["git", "-C", path, "cat-file", "--filters", f":{rel}"], capture_output=True, check=True,
                                   env={k: v for k, v in os.environ.items() if not k.startswith("GIT_")}).stdout
            with open(full, "rb") as fh:
                if fh.read() != whole:
                    raise CannotSave(f"a Git filter hides a change of a file in it ({rel})")


def leftovers(repo, path):
    """{file: (size, time)}: untracked and ignored files that the removal of the worktree would
    lose, so not rebuildable and not the same in the main checkout. Raises CannotSave when a
    file must not be copied."""
    inside = [ln[9:] for ln in git(["worktree", "list", "--porcelain"], repo).splitlines()
              if ln.startswith("worktree ") and ln[9:].startswith(os.path.realpath(path) + os.sep)]
    if any(os.path.isdir(p) for p in inside):
        raise CannotSave(f"another worktree is inside it ({inside[0]})")
    out = {}
    for xy, entry in changes(path):
        if xy not in ("!!", "??") or rebuildable(entry):
            continue
        for rel in _files(path, entry):
            if SECRET.fullmatch(os.path.basename(rel)):
                raise CannotSave(f"it holds a file that can be a secret ({rel})")
            mine, main = os.path.join(path, rel), os.path.join(repo, rel)
            if _same(mine, main) and not os.path.samefile(os.path.dirname(mine), os.path.dirname(main)):
                continue
            stat = os.lstat(mine)
            out[rel] = (stat.st_size, stat.st_mtime_ns)
    size = sum(s for s, _ in out.values())
    if size > MAX_SAVE_BYTES:
        raise CannotSave(f"its ignored files are {size / 2**30:.1f} GB, too much to copy")
    return out


def _bundle(path, dest, base, ref):
    """The commits of `ref` that `base` does not have, as a bundle that git proved it can read.
    `ref`: HEAD or a full name, because a tag can have the short name of a branch."""
    new = ["--not", base] if base else []
    if not git(["rev-list", "-1", ref, *new], path).strip():
        return None
    out = os.path.join(dest, "branch.bundle")
    git(["bundle", "create", out, ref, *new], path, timeout=600)
    git(["bundle", "verify", out], path, timeout=600)
    if git(["bundle", "list-heads", out], path).split()[0] != git(["rev-parse", ref], path).strip():
        raise CannotSave("the saved branch does not end at the commit it must save")
    return shlex.join(["git", "fetch", out, f"{ref}:refs/heads/NEW-NAME"])


def _prove(path, dest, base, ref, patches=()):
    """Restore the saved commits and edits in an empty repository and compare them with the work. An
    automatic cleanup may remove unmerged work only after this proof (owner)."""
    objects = git(["rev-parse", "--path-format=absolute", "--git-path", "objects"], path).strip()
    with tempfile.TemporaryDirectory(dir=dest) as tmp:
        git(["init", "-q", "--bare", tmp], dest)
        alone = {**os.environ, "GIT_DIR": tmp, "GIT_OBJECT_DIRECTORY": os.path.join(tmp, "objects")}
        both = {**alone, "GIT_ALTERNATE_OBJECT_DIRECTORIES": objects}
        bundle = os.path.join(dest, "branch.bundle")
        if os.path.exists(bundle):
            git(["bundle", "unbundle", bundle], tmp, timeout=600, env=both)
        held = set(git(["cat-file", "--batch-all-objects", "--batch-check=%(objectname)"], tmp, env=alone).split())
        need = git(["rev-list", "--objects", ref, *(["--not", base] if base else [])], path, timeout=600)
        if lost := {ln.split()[0] for ln in need.splitlines()} - held:
            raise CannotSave(f"the saved branch lacks {len(lost)} objects of the work")
        for name in patches:
            saved, mine = ({**both, "GIT_INDEX_FILE": os.path.join(tmp, name + end)} for end in (".saved", ".mine"))
            git(["read-tree", ref], tmp, env={**saved, "GIT_DIR": git(["rev-parse", "--absolute-git-dir"], path).strip()})
            if patches[name]:
                git(["apply", "--cached", os.path.join(dest, name)], tmp, env=saved)
            shutil.copy2(git(["rev-parse", "--path-format=absolute", "--git-path", "index"], path).strip(), mine["GIT_INDEX_FILE"])
            del mine["GIT_DIR"]
            if name == "uncommitted.patch":
                git(["add", "-u"], path, env=mine)
            if git(["write-tree"], tmp, env=saved) != git(["write-tree"], path, env=mine):
                raise CannotSave(f"the edits that {name} restores are not the edits in the folder")


def _make(repo, name, sha):
    """A new, private archive folder; never one that exists."""
    stem = os.path.join(os.environ.get("WORKTREE_ARCHIVE") or ARCHIVE, os.path.basename(repo), f"{re.sub(r'[^A-Za-z0-9._-]', '-', name)}-{sha[:9]}")
    dest, n = stem, 1
    while os.path.exists(dest):
        n += 1
        dest = f"{stem}-{n}"
    os.makedirs(dest, mode=0o700)
    return dest


def record(out_dir, stamp, text):
    """Add to the recovery file of the day, and return its path. Locked: the daily job and a
    /repo-tidy run can write at the same time."""
    os.makedirs(out_dir, exist_ok=True)
    path = os.path.join(out_dir, f"worktree-apply-{stamp}.txt")
    with open(path, "a", encoding="utf-8") as fh:  # path-contained: fixed name in the log folder
        fcntl.flock(fh, fcntl.LOCK_EX)
        fh.write(text)
    return path


def _note(dest, source, repo, branch, sha, files, how):
    with open(os.path.join(dest, "SAVED.txt"), "w", encoding="utf-8") as fh:  # single-writer: this run made dest  # path-contained: a fixed name
        fh.write(f"from: {source}\nrepo: {repo}\nbranch: {branch}\ncommit: {sha}\nfiles: {files}\n"
                 "restore:\n" + "".join(f"  {h}\n" for h in how if h))


def _diff(path, *staged):
    """A patch that `git apply` can read, whatever the diff settings of the user or the repo are."""
    return subprocess.run(["git", "-C", path, "diff", *staged, "--binary", "--no-color", "--no-ext-diff", "--no-textconv",
                           "--src-prefix=a/", "--dst-prefix=b/", "HEAD"], capture_output=True, check=True).stdout


def all_work(repo, path, unmerged):
    """All that a removal would lose. The same before and after the copy, or the copy is not whole."""
    patches = {"uncommitted.patch": _diff(path), "staged.patch": _diff(path, "--cached")} if unmerged else {}
    if patches and patches["staged.patch"] == patches["uncommitted.patch"]:
        del patches["staged.patch"]
    return git(["rev-parse", "HEAD"], path).strip(), changes(path), leftovers(repo, path), patches


def _fill(dest, repo, path, state, base, unmerged):
    sha, _, rels, patches = state
    how = [f"copy a file back from {shlex.quote(dest + '/files/')}"] if rels else []
    for rel in rels:
        src, out = os.path.join(path, rel), os.path.join(dest, "files", rel)
        os.makedirs(os.path.dirname(out), exist_ok=True)
        shutil.copy2(src, out, follow_symlinks=False)
        if not _same(src, out):
            raise CannotSave(f"the copy of {rel} is not the same as the file")
    branch = git(["branch", "--show-current"], path).strip()
    if unmerged:
        how.append(_bundle(path, dest, base, f"refs/heads/{branch}" if branch else "HEAD"))
    for name, patch in patches.items():
        if patch:
            with open(os.path.join(dest, name), "wb") as fh:  # single-writer: this run made dest  # path-contained: two fixed names
                fh.write(patch)
            how.append(shlex.join(["git", "apply", os.path.join(dest, name)]) + f"   # on commit {sha[:9]}")
    if unmerged:
        _prove(path, dest, base, "HEAD", patches)
    _note(dest, path, repo, branch or "(none)", sha, len(rels), how)


def save(repo, path, base=None, unmerged=False):
    """Copy the leftovers (with `unmerged`: also the commits and the uncommitted edits), check
    each copy, and return the archive folder; None when there is nothing to save. Raises when
    something in the worktree changed during the copy."""
    state = all_work(repo, path, unmerged)
    _check_filters(path)
    if inner := _left_out(path, state[1]):
        raise CannotSave(f"the copy would not hold the repository in {inner}")
    if not state[2] and not unmerged:
        return None
    dest = _make(repo, os.path.basename(path), state[0])
    try:
        _fill(dest, repo, path, state, base, unmerged)
        if all_work(repo, path, unmerged) != state:
            raise CannotSave("something in it changed during the copy")
    except BaseException:
        shutil.rmtree(dest, ignore_errors=True)  # half a copy looks like a whole one later
        raise
    return dest


def save_branch(repo, branch, base):
    """The same for a branch that no worktree has checked out."""
    ref = f"refs/heads/{branch}"
    sha = git(["rev-parse", ref], repo).strip()
    dest = _make(repo, branch, sha)
    try:
        how = _bundle(repo, dest, base, ref)
        _prove(repo, dest, base, ref)
        _note(dest, repo, repo, branch, sha, 0, [how])
    except BaseException:
        shutil.rmtree(dest, ignore_errors=True)
        raise
    return dest
