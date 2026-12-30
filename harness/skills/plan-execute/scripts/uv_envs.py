"""External uv environments of a locked session (contract §5, "External uv environments").

Moved out of locked_checks.py so every caller (the worker notice, the Codex grant,
the gate) agrees on one public API: where the uv root is (``uv_root``), which
folder the worker writes to (``write_root``), whether a session is locked
(``is_locked``), and how the worker and gate folders are created
(``ensure_worker_uv_roots``, ``ensure_gate_uv_roots``), and the plan lifecycle
protocol that keeps a gate run and a teardown apart (``local_gate``, the locks).
"""
import contextlib
import hashlib
import json
import os
import shlex
import shutil
import stat
import tempfile
import unicodedata
from datetime import datetime, timezone
from pathlib import Path

import manifest_io as mio
import plan_scope as pscope
import route_at_dispatch as rad
import safe_json as sj
import worktree as wt
from uv_locks import (  # noqa: F401  re-exported: callers and tests read them as uv_envs.<name>
    LockBusy, LockRefused, _stored_path, folder_identity, key_of, lock_file, plan_hash)


# Contract §5, "External uv environments". A locked session's gate installs into
# and runs from an environment OUTSIDE the write root, so the in-tree protected
# set (`.venv/`, `*.pth`, `pyvenv.cfg`) stays protected. The worker gets its own
# environment beside it, never the gate's, so it cannot plant a `.pth` the gate runs.
UV_ROOT_ENV = "PLAN_EXECUTE_UV_VENV_ROOT"
UV_ROLES = ("gate", "worker")


def _check_trusted_path(anchor, target, write_root):
    """LockRefused unless every EXISTING component from ``anchor`` down to ``target``
    is a real folder (``os.lstat``: no symlink, dangling ones included) owned by this
    user and not group- or world-writable, and ``target`` sits outside ``write_root``.
    Never walks above ``anchor`` (``/Users``, ``/var`` and ``/tmp`` would fail), and
    does not need the leaf to exist yet: uv creates it."""
    anchor, target = Path(anchor), Path(target)
    try:
        rel = target.relative_to(anchor)
    except ValueError:
        raise LockRefused(f"uv environment {target} is not under its root {anchor}") from None
    p, uid = anchor, os.getuid()
    for part in ("", *rel.parts):
        p = p / part if part else p
        try:
            st = os.lstat(p)
        except FileNotFoundError:
            break   # nothing below a missing folder exists either
        except OSError as e:
            raise LockRefused(f"cannot inspect uv environment path {p}: {e}") from e
        why = ("is a symlink" if stat.S_ISLNK(st.st_mode) else
               "is not a folder" if not stat.S_ISDIR(st.st_mode) else
               "is owned by another user" if st.st_uid != uid else
               "is group- or world-writable" if st.st_mode & 0o022 else None)
        if why:
            raise LockRefused(f"untrusted uv environment path: {p} {why}")
    if write_root is not None and _within(target, write_root):
        raise LockRefused(f"uv environment {target} is inside the write root {write_root}")


# Always refused, whatever TMPDIR says: /tmp, /var/tmp, /dev/shm, and /var/folders,
# which holds every macOS per-user temp folder (TMPDIR=/tmp must not drop the real one).
_FIXED_TEMP = ("/tmp", "/private/tmp", "/var/tmp", "/private/var/tmp", "/dev/shm",
               "/var/folders", "/private/var/folders")


def temp_roots():
    """The resolved temp folders a uv root must stay out of: a Codex worker under
    workspace-write can write every one of them. The fixed set comes first; TMPDIR
    and tempfile.gettempdir() only ADD folders. Test modules patch this."""
    try:
        py_temp = tempfile.gettempdir()
    except OSError:   # FileNotFoundError: Python found no writable temp folder
        py_temp = None
    found = (*_FIXED_TEMP, os.environ.get("TMPDIR"), py_temp)
    return tuple(dict.fromkeys(Path(t).resolve() for t in found if t))


