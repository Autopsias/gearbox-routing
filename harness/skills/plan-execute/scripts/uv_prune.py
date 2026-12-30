"""Remove a plan's external uv environments when it ends, and old unmarked ones by hand
(contract §5, "External uv environments", cleanup).

Three entry points. The first two are called through plan_teardown.py, the third by `run.py plan`:

* ``prune_plan_uv(plan_dir)``: write the plan's tombstone (no lock needed; it stops new
  setups), take the plan lock EXCLUSIVE without waiting, then remove every key folder
  whose ``owner.json`` names this plan and whose key recomputes from it, and the plan's
  gate cache. Busy = ``uv_cleanup: pending`` and a retry command, never a wait.
* ``prune_unmarked(apply)``: list key folders with no ``owner.json`` (made before markers
  existed) with their size and age; with ``apply``, remove one only when, under its key
  lock, it still has no marker, nothing inside changed for 7 days and ``lsof`` lists no
  open file inside it.
* ``prune_finished_workers(plan_dir, statuses)``: a finished session's worker environment and cache,
  while the plan still runs. The gate side stays: land runs the gates again.

Every removal goes through a directory descriptor without following links: the child is
opened ``O_NOFOLLOW``, renamed to ``.<name>.deleting`` inside its parent, checked to be
the same folder (st_dev + st_ino), then removed by a symlink-safe ``shutil.rmtree``. The
rename refuses an occupied ``.deleting`` name, and a swapped folder is renamed back. A
retry removes a ``.<key>.deleting`` folder only when the saved marker copy names its
st_dev + st_ino. The anchor, the root, the ``locks`` folder and every lock file are never
removed.
"""
import ctypes
import errno
import json
import os
import re
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import safe_json as sj
import uv_envs as uve

KEY = re.compile(r"[0-9a-f]{16}")
DELETING = re.compile(r"\.([0-9a-f]{16})\.deleting")
FIELDS = ("plan_dir", "session_id", "write_root")
MIN_IDLE_DAYS = 7
_DIR = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
_PLAN_BUSY = "a gate run or setup of this plan holds its uv environment; teardown does not wait"
_KEY_BUSY = "a setup or gate run holds this uv folder"


def retry_command(plan_dir):
    script = Path(__file__).resolve().parent / "plan_teardown.py"
    return shlex.join(["python3", str(script), "--prune-plan-uv", str(plan_dir)])


def _key_of_name(name):
    if KEY.fullmatch(name):
        return name
    m = DELETING.fullmatch(name)
    return m.group(1) if m else None


def _read_json(name, dir_fd):
    """The dict in ``name`` under ``dir_fd``; None when missing. ValueError for a link, a
    non-regular file, an unreadable file or anything that is not one JSON object."""
    try:
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, dir_fd=dir_fd)
    except FileNotFoundError:
        return None
    except OSError as e:   # ELOOP: a symlink
        raise ValueError(f"cannot open {name} without following links: {e}") from e
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ValueError(f"{name} is not a regular file")
        data = os.read(fd, 1 << 16)
    finally:
        os.close(fd)
    rec = sj.load_dict(data)
    if rec is None:
        raise ValueError(f"{name} is not one JSON object")
    return rec


def _check_marker(rec, key, plan_id):
    """ValueError unless ``rec`` holds the three fields as strings, its key recomputes to
    ``key``, and its plan folder is this plan."""
    bad = [f for f in FIELDS if not isinstance(rec.get(f), str)]
    if bad:
        raise ValueError(f"marker field(s) {', '.join(bad)} missing or not a string")
    try:
        got = uve.key_of(rec["plan_dir"], rec["session_id"], rec["write_root"])
        same_plan = uve.folder_identity(rec["plan_dir"]) == plan_id
    except uve.LockRefused as e:
        raise ValueError(f"cannot recompute the key: {e}") from e
    if got != key:
        raise ValueError(f"marker key {got} does not match the folder key {key}")
    if not same_plan:
        raise ValueError("another plan")


