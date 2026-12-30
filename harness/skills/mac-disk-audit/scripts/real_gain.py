"""How much space deleting some folders together gives back on APFS. Deletes nothing."""
from __future__ import annotations

import ctypes
import os
import struct
from pathlib import Path

from session_temp import print_unsaved_code


def private_bytes(path: str) -> int:
    """Bytes of ``path`` that no APFS clone shares (macOS getattrlist, ATTR_CMNEXT_PRIVATESIZE)."""
    libc = ctypes.CDLL(None, use_errno=True)
    want = struct.pack("=HHIIIII", 5, 0, 0, 0, 0, 0, 0x8)  # struct attrlist; only forkattr is set
    buf = ctypes.create_string_buffer(64)
    options = ctypes.c_ulong(0x1 | 0x20)  # FSOPT_NOFOLLOW | FSOPT_ATTR_CMN_EXTENDED
    if libc.getattrlist(os.fsencode(path), want, buf, ctypes.c_size_t(64), options):
        raise OSError(ctypes.get_errno(), "getattrlist failed", path)
    return int(struct.unpack_from("<q", buf.raw, 4)[0])


def real_gain(roots: list[Path]) -> tuple[int, int, int]:
    """(at least, at most, unreadable entries) for deleting ``roots`` together. On 2026-12-24
    environments of 30 GB by `du` gave back 2.5 GB. A hard link outside ``roots`` keeps its blocks.
    The low end misses blocks that only files inside ``roots`` share with each other."""
    links: dict[tuple[int, int], int] = {}
    low = high = 0
    errors: list[OSError] = []
    for root in roots:
        for folder, _, names in os.walk(root, onerror=errors.append):
            for name in names:
                path = os.path.join(folder, name)
                try:
                    st = os.lstat(path)
                    key = (st.st_dev, st.st_ino)
                    links[key] = links.get(key, 0) + 1
                    if links[key] == 1:
                        high += st.st_blocks * 512
                    if links[key] == st.st_nlink:
                        low += private_bytes(path)
                except OSError as e:
                    errors.append(e)
    return low, high, len(errors)


def print_real_gain(dirs: list[str]) -> int:
    paths = {Path(d).expanduser().resolve() for d in dirs}  # a file must count once: no repeats or nested folders
    if missing := sorted(str(p) for p in paths if not p.is_dir()):
        print(f"not a folder: {', '.join(missing)}")
        return 2
    roots = sorted(p for p in paths if not paths & set(p.parents))
    low, high, errors = real_gain(roots)
    print(f"Deleting these {len(paths)} folder(s) gives back at least {low / 1e9:.2f} GB, at most {high / 1e9:.2f} GB (du).")
    if errors:
        print(f"  WARN: {errors} entries could not be read, so both numbers can be too low")
    print_unsaved_code(roots)
    return 0