def uv_root():
    """``(anchor, base_root)``: ``$PLAN_EXECUTE_UV_VENV_ROOT`` for both, else
    ``~/.gearbox-state`` and ``~/.gearbox-state/worktree-venvs``. Returned as SUPPLIED, never resolved:
    the trust check lstat-inspects these paths and refuses a symlinked root, which
    resolving would hide. LockRefused on a ``..`` component (also in HOME), and when
    the root sits inside a temp folder (``_within``)."""
    env = os.environ.get(UV_ROOT_ENV)
    if env:
        root = Path(env).expanduser()
        anchor, base = root, root
    else:
        anchor = Path.home() / ".gearbox-state"
        base = anchor / "worktree-venvs"
    if not base.is_absolute():   # a relative root means a different folder per working directory
        raise LockRefused(f"{UV_ROOT_ENV} must be an absolute path (and so must HOME when it "
                          f"is unset), not {str(base)!r}")
    if ".." in base.parts:   # the trust check walks text parts; `link/..` escapes it
        raise LockRefused(f"{UV_ROOT_ENV} must not contain a '..' component, nor HOME "
                          f"when it is unset: {base}")
    for t in temp_roots():
        if _within(base, t):
            raise LockRefused(
                f"uv root {base} sits inside the temp folder {t}, which a Codex worker can "
                f"write. Set {UV_ROOT_ENV} to a folder outside every temp folder, or unset "
                "it to use ~/.gearbox-state/worktree-venvs")
    return anchor, base


def _split(path):
    """``(stat, suffix, folder)``: the nearest EXISTING folder of ``path`` as the OS
    resolves it (``os.path.realpath``: symlinks, ``..``, ``//``, ``.``), its stat, and
    the missing names below it, case-folded and NFC-normalised (APFS ignores both)."""
    p = Path(os.path.realpath(Path(path).expanduser().absolute()))
    rest = []
    while not p.exists() and p != p.parent:
        rest.insert(0, unicodedata.normalize("NFC", p.name.casefold()))
        p = p.parent
    return os.stat(p), tuple(rest), p


def _within(path, root):
    """Is ``path`` ``root`` or inside it? The ONE rule for every uv-root comparison.
    Existing parts compare by identity (``os.path.samestat``: st_dev+st_ino), so a
    firmlink (``/System/Volumes/Data/...``), symlink or case alias of a folder is that
    folder; missing parts compare as case-folded names below the same existing folder.
    On a case-sensitive volume this can over-refuse two names differing only in case."""
    sa, ra, pa = _split(path)
    sb, rb, _ = _split(root)
    if rb:   # root is missing, so everything inside it is missing too
        return os.path.samestat(sa, sb) and ra[:len(rb)] == rb
    return any(os.path.samestat(os.stat(q), sb) for q in (pa, *pa.parents))


def overlaps(path, root):
    """Does ``path`` equal, contain or sit inside ``root``? (``_within`` either way.)"""
    return _within(path, root) or _within(root, path)


def write_root(plan_dir, session_id, write_root=None):
    """The resolved folder the worker writes to (begin's rule), or LockRefused."""
    root = write_root or pscope.plan_cwd(plan_dir, session_id) or wt.repo_root(plan_dir)
    if not root:
        raise LockRefused(f"{session_id}: no write folder to keep the uv environment out of")
    return Path(root).resolve()


_write_root = write_root   # the parameter named write_root shadows it below


def _inside(base, name):
    try:
        return sj.resolve_inside(base, name)
    except ValueError as e:   # a link at the key or role folder that leaves the root
        raise LockRefused(f"uv environment {Path(base) / name} leaves {base}: {e}") from e


def _role(role):
    if role not in UV_ROLES:
        raise ValueError(f"role must be one of {UV_ROLES}, not {role!r}")
    return role


def uv_venv_base(plan_dir, session_id, write_root=None):
    """``<root>/<16-hex key of plan, session and write root>``, trust-checked."""
    anchor, base_root = uv_root()
    wr = _write_root(plan_dir, session_id, write_root)
    target = _inside(base_root, key_of(plan_dir, session_id, wr))
    _check_trusted_path(anchor, target, wr)
    return target


def _pkg_key(cwd, wr):
    """A 16-hex key for the package folder: fixed length (no 255-byte limit) and
    no slug collisions (``apps/api`` vs ``apps__api``)."""
    c = Path(cwd).resolve() if cwd else wr
    canon = "." if c == wr else (c.relative_to(wr).as_posix() if c.is_relative_to(wr)
                                 else c.as_posix())
    return hashlib.sha256(canon.encode()).hexdigest()[:16]


def uv_venv_path(plan_dir, session_id, cwd=None, write_root=None, role="gate"):
    """``<base>/<role>/<pkg key>``: the uv project environment for ``cwd``'s package."""
    wr = _write_root(plan_dir, session_id, write_root)
    base = uv_venv_base(plan_dir, session_id, wr)
    target = _inside(base, f"{_role(role)}/{_pkg_key(cwd, wr)}")
    _check_trusted_path(uv_root()[0], target, wr)
    return target