def _is_ours(rec, key, plan_id):
    try:
        _check_marker(rec, key, plan_id)
        return True
    except ValueError:
        return False


def _saved_copy(locks_fd, key, plan_id):
    """The VALID saved marker copy ``<root>/locks/<key>.deleting.json``, else None."""
    try:
        rec = _read_json(f"{key}.deleting.json", locks_fd)
        if rec is not None:
            _check_marker(rec, key, plan_id)
        return rec
    except ValueError:
        return None


def _save_copy(locks, rec, key):
    """Atomic (temp file, then os.replace), 0o600."""
    fd, tmp = tempfile.mkstemp(dir=locks, prefix=f".{key}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(rec, f)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, locks / f"{key}.deleting.json")
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def _same_folder(rec, st):
    """True only when ``rec`` names st_dev + st_ino (ints) equal to ``st``'s."""
    dev, ino = rec.get("folder_dev"), rec.get("folder_ino")
    return all(type(v) is int for v in (dev, ino)) and (dev, ino) == (st.st_dev, st.st_ino)


def _rename_excl(src, dst, dir_fd):
    """Rename inside ``dir_fd``; FileExistsError when ``dst`` exists (never replaces)."""
    libc = ctypes.CDLL(None, use_errno=True)
    fn, flag = ((getattr(libc, "renameatx_np", None), 0x4) if sys.platform == "darwin"
                else (getattr(libc, "renameat2", None), 0x1))   # RENAME_EXCL / RENAME_NOREPLACE
    if fn is None:   # no atomic call: check, then rename (callers hold the plan or key lock)
        if _exists(dst, dir_fd):
            raise FileExistsError(errno.EEXIST, "staging name occupied", dst)
        return os.rename(src, dst, src_dir_fd=dir_fd, dst_dir_fd=dir_fd)
    if fn(dir_fd, os.fsencode(src), dir_fd, os.fsencode(dst), flag) != 0:
        err = ctypes.get_errno()
        raise OSError(err, f"cannot rename {src} to {dst}: {os.strerror(err)}", dst)


def _remove(parent_fd, name, gone, child_fd, recheck=None):
    """Rename ``name`` to ``gone`` inside ``parent_fd`` (unless it carries that name; an
    occupied ``gone`` refuses), check it is still the folder ``child_fd`` holds, run
    ``recheck(gone)`` (a reason string keeps it), and remove it. A swapped folder or a
    recheck reason renames it back to ``name``. OSError/ValueError on refusal."""
    if name != gone:
        _rename_excl(name, gone, parent_fd)
    st, held = os.stat(gone, dir_fd=parent_fd, follow_symlinks=False), os.fstat(child_fd)
    why = None
    if (st.st_dev, st.st_ino) != (held.st_dev, held.st_ino):
        why = f"{gone} is not the folder that was checked (swapped); not removed"
    elif recheck is not None:
        why = recheck(gone)
    if why:
        if name != gone:
            _rename_excl(gone, name, parent_fd)
        raise ValueError(why)
    shutil.rmtree(gone, dir_fd=parent_fd)


def _sweep_keys(root_fd, locks, locks_fd, plan_id, out):
    for name in sorted(os.listdir(root_fd)):
        key = _key_of_name(name)
        if key is None:
            continue
        try:
            child_fd = os.open(name, _DIR, dir_fd=root_fd)
        except OSError as e:
            out["kept"].append({"folder": name, "why": f"not opened as a real folder: {e}", "own": False})
            continue
        own, gone = False, f".{key}.deleting"
        try:
            held = os.fstat(child_fd)
            copy = _saved_copy(locks_fd, key, plan_id)
            rec = _read_json("owner.json", child_fd)
            if rec is None and name == key:
                continue   # unmarked: only --prune-unmarked-uv may remove it
            if name == gone:   # a retry: only the very folder an earlier run checked
                own = copy is not None or rec is not None and _is_ours(rec, key, plan_id)
                if copy is None or not _same_folder(copy, held):
                    raise ValueError("no saved marker copy names this staged folder's st_dev + "
                                     "st_ino (replaced, or saved before identities were kept)")
                rec = copy
            _check_marker(rec, key, plan_id)
            own = True
            if name != gone:
                if _exists(gone, root_fd):
                    raise ValueError(f"the staging name {gone} is occupied; not renamed")
                if copy is None or not _same_folder(copy, held):   # no staged folder needs it
                    _save_copy(locks, {**rec, "folder_dev": held.st_dev, "folder_ino": held.st_ino}, key)
            _remove(root_fd, name, gone, child_fd)
            os.unlink(f"{key}.deleting.json", dir_fd=locks_fd)   # only after rmtree completed
            out["removed"].append(name)
        except (OSError, ValueError) as e:
            if str(e) != "another plan":
                out["kept"].append({"folder": name, "why": str(e), "own": own})
        finally:
            os.close(child_fd)


def _sweep_gate_cache(root_fd, phash, out):
    try:
        gc_fd = os.open("gate-cache", _DIR, dir_fd=root_fd)
    except FileNotFoundError:
        return
    try:
        for name in (phash, f".{phash}.deleting"):
            try:
                child_fd = os.open(name, _DIR, dir_fd=gc_fd)
            except FileNotFoundError:
                continue
            try:
                _remove(gc_fd, name, f".{phash}.deleting", child_fd)
                out["removed"].append(f"gate-cache/{name}")
            except (OSError, ValueError) as e:
                out["kept"].append({"folder": f"gate-cache/{name}", "why": str(e), "own": True})
            finally:
                os.close(child_fd)
    finally:
        os.close(gc_fd)


def write_tombstone(plan_dir):
    """Create ``<root>/locks/<plan hash>.retired`` once (O_EXCL: an existing one stays)."""
    path = uve.tombstone_path(plan_dir)
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    except FileExistsError:
        return path
    try:
        os.write(fd, json.dumps({"plan_dir": uve.folder_identity(plan_dir),
                                 "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}).encode())
    finally:
        os.close(fd)
    return path


def prune_plan_uv(plan_dir, *, tombstone=True):
    """Step 1 of teardown. Never raises: ``uv_cleanup`` is ``done``, ``incomplete`` (a folder
    of this plan was validated but not removed), ``pending`` (the plan lock is busy) or
    ``failed`` (``error`` says why). ``retry`` names the command for the last three.
    ``tombstone=False`` (uv_merged.py): the plan has no recorded end, so setups stay allowed."""
    out = {"uv_cleanup": "failed", "removed": [], "kept": [], "retry": retry_command(plan_dir)}
    try:
        if not shutil.rmtree.avoids_symlink_attacks:
            raise uve.LockRefused("shutil.rmtree follows symlinks on this platform; nothing removed")
        base_root = uve.uv_root()[1]
        plan_id, phash = uve.folder_identity(plan_dir), uve.plan_hash(plan_dir)
        if tombstone:
            write_tombstone(plan_dir)
        locks = uve.locks_dir()
        with uve.held_lock(f"{phash}.lock", False, _PLAN_BUSY):
            root_fd = os.open(base_root, _DIR)
            locks_fd = os.open("locks", _DIR, dir_fd=root_fd)
            try:
                _sweep_keys(root_fd, locks, locks_fd, plan_id, out)
                _sweep_gate_cache(root_fd, phash, out)
            finally:
                os.close(locks_fd)
                os.close(root_fd)
        out["uv_cleanup"] = "incomplete" if any(k["own"] for k in out["kept"]) else "done"
    except uve.LockBusy as e:
        out.update(uv_cleanup="pending", error=str(e))
    except (uve.LockRefused, OSError) as e:
        out["error"] = str(e)
    return out


# ---- finished sessions of a plan that still runs ------------------------------------
FINISHED = ("DONE", "WONTFIX", "DEFERRED")


def prune_finished_workers(plan_dir, statuses):
    """Remove the worker environment and cache of every finished session, and return the staged paths.
    Under the session's locks each folder is only RENAMED; a detached process deletes it, so
    `plan` never waits for minutes of unlinking. A busy lock or an error leaves the folder for
    the next `plan` or for teardown. Never raises. A redispatched session gets a new one."""
    staged = []
    try:
        base_root, plan_id = uve.uv_root()[1], uve.folder_identity(plan_dir)
        names = [n for n in os.listdir(base_root) if KEY.fullmatch(n)]
    except (uve.LockRefused, OSError):
        return staged
    for key in names:
        base = base_root / key
        try:
            fd = os.open(base, _DIR)
            try:
                rec = _read_json("owner.json", fd)
                if rec is None or rec.get("plan_dir") != plan_id or statuses.get(rec.get("session_id")) not in FINISHED:
                    continue
                _check_marker(rec, key, plan_id)
                found = [n for n in os.listdir(fd) if n in ("worker", "worker-cache")]
                staged += [str(base / n) for n in os.listdir(fd) if n.startswith(".worker") and n.endswith(".deleting")]
                if not found:
                    continue
                with uve.held_lock(f"{uve.plan_hash(plan_dir)}.lock", True, _PLAN_BUSY), \
                        uve.held_lock(f"{key}.lock", False, _KEY_BUSY):
                    for n in found:
                        gone = f".{n}.{time.time_ns()}.deleting"
                        os.rename(n, gone, src_dir_fd=fd, dst_dir_fd=fd)  # single-writer: held_lock flocks <key>.lock
                        staged.append(str(base / gone))
            finally:
                os.close(fd)
        except (uve.LockRefused, OSError, ValueError):
            continue
    if staged:
        try:
            subprocess.Popen([sys.executable, "-I", "-c", "import shutil, sys\nfor p in sys.argv[1:]: shutil.rmtree(p, True)", *staged],
                             cwd="/", start_new_session=True, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except OSError:
            pass   # the next `plan` finds the .deleting folders again
    return staged


# ---- --prune-unmarked-uv: key folders made before owner markers existed --------------
def _raise(err):
    raise err


def _changed(st):
    """The later of mtime and ctime: a copy that keeps an old mtime (cp -p, tar, a uv
    hardlink from the wheel cache) still sets a fresh ctime."""
    return max(st.st_mtime, st.st_ctime)


def _scan(name, dir_fd, top=True):
    """``(newest change, bytes on disk)`` of folder ``name`` and everything inside it,
    without following links; a change is the later of mtime and ctime. ``top=False``
    leaves out ``name`` itself (the staging rename sets its ctime). OSError when any part
    cannot be read: a folder it cannot list may hold a recent file, so the caller treats
    it as not idle."""
    st = os.stat(name, dir_fd=dir_fd, follow_symlinks=False)
    newest, size = (_changed(st) if top else 0.0), st.st_blocks * 512
    for _, dirs, files, fd in os.fwalk(name, dir_fd=dir_fd, onerror=_raise):
        for n in (*dirs, *files):
            try:
                s = os.stat(n, dir_fd=fd, follow_symlinks=False)
            except FileNotFoundError:
                continue
            newest, size = max(newest, _changed(s)), size + s.st_blocks * 512
    return newest, size


def _idle(path):
    """True only when ``lsof +D`` ran and no OTHER process has a file open under ``path``
    (this process holds the folder's own descriptor while it checks)."""
    try:
        p = subprocess.run(["lsof", "-t", "+D", str(path)], capture_output=True, text=True, timeout=300)
    except (OSError, subprocess.TimeoutExpired):
        return False
    # Measured (macOS lsof): exit 1 both when nothing is open and when only this
    # process is listed. Any stderr output (a warning) means the check was not complete.
    others = set(p.stdout.split()) - {str(os.getpid())}
    return p.returncode in (0, 1) and not others and not p.stderr.strip()


def _human(n):
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.1f} {unit}" if unit != "B" else f"{n} B"
        n /= 1024


def _apply_one(base_root, root_fd, name, key, now):
    """Remove one unmarked folder, re-checking everything under its key lock."""
    try:
        with uve.held_lock(f"{key}.lock", False, _KEY_BUSY):
            child_fd = os.open(name, _DIR, dir_fd=root_fd)
            try:
                if _read_json("owner.json", child_fd) is not None:
                    return "kept: an owner marker appeared"
                first = _scan(name, root_fd)[0]
                if now - first < MIN_IDLE_DAYS * 86400:
                    return f"kept: something inside changed in the last {MIN_IDLE_DAYS} days"
                if not _idle(base_root / name):
                    return "kept: lsof lists an open file inside it, or lsof could not check"
                _remove(root_fd, name, f".{key}.deleting", child_fd,
                        lambda gone: _still_idle(gone, root_fd, now, first))
                return "removed"
            finally:
                os.close(child_fd)
    except (uve.LockRefused, OSError, ValueError) as e:
        return f"kept: {e}"


def _still_idle(gone, root_fd, now, first):
    """None when nothing inside the staged folder changed since the first scan (``first``,
    its newest change) and all of it is still 7 days old; else why it stays. The folder
    itself is left out: the staging rename just set its ctime."""
    try:
        newest = _scan(gone, root_fd, top=False)[0]
    except OSError as e:
        return f"cannot read everything inside it ({e}), so it is not known to be idle"
    if newest > first or now - newest < MIN_IDLE_DAYS * 86400:
        return f"something inside changed during the checks (within {MIN_IDLE_DAYS} days)"
    return None


def prune_unmarked(apply=False, now=None):
    """Dry run by default: every key folder with no owner.json, its size and age."""
    now = time.time() if now is None else now
    base_root = uve.uv_root()[1]
    rows = []
    if not os.path.isdir(base_root):
        return {"root": str(base_root), "apply": apply, "folders": rows}
    root_fd = os.open(base_root, _DIR)
    try:
        locks_fd = None
        try:
            locks_fd = os.open("locks", _DIR, dir_fd=root_fd)
        except FileNotFoundError:
            pass
        try:
            _list_unmarked(base_root, root_fd, locks_fd, apply, now, rows)
        finally:
            if locks_fd is not None:
                os.close(locks_fd)
    finally:
        os.close(root_fd)
    return {"root": str(base_root), "apply": apply, "min_idle_days": MIN_IDLE_DAYS, "folders": rows}


def _list_unmarked(base_root, root_fd, locks_fd, apply, now, rows):
    for name in sorted(os.listdir(root_fd)):
        key = _key_of_name(name)
        if key is None:
            continue
        try:
            child_fd = os.open(name, _DIR, dir_fd=root_fd)
        except OSError:
            continue   # a link or a file: never followed, never removed
        try:
            marked = _exists("owner.json", child_fd)
        finally:
            os.close(child_fd)
        if marked or (name != key and locks_fd is not None and _exists(f"{key}.deleting.json", locks_fd)):
            continue   # marked, or a teardown's half-done removal: teardown retries it
        try:
            newest, size = _scan(name, root_fd)
        except OSError as e:   # unreadable inside: never treated as idle, never renamed
            why = f"cannot read everything inside it ({e}), so it is not known to be idle"
            rows.append({"folder": str(Path(base_root) / name), "old_enough": False, "why": why,
                         **({"result": f"kept: {why}"} if apply else {})})
            continue
        age = (now - newest) / 86400
        row = {"folder": str(Path(base_root) / name), "size": _human(size), "size_bytes": size,
               "newest_change": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(newest)),
               "idle_days": round(age, 1), "old_enough": age >= MIN_IDLE_DAYS}
        if apply and row["old_enough"]:
            row["result"] = _apply_one(Path(base_root), root_fd, name, key, now)
        rows.append(row)


def _exists(name, dir_fd):
    try:
        os.stat(name, dir_fd=dir_fd, follow_symlinks=False)
        return True
    except FileNotFoundError:
        return False
