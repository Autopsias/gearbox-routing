"""Three-way merge of `_plans_index.md` BY PLAN PATH.

A row is `- **[title](_plans/<slug>/PLAN.html)** ...`. A rebuild REPLACES a plan's row (new
counts), so a line union keeps both versions. Here each plan's row is one unit: the merge keeps
our change to it when `theirs` did not touch it, and stops only when both sides changed the same
plan's row differently. Lines that are not plan rows (the header) keep the add-only rule."""
import contextlib
import fcntl
import os
import re
import sys
import time
from collections import Counter
from pathlib import Path

INDEX = "_plans_index.md"
ROW = re.compile(rb"\]\((_plans/[^/)]+)/")


@contextlib.contextmanager
def exclusive_lock(index_path, deadline=None, now_fn=time.time):
    """plan-builder's own lock on the index (`plan_index.exclusive_lock`); yields the file's text.
    With `deadline` the wait stops there (TimeoutError), as every wait in the publish window does."""
    scripts = str(Path(__file__).resolve().parents[2] / "plan-builder" / "scripts")
    if scripts not in sys.path:
        sys.path.insert(0, scripts)
    import plan_index  # noqa: PLC0415
    if deadline is None:
        with plan_index.exclusive_lock(index_path) as text:
            yield text
        return
    if float(now_fn()) >= float(deadline):
        raise TimeoutError("publish window expired before the plans index lock")
    fd = os.open(Path(index_path).parent, os.O_RDONLY)  # the same lock: a flock on the folder
    try:
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                left = float(deadline) - float(now_fn())
                if left <= 0:
                    raise TimeoutError("publish window expired waiting for the plans index lock") from None
                time.sleep(min(0.05, left))
        if float(now_fn()) >= float(deadline):
            raise TimeoutError("publish window expired after taking the plans index lock")
        yield Path(index_path).read_text() if Path(index_path).is_file() else ""
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)


def _lines(data):
    return [ln if ln.endswith(b"\n") else ln + b"\n" for ln in data.splitlines(keepends=True)]


def _split(data):
    """`(rows by plan path -> tuple of lines, the other lines)`."""
    rows, rest = {}, []
    for ln in _lines(data):
        m = ROW.search(ln)
        if m:
            rows[m.group(1)] = (*rows.get(m.group(1), ()), ln)
        else:
            rest.append(ln)
    return rows, rest


def reconcile(base, theirs, mine):
    """The merged file bytes, or None when the two sides cannot both be kept."""
    (b, b_rest), (t, t_rest), (m, m_rest) = _split(base), _split(theirs), _split(mine)
    if (Counter(b_rest) - Counter(m_rest)) or (Counter(b_rest) - Counter(t_rest)):
        return None                               # a header line was changed or removed: not ours to merge
    resolved = {}
    for key in {*b, *t, *m}:
        if m.get(key) == b.get(key):
            resolved[key] = t.get(key)
        elif t.get(key) in (b.get(key), m.get(key)):
            resolved[key] = m.get(key)
        else:
            return None
    out, seen = [], set()
    for ln in _lines(theirs):
        match = ROW.search(ln)
        if not match:
            out.append(ln)
        elif match.group(1) not in seen:
            seen.add(match.group(1))
            out.extend(resolved[match.group(1)] or ())
    for key in m:                                 # rows new on our side, in our order
        if key not in seen and resolved.get(key):
            out.extend(resolved[key])
    extra = Counter(m_rest) - Counter(t_rest)
    for ln in m_rest:
        if extra[ln]:
            extra[ln] -= 1
            out.append(ln)
    return b"".join(out)


def index_verdict(owner, index, blobs):
    """`("reconciled", our bytes)` when our index merges with the target's by plan row, else `("blocks", None)`.
    `blobs` are `git cat-file` results for the index at the pinned head and at the target."""
    p = Path(owner) / index
    if any(b.returncode for b in blobs) or p.is_symlink() or p.resolve() != Path(owner).resolve() / index \
            or not p.is_file():
        return "blocks", None
    mine = p.read_bytes()
    return ("reconciled", mine) if reconcile(blobs[0].stdout, blobs[1].stdout, mine) is not None else ("blocks", None)


def atomic_write(dest, data, deadline=None, now_fn=time.time):
    """`dest` whole or not at all: a temp file beside it, fsynced, then renamed onto it (a stop mid-write
    never leaves a short index; the folder lock survives the rename). The window is read again after the
    slow flush, just before the rename; a failed write leaves no temp file."""
    tmp = dest.with_name(f".{dest.name}.{os.getpid()}.tmp")
    try:
        with open(tmp,  # path-contained: beside dest, which the caller took from resolve_inside or our state dir
                  "wb") as fh:  # single-writer: the caller holds the index lock or the shared checkout lock
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        if deadline is not None and float(now_fn()) >= float(deadline):
            raise TimeoutError("publish window expired while the plans index was staged")
        os.replace(tmp,  # path-contained: beside dest, as above
                   dest)  # single-writer: as above
    finally:
        tmp.unlink(missing_ok=True)


def holds_rows(copy):
    """True when a saved copy of the index holds plan rows. It is never put back by line union: a
    rebuild may have replaced a row, and a union would keep both versions."""
    return ROW.search(copy.read_bytes()) is not None


def write_index(dest, blob, mine, rc=0, deadline=None, now_fn=time.time):
    """Our index rows back over what is there now (the merged file, or the old one after a failed
    merge), under the lock the plan builder takes to write it. Read again under the lock: a plan
    built meanwhile is kept. After a failed merge our file keeps its order and the lines written
    since follow it; after a good merge the merged file does. Rows that cannot merge change nothing:
    ValueError, and our copy stays in `ff-saved`. `blob` is the index at the pinned head."""
    if blob.returncode:
        raise ValueError("the plans index is not in the pinned commit")
    base = blob.stdout
    with exclusive_lock(dest, deadline, now_fn) as now:
        now_b = now.encode()
        merged = mine if now_b == base else (reconcile(base, mine, now_b) if rc else reconcile(base, now_b, mine))
        if merged is None:
            raise ValueError("the plans index rows changed under the lock and cannot merge")
        if deadline is not None and float(now_fn()) >= float(deadline):
            raise TimeoutError("publish window expired before the plans index write")
        atomic_write(dest, merged, deadline, now_fn)