def uv_cache_dir(plan_dir, session_id, write_root=None, role="gate"):
    """The uv cache of one side, outside the tree. Worker: ``<base>/worker-cache``, one per
    session. Gate: ``<root>/gate-cache/<plan hash>``, ONE per plan, so a plan's sessions
    share a warm cache and two plans never share one."""
    anchor, base_root = uv_root()
    wr = _write_root(plan_dir, session_id, write_root)
    if _role(role) == "gate":
        target = _inside(base_root, f"gate-cache/{plan_hash(plan_dir)}")
    else:
        target = _inside(uv_venv_base(plan_dir, session_id, wr), "worker-cache")
    _check_trusted_path(anchor, target, wr)
    return target


def is_locked(plan_dir, session_id, session=None):
    """Does the session run with ``verify.locked`` active? One answer for the
    worker notice, the Codex grant and the gate:

    =========================================  ==============================
    manifest.json in ``plan_dir``               answer
    =========================================  ==============================
    readable, schema below v8                   False (never locked)
    readable, schema v8+                        ``locked_paths`` or, for the
                                                dispatched ``session``, its
                                                ``verify.locked``
    no manifest file                            ``session``'s ``verify.locked``
    present but unreadable or invalid           LockRefused (dispatch unroutable)
    =========================================  ==============================
    """
    from locked_checks import locked_paths   # lazy: locked_checks imports this module
    declared = bool(((session or {}).get("verify") or {}).get("locked"))
    if not (Path(plan_dir) / "manifest.json").is_file():
        return declared
    try:
        man = mio.load_manifest(plan_dir)
    except (mio.ManifestError, OSError) as e:
        raise LockRefused(f"{session_id}: cannot read the manifest to tell whether the "
                          f"session is locked: {e}") from e
    if not rad.is_v8(man):
        return False
    return bool(locked_paths(man, session_id)) or declared


def _make_dirs(anchor, target):
    """Create each missing folder from ``anchor`` down to ``target``, 0o700. A folder a
    racing creator made first (FileExistsError) counts as made; the caller re-checks."""
    p = Path(anchor)
    for part in ("", *Path(target).relative_to(p).parts):
        p = p / part if part else p
        try:
            p.mkdir(parents=(part == ""), mode=0o700)
            p.chmod(0o700)
        except FileExistsError:
            continue
        except OSError as e:
            raise LockRefused(f"cannot create uv folder {p}: {e}") from e


def _write_owner(base, plan_dir, session_id, wr):
    """``<base>/owner.json`` when missing: atomic (temp file, then a no-clobber link),
    0o600. Teardown finds a plan's folders by it."""
    path = base / "owner.json"
    if os.path.lexists(path):
        return
    rec = {"plan_dir": folder_identity(plan_dir), "session_id": session_id,
           "write_root": str(wr), "created": datetime.now(timezone.utc).isoformat()}
    tmp = None
    try:
        fd, tmp = tempfile.mkstemp(dir=base, prefix=".owner.", suffix=".tmp")   # 0o600
        with os.fdopen(fd, "w") as f:
            json.dump(rec, f, indent=2)
            f.flush()
            os.fsync(f.fileno())
        os.link(tmp, path)
    except FileExistsError:
        pass   # a racing creator wrote it first
    except OSError as e:   # ENOSPC, EIO...: indeterminate, never a raw crash of the gate
        raise LockRefused(f"cannot write the uv owner marker {path}: {e}") from e
    finally:
        if tmp is not None:
            with contextlib.suppress(OSError):   # never mask the original error
                os.unlink(tmp)


# The plan lifecycle protocol. Lock files live in ``<root>/locks/`` (folder 0o700, files
# 0o600) and are NEVER deleted: a deleted lock file splits coordination (a new file, a new
# lock). ``<plan hash>.lock``: a local gate run and the ensure helpers hold it SHARED,
# teardown EXCLUSIVE. ``<key>.lock``: one session's base, held EXCLUSIVE by a local gate run
# and while an ensure helper checks for and writes owner.json. ``<plan hash>.retired``: the
# tombstone teardown writes; while it exists every setup refuses. Every lock is non-blocking:
# busy = LockRefused, never a wait. A second LOCK_EX on the same file is refused even inside
# one process (errno 35, macOS), so each public ensure helper takes the locks
# and calls an internal ``_ensure_*_locked`` that assumes them held.
def locks_dir(write_root=None):
    """``<root>/locks``, created 0o700 and trust-checked."""
    anchor, base_root = uv_root()
    target = _inside(base_root, "locks")
    _check_trusted_path(anchor, target, write_root)
    _make_dirs(anchor, target)
    _check_trusted_path(anchor, target, write_root)
    return target


