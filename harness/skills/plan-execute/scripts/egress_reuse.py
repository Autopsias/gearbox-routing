"""One `begin` run scans identical content once (2026-12-27: five clean worktrees of one commit cost 9 minutes).

Only a CLEAN answer is remembered, only in this process. The proof that two trees hold the same content is git's:
same HEAD tree and nothing changed or untracked, with the cases where git says "clean" over other bytes closed
(the index's cached answers and hidden bits, replaced objects, another work tree, checkout filters, links, submodules). Scanner, rule files and allowlist must match too.
Any doubt gives no key, and no key means a full scan. Reading every byte instead cost as much as the scan.
The `.env*` walk and the config checks are not reused: they read files git does not see, so they run for every tree.
"""
import hashlib
import os
import stat
import subprocess
import tempfile
from pathlib import Path

# The repository's own settings may not weaken "clean"; a status killed at its limit may not leave an index.lock.
_STRICT = ("--no-optional-locks", "--no-replace-objects", "-c", "core.fsmonitor=false", "-c", "core.fileMode=true")
_LINK_MAX = 8 * 1024 * 1024   # a link target (a file or a whole folder) above this is not hashed: full scan


def _git(root, *args, stdin=None, index=None):
    """stdout of one git call; OSError when it fails or takes too long."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}   # only `root` names the repository
    if index:
        env["GIT_INDEX_FILE"] = index
    try:
        proc = subprocess.run(["git", *_STRICT, "-C", str(root), *args], input=stdin, capture_output=True, timeout=60,
                              check=False, env=env)
    except subprocess.TimeoutExpired as e:
        raise OSError(f"git {args[0]} timed out") from e
    if proc.returncode != 0:
        raise OSError(f"git {args[0]} exited {proc.returncode}")
    return proc.stdout


def _digest(path):
    return hashlib.sha256(Path(path).read_bytes()).digest()


def _raise(error):
    raise error


def _outside(target):
    """The digest of a file or folder outside the tree; OSError for a device, a pipe, a link in the folder, or too much."""
    if not os.path.isdir(target):
        files, names = [target], [b""]
    else:
        files, names = [], []
        for folder, dirs, inside in os.walk(target, onerror=_raise):
            dirs.sort()
            files += [os.path.join(folder, n) for n in (*dirs, *sorted(inside))]
        names = [os.fsencode(os.path.relpath(f, target)) for f in files]
    total, out = 0, hashlib.sha256()
    for name, path in zip(names, files, strict=True):
        st = os.lstat(path)
        if stat.S_ISDIR(st.st_mode):
            continue
        total += st.st_size
        if not stat.S_ISREG(st.st_mode) or total > _LINK_MAX:
            raise OSError(f"{path} is not read for the reuse")
        out.update(hashlib.sha256(name).digest() + _digest(path))
    return out.digest()


def _links(real_root, staged):
    """What each tracked link reaches that the HEAD tree does not name, or None when that cannot be proved."""
    tracked = {os.fsdecode(path) for meta, path in staged if meta[:2] == b"10"}
    out = []
    for meta, path in staged:
        full = os.path.join(real_root, os.fsdecode(path))
        if meta.startswith(b"160000"):
            if os.path.lexists(full) and os.listdir(full):   # a checked-out submodule has its own content
                return None
        elif meta.startswith(b"120000"):
            target = os.path.realpath(full)
            if not target.startswith(real_root + os.sep):   # outside the tree: its bytes go into the key
                out.append((path, target, _outside(target) if os.path.exists(target) else None))
            elif os.path.relpath(target, real_root) not in tracked and os.path.exists(target):
                return None
    return tuple(out)


def _tree_proof(real_root):
    """(HEAD tree, linked content) for a work tree whose files are what that tree says, else None."""
    top = os.fsdecode(_git(real_root, "rev-parse", "--show-toplevel")).removesuffix("\n")
    if os.path.realpath(top) != str(real_root):   # a subfolder, or `core.worktree` names another folder
        return None
    with tempfile.TemporaryDirectory(prefix="egress-reuse-") as tmp:
        index = os.path.join(tmp, "index")   # new, so git reads every file: the tree's own index can hold a false "clean"
        _git(real_root, "read-tree", "HEAD", index=index)
        if _git(real_root, "status", "--porcelain", "--untracked-files=all", "--ignore-submodules=none", index=index):
            return None
        listed = _git(real_root, "ls-files", "-s", "-z", index=index)
        names = _git(real_root, "ls-files", "-z", index=index)
    if _git(real_root, "ls-files", "-z") != names:   # the scan reads what the tree's OWN index names (`git add -f` of an
        return None                                  # ignored file, `git rm --cached`), and `status` above cannot see that
    staged = [e.split(b"\t", 1) for e in listed.split(b"\0") if e]
    paths = b"".join(path + b"\0" for _, path in staged)
    attrs = _git(real_root, "check-attr", "--stdin", "-z", "filter", "ident", "working-tree-encoding", stdin=paths)
    if any(value not in (b"unspecified", b"unset") for value in attrs.split(b"\0")[2::3]):
        return None
    links = _links(str(real_root), staged)
    if links is None:
        return None
    return _git(real_root, "rev-parse", "--verify", "HEAD^{tree}"), links


def _key(exe, real_root, rules, extra_roots, allow):
    """What the scan's answer depends on, or None when that cannot be proved."""
    if rules == real_root:   # no commit (and outside a git work tree every git call below fails)
        return None
    try:
        folders = []
        for folder in map(str, extra_roots):
            if not folder.startswith(str(real_root) + os.sep):   # the target of a link: the same folder for every tree
                folders.append((folder, _outside(folder)))
            elif os.listdir(folder):   # in the tree, only an empty submodule folder adds nothing
                return None
        proof = _tree_proof(real_root)
        if proof is None:
            return None
        st = os.stat(exe)
        prefix = str(real_root).lower() + os.sep   # allowlist entries are lowercased realpaths
        allowed = frozenset("./" + a[len(prefix):] if a.startswith(prefix) else a for a in allow)
        return (proof, tuple(folders), os.path.realpath(exe), st.st_size, st.st_mtime_ns, allowed,
                tuple(_digest(Path(rules) / n) for n in (".gitleaks.toml", ".gitleaksignore")))
    except OSError:
        return None


class Reuse:
    """The clean answers of one `begin`."""

    def __init__(self):
        self._clean, self._pending = set(), (None, ())

    def seen(self, *scan):
        """True when this exact scan already came back clean."""
        key = _key(*scan)
        self._pending = (key, scan)
        return key is not None and key in self._clean

    def clean(self):
        """The scan `seen` last saw found nothing: remember it, if the content did not move meanwhile."""
        key, scan = self._pending
        self._pending = (None, ())
        if key is not None and _key(*scan) == key:
            self._clean.add(key)
