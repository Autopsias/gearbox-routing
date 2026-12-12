"""Plan identity and the lock primitive of the uv lifecycle protocol (contract §5).

Moved out of uv_envs.py (500-line limit); uv_envs re-exports every name. A plan's lock
and tombstone are named by ``plan_hash``, so the name must come from the folder, never
from the caller's spelling: when the folder exists but its stored name cannot be read,
this module refuses instead of guessing.
"""
import contextlib
import fcntl
import hashlib
import os
import stat
from pathlib import Path


class LockRefused(Exception):
    pass


class LockBusy(LockRefused):
    """Another holder has the lock (non-blocking: never a wait). Teardown records
    ``uv_cleanup: pending`` on it; every other caller treats it as LockRefused."""


def _stored_path(p):
    """The path the file system stores for EXISTING folder ``p`` (macOS ``F_GETPATH`` on an
    open descriptor: stored case, no ``/System/Volumes/Data`` firmlink prefix; elsewhere
    ``p``, already realpath-canonical). None when ``p`` is missing. LockRefused when ``p``
    exists but cannot be opened or named: its spelling would split the plan's lock."""
    try:
        fd = os.open(p, os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC)
    except (FileNotFoundError, NotADirectoryError):
        return None
    except OSError as e:
        raise LockRefused(f"cannot open {p} to learn its stored name: {e}") from e
    try:
        get = getattr(fcntl, "F_GETPATH", None)   # macOS; elsewhere realpath is canonical
        if get is None:
            return str(p)
        return os.fsdecode(fcntl.fcntl(fd, get, bytes(1024)).split(b"\0", 1)[0])
    except OSError as e:
        raise LockRefused(f"cannot read the stored name of {p}: {e}") from e
    finally:
        os.close(fd)


def folder_identity(path):
    """ONE name per folder, whatever the spelling (case, firmlink prefix, symlink, ``..``,
    ``//``), stable across a reboot (no st_dev). A missing tail keeps its spelling under the
    nearest existing folder, so a removed plan folder keeps the name it had."""
    p = Path(os.path.realpath(Path(path).expanduser().absolute()))
    rest = []
    while (canon := _stored_path(p)) is None and p != p.parent:
        rest.insert(0, p.name)
        p = p.parent
    return str(Path(canon or p, *rest))


def plan_hash(plan_dir):
    """12 hex of ``folder_identity(plan_dir)``: the name of the plan's gate cache, lock and tombstone."""
    return hashlib.sha256(folder_identity(plan_dir).encode()).hexdigest()[:12]


def key_of(plan_dir, session_id, write_root):
    """16 hex of plan, session and write root: the name of a session's uv base folder."""
    raw = f"{folder_identity(plan_dir)}|{session_id}|{folder_identity(write_root)}"
    return hashlib.sha256(raw.encode()).hexdigest()[:16]


@contextlib.contextmanager
def lock_file(path, shared, busy):
    """Hold lock file ``path`` (shared or exclusive, non-blocking) for the block. LockBusy
    with ``busy`` when another holder blocks it; any other OSError (open, fstat, fchmod,
    flock) is LockRefused naming the file and the cause. The file is never deleted."""
    try:
        fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    except OSError as e:
        raise LockRefused(f"cannot open the lock file {path}: {e}") from e
    try:
        try:
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid():
                raise LockRefused(f"untrusted lock file {path}: not a regular file of this user")
            os.fchmod(fd, 0o600)
            fcntl.flock(fd, (fcntl.LOCK_SH if shared else fcntl.LOCK_EX) | fcntl.LOCK_NB)
        except BlockingIOError:
            raise LockBusy(f"{busy} (lock {path} is busy)") from None
        except OSError as e:
            raise LockRefused(f"cannot take the lock file {path}: {e}") from e
        yield path
    finally:
        os.close(fd)   # closing the descriptor releases the lock