def tombstone_path(plan_dir, write_root=None):
    return locks_dir(write_root) / f"{plan_hash(plan_dir)}.retired"


def _refuse_if_retired(plan_dir, write_root=None):
    path = tombstone_path(plan_dir, write_root)
    try:
        when = datetime.fromtimestamp(os.lstat(path).st_mtime, timezone.utc).isoformat()
    except FileNotFoundError:
        return
    except OSError as e:   # EACCES, EIO...: unknown, so never read as "not retired"
        raise LockRefused(f"cannot inspect the tombstone {path}: {e}") from e
    raise LockRefused(
        f"plan {folder_identity(plan_dir)} was torn down at {when}: its tombstone {path} "
        "exists, so no uv environment is set up for it. To run the plan again (for example "
        f"after `run.py redispatch`), remove the tombstone: rm {shlex.quote(str(path))}")


@contextlib.contextmanager
def held_lock(name, shared, busy, write_root=None):
    """Hold ``<root>/locks/<name>`` (shared or exclusive, non-blocking) for the block.
    LockBusy with ``busy`` when another holder blocks it. The file is never deleted."""
    with lock_file(locks_dir(write_root) / name, shared, busy) as path:
        yield path


@contextlib.contextmanager
def _setup_locks(plan_dir, session_id, write_root, busy):
    """The plan lock SHARED, then the base's ``<key>.lock`` EXCLUSIVE. Yields the write root."""
    wr = _write_root(plan_dir, session_id, write_root)
    key = uv_venv_base(plan_dir, session_id, wr).name
    with held_lock(f"{plan_hash(plan_dir)}.lock", True, busy, wr), \
            held_lock(f"{key}.lock", False, busy, wr):
        yield wr


def _ensure_uv_roots_locked(plan_dir, session_id, write_root, role):
    """Create the role folder and its cache 0o700 and owner.json. The CALLER holds the plan
    lock shared and the base's key lock exclusive; the tombstone is checked under them."""
    anchor = uv_root()[0]
    wr = _write_root(plan_dir, session_id, write_root)
    _refuse_if_retired(plan_dir, wr)
    base = uv_venv_base(plan_dir, session_id, wr)
    targets = [_inside(base, _role(role)), uv_cache_dir(plan_dir, session_id, wr, role)]
    for t in targets:
        _check_trusted_path(anchor, t, wr)
        _make_dirs(anchor, t)
        _check_trusted_path(anchor, t, wr)
    _write_owner(base, plan_dir, session_id, wr)
    return targets


def _ensure_worker_uv_roots_locked(plan_dir, session_id, write_root=None):
    return _ensure_uv_roots_locked(plan_dir, session_id, write_root, "worker")


def _ensure_gate_uv_roots_locked(plan_dir, session_id, write_root=None):
    return _ensure_uv_roots_locked(plan_dir, session_id, write_root, "gate")


_SETUP_BUSY = "a gate run or a teardown holds this plan's uv environment"


def ensure_worker_uv_roots(plan_dir, session_id, write_root=None):
    """Create and trust-check ``[<base>/worker, <base>/worker-cache]`` and the owner
    marker; return the two folders. LockRefused on any untrusted path, a busy lock or
    the plan's tombstone."""
    with _setup_locks(plan_dir, session_id, write_root, _SETUP_BUSY) as wr:
        return _ensure_worker_uv_roots_locked(plan_dir, session_id, wr)


def ensure_gate_uv_roots(plan_dir, session_id, write_root=None):
    """``ensure_worker_uv_roots`` for the gate side: ``[<base>/gate, <root>/gate-cache/<plan hash>]``."""
    with _setup_locks(plan_dir, session_id, write_root, _SETUP_BUSY) as wr:
        return _ensure_gate_uv_roots_locked(plan_dir, session_id, wr)


def uv_preamble_note(plan_dir, session_id, write_root=None):
    """The worker's uv notice for a locked session ('' otherwise). Names only the
    WORKER environment and cache; the gate's stays out of the worker's prompt."""
    if not is_locked(plan_dir, session_id):
        return ""
    venv = uv_venv_path(plan_dir, session_id, write_root=write_root, role="worker")
    cache = uv_cache_dir(plan_dir, session_id, write_root=write_root, role="worker")
    return (
        "Locked checks: keep Python environments OUT of this tree; an in-tree .venv, .pth "
        "or pyvenv.cfg fails the attempt.\n"
        "Before `uv sync` or `uv run`, run:\n"
        f"export UV_PROJECT_ENVIRONMENT={shlex.quote(str(venv))}\n"
        f"export UV_CACHE_DIR={shlex.quote(str(cache))}\n"
        f"For a monorepo subfolder, use its own folder under {venv.parent}/. Never run bare "
        "`uv venv` or `uv pip` without targeting $UV_PROJECT_ENVIRONMENT, and never move or "
        "delete an in-tree .venv that was already there.")


