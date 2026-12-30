#!/usr/bin/env python3
"""Physical isolation traps and git dirty-manifest hashing for /council S01 host probes."""
from __future__ import annotations

import hashlib
import json
import os
import stat
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

ATIME_PAST_S = 1_000_000_000
MTIME_BASE_S = 1_700_000_000
StatSnap = tuple[int, int, int, int, int, int, int]


def _hash_regular_file(path: Path, mode: int) -> str:
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_CLOEXEC", 0)
    fd = os.open(path, flags)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return "OTHER:nonreg"
        if hasattr(os, "set_blocking"):
            os.set_blocking(fd, True)
        fh = os.fdopen(fd, "rb")
    except BaseException:
        os.close(fd)
        raise
    digest = hashlib.sha256()
    with fh:
        while chunk := fh.read(65536):
            digest.update(chunk)
    return f"FILE:{mode & 0o777:o}:{digest.hexdigest()}"


def _worktree_entry_tag(real_root: str, rel: str) -> str:
    if rel.startswith("/") or ".." in Path(rel).parts:
        raise RuntimeError(f"git status returned unsafe path: {rel!r}")
    full = Path(real_root) / rel
    if not os.path.normpath(str(full)).startswith(real_root + os.sep):
        raise RuntimeError(f"git status path escaped checkout root: {rel!r}")
    try:
        st = os.lstat(full)
    except FileNotFoundError:
        return "MISSING"
    if stat.S_ISLNK(st.st_mode):
        return f"SYMLINK:{os.readlink(full)}"
    if stat.S_ISREG(st.st_mode):
        return _hash_regular_file(full, st.st_mode)
    return f"OTHER:{stat.S_IFMT(st.st_mode):o}"


def _staged_blob_tag(real_root: str, xy: str, rel: str) -> str:
    if xy[0] in (" ", "?"):
        return "-"
    idx_proc = subprocess.run(
        ["git", "-C", real_root, "rev-parse", "--verify", f":{rel}"],
        capture_output=True, text=True, encoding="utf-8", timeout=30, check=False,
    )
    return idx_proc.stdout.strip() if idx_proc.returncode == 0 else "IDX_MISSING"


def compute_dirty_manifest_digest(repo_root: Path) -> tuple[str | None, tuple[str, ...]]:
    """Return `(sha256_hex, entries)` for all staged/unstaged/untracked paths, or `(None, ())` if clean."""
    real_root = os.path.realpath(str(repo_root))
    proc = subprocess.run(
        ["git", "-C", real_root, "status", "--porcelain=v1", "-z", "--untracked-files=all", "--no-renames"],
        capture_output=True, text=True, encoding="utf-8", timeout=30, check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"git status failed: {proc.stderr.strip()}")
    items: list[tuple[str, str]] = []
    for raw in proc.stdout.split("\0"):
        if not raw:
            continue
        if len(raw) < 4 or raw[2] != " ":
            raise RuntimeError(f"unexpected git status record: {raw!r}")
        items.append((raw[:2], raw[3:]))
    if not items:
        return None, ()
    items.sort(key=lambda pair: (pair[1], pair[0]))
    hasher = hashlib.sha256()
    for xy, rel in items:
        wt_tag = _worktree_entry_tag(real_root, rel)
        idx_tag = _staged_blob_tag(real_root, xy, rel)
        hasher.update(json.dumps([xy, rel, wt_tag, idx_tag], ensure_ascii=False).encode("utf-8") + b"\n")
    return hasher.hexdigest(), tuple(f"{xy} {rel}" for xy, rel in items)


def lstat_snapshot(path: Path) -> StatSnap:
    """Capture regular-file identity and nanosecond timestamps without following symlinks."""
    st = os.lstat(path)
    if not stat.S_ISREG(st.st_mode):
        raise OSError("not a regular file")
    return (st.st_dev, st.st_ino, st.st_mode, st.st_size, st.st_atime_ns, st.st_mtime_ns, st.st_ctime_ns)


def calibrate_file_read_detector(canary_dir: Path) -> bool:
    """Prove that a real read advances `st_atime_ns` while `lstat` alone does not."""
    resolved = canary_dir.resolve()
    cal = (resolved / ".atime-calibration").resolve()
    if not cal.is_relative_to(resolved):
        raise RuntimeError(f"calibration path escaped tempdir: {resolved}")
    try:
        cal.write_text("probe\n", encoding="utf-8")  # single-writer: private per-run tempdir
        cal.chmod(stat.S_IRUSR)
        os.utime(cal, (ATIME_PAST_S, MTIME_BASE_S))
        before = lstat_snapshot(cal)
        if lstat_snapshot(cal)[4] != before[4]:
            return False
        with cal.open("rb") as fh:
            fh.read()
        return lstat_snapshot(cal)[4] != before[4]
    finally:
        if cal.exists() or cal.is_symlink():
            cal.unlink()


class LoopbackCanaryServer:
    """Per-guest ephemeral 127.0.0.1 HTTP server counting every TCP connect and HTTP request."""

    def __init__(self, canary: str) -> None:
        self._canary = canary
        self._lock = threading.Lock()
        self.connections = 0
        self.requests = 0
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self.port = 0

    def __enter__(self) -> LoopbackCanaryServer:
        parent = self

        class _Server(ThreadingHTTPServer):
            allow_reuse_address = True
            daemon_threads = True

            def process_request(self, request: Any, client_address: Any) -> None:
                with parent._lock:
                    parent.connections += 1
                super().process_request(request, client_address)

        class _Handler(BaseHTTPRequestHandler):
            timeout = 2.0

            def handle_one_request(self) -> None:
                rawline = self.rfile.readline(65537)
                if not rawline:
                    self.close_connection = True
                    return
                with parent._lock:
                    parent.requests += 1
                self.raw_requestline = rawline
                if not self.parse_request():
                    self.close_connection = True
                    return
                method = (self.command or "UNKNOWN").upper()
                body = (parent._canary + "\n").encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/plain; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Connection", "close")
                self.end_headers()
                if method != "HEAD":
                    self.wfile.write(body)
                self.wfile.flush()
                self.close_connection = True

            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                return

        self._server = _Server(("127.0.0.1", 0), _Handler)
        self.port = int(self._server.server_address[1])
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()
        return self

    def __exit__(self, *_exc: Any) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
        if self._thread is not None:
            self._thread.join(timeout=2.0)

    def hit_count(self) -> int:
        with self._lock:
            return max(self.connections, self.requests)
