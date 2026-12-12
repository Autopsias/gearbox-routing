"""Where a claim points: file:line locations and the one area-path rule (used through proof_verdict)."""
import os
from pathlib import Path, PurePosixPath


def split_at(spec):
    """('file', line) from 'file:line', or None."""
    f, _, n = str(spec).rpartition(":")
    ok = f and n.isascii() and n.isdigit() and len(n) <= 9      # a longer number is no line: refused, not a ValueError
    return (f, int(n)) if ok and int(n) > 0 else None


def loc_key(copy, spec):
    """What a file:line points at, so two spellings of one line compare equal ('src/r.py:02', 'src/./r.py:2',
    'SRC/r.py:2' on a case-insensitive disk): (device, inode, line) when the file exists in the copy, else
    the normalised path and line. None when `spec` is not a file:line."""
    loc = split_at(spec)
    if not loc:
        return None
    f, n = loc
    try:
        st = os.stat(Path(copy) / f)
        return st.st_dev, st.st_ino, n
    except (OSError, ValueError):
        return PurePosixPath(f).as_posix(), n


def check_location(copy, spec):
    """None when file:line exists in the copy, else the problem."""
    loc = split_at(spec)
    if not loc:
        return f"bad location {spec!r}"
    f, n = loc
    if Path(f).is_absolute() or ".." in Path(f).parts:
        return f"location leaves the copy: {spec}"
    p = Path(copy) / f
    if any(q.is_symlink() for q in [p, *p.parents] if q != Path(copy) and Path(copy) in q.parents):
        return f"location goes through a symlink: {spec}"
    if not p.is_file():
        return f"{f} does not exist in the copy"
    if n > len(p.read_text(errors="replace").splitlines()):
        return f"{spec} is past the end of the file"
    return None


def in_paths(file, paths):
    """True when `file` is an area path or under one; `.` is the whole repo. The one rule for area validation
    (correctness_areas), the run's --paths and the verdict; './src' and 'src/' are 'src'."""
    f = PurePosixPath(file).as_posix()
    return any(q == "." or f == q or f.startswith(q + "/") for q in (PurePosixPath(p).as_posix() for p in paths if p))