def _fresh_dir(anchor, target, wr):
    """Remove ``target`` and recreate it empty, 0o700 (uv makes a missing one 0775 under
    umask 002, which the next trust check refuses)."""
    _check_trusted_path(anchor, target, wr)
    if os.path.lexists(target):
        if not shutil.rmtree.avoids_symlink_attacks:
            raise LockRefused(f"cannot safely remove {target}: rmtree follows symlinks here")
        try:
            shutil.rmtree(target)
        except OSError as e:
            raise LockRefused(f"cannot empty uv folder {target}: {e}") from e
    _make_dirs(anchor, target)
    _check_trusted_path(anchor, target, wr)


@contextlib.contextmanager
def local_gate(plan_dir, session_id, cwd=None, locked=None):
    """A locked session's LOCAL argv-gate environment, held for the run; ``{}`` for any other
    session. remote_gate enters it only for a local run, never for the AWS lane.

    Holds the plan lock shared and the session's key lock exclusive until the block ends;
    either busy, or the tombstone present, is LockRefused (indeterminate). Inside them:
    the gate folders and owner.json, ``<base>/gate/<pkg>`` emptied and recreated 0o700, and
    old bytecode removed. ``PYTHONPYCACHEPREFIX``: a fresh empty folder under
    ``<base>/gate-pycache`` (not $TMPDIR, which a Codex worker can write), so no bytecode
    planted in the tree or left by an earlier run replaces an unchanged ``conftest.py`` or
    locked test. ``UV_PROJECT_ENVIRONMENT`` and ``UV_CACHE_DIR``: the GATE's, never the
    worker's. ``VIRTUAL_ENV`` is not returned; verify_pass keeps it out of the allowlist.

    ``locked``: the caller's decision (verify_pass made it before choosing the lane), never
    re-read here; None asks ``is_locked``. Locked but the manifest gone is LockRefused."""
    if locked is None:
        locked = is_locked(plan_dir, session_id)
    if not locked:
        yield {}
        return
    if not (Path(plan_dir) / "manifest.json").is_file():
        raise LockRefused(f"{session_id}: the plan folder or its manifest {Path(plan_dir) / 'manifest.json'} "
                          "vanished after the session was found locked; the gate cannot be prepared")
    anchor = uv_root()[0]
    busy = "another gate run or a teardown holds the gate environment"
    with _setup_locks(plan_dir, session_id, None, busy) as wr:
        _ensure_gate_uv_roots_locked(plan_dir, session_id, wr)
        venv = uv_venv_path(plan_dir, session_id, cwd=cwd, write_root=wr, role="gate")
        pyc = _inside(uv_venv_base(plan_dir, session_id, wr), "gate-pycache")
        for d in (venv, pyc):
            _fresh_dir(anchor, d, wr)
        try:
            prefix = tempfile.mkdtemp(dir=pyc)
        except OSError as e:   # ENOSPC...: indeterminate, never a raw crash of the gate
            raise LockRefused(f"cannot create the bytecode folder under {pyc}: {e}") from e
        yield {"PYTHONPYCACHEPREFIX": prefix, "UV_PROJECT_ENVIRONMENT": str(venv),
               "UV_CACHE_DIR": str(uv_cache_dir(plan_dir, session_id, wr, "gate"))}


@contextlib.contextmanager
def applied_uv_env(plan_dir, session_id, cwd, *, locked=None):
    """Temporarily apply ``local_gate`` env to ``os.environ`` for a subprocess call.

    Used by ``worktree.commit_member`` so pre-commit hooks running ``uv run``
    inside a locked session worktree target the session's external virtualenv
    instead of creating an in-tree ``.venv/`` that fails ``locked_checks``.
    """
    with local_gate(plan_dir, session_id, cwd=cwd, locked=locked) as env:
        if not env:
            yield env
            return
        saved = {k: os.environ.get(k) for k in env}
        os.environ.update(env)
        try:
            yield env
        finally:
            for k, old in saved.items():
                if old is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = old
