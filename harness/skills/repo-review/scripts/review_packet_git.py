#!/usr/bin/env python3
"""review_packet_git.py — shadow-GIT_DIR isolated Git inspection for /repo-review.

Stdlib-only. Never exposes a target repository's .git/config, include.path,
includeIf, hooks, info/attributes, or config.worktree to git. Validates repo
config syntax via `git config --file` (no --includes), copies only allowlisted
format/case settings into a private 0o700 shadow GIT_DIR, and passes
--ignore-submodules=all so neither parent nor submodule config can execute code.
"""
from __future__ import annotations

import hashlib
import os
import shutil
import stat
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import review_io as rio
import review_packet_fs as rpf
import review_packet_policy as rpp

_GIT_SAFE_CONFIG_ARGS: tuple[str, ...] = (
    "--no-optional-locks",
    "-c", "core.fsmonitor=false",
    "-c", "core.untrackedCache=false",
    "-c", "core.hooksPath=/dev/null",
    "-c", "core.attributesFile=/dev/null",
    "-c", "core.sshCommand=false",
    "-c", "core.pager=cat",
    "-c", "core.askPass=",
    "-c", "core.editor=false",
    "-c", "core.gitProxy=",
    "-c", "core.alternateRefsCommand=",
    "-c", "diff.external=",
    "-c", "diff.ignoreSubmodules=all",
    "-c", "credential.helper=",
    "-c", "protocol.ext.allow=never",
    "-c", "submodule.recurse=false",
    "-c", "status.submoduleSummary=false",
    "-c", "log.showSignature=false",
    "-c", "safe.bareRepository=explicit",
)

_ALLOWLISTED_CORE_BOOLS: frozenset[str] = frozenset({"filemode", "ignorecase", "precomposeunicode", "symlinks"})
_ALLOWLISTED_EXTENSIONS: dict[str, frozenset[str]] = {
    "objectformat": frozenset({"sha1", "sha256"}),
    "refstorage": frozenset({"files", "reftable"}),
    "preciousobjects": frozenset({"true", "false"}),
}
_IGNORED_SAFE_EXTENSIONS: frozenset[str] = frozenset({"worktreeconfig", "relativeworktrees"})
_MAX_SMALL_GIT_FILE = 4_096
_MAX_EXCLUDE_FILE = 1_048_576


@dataclass(frozen=True)
class GitSnapshot:
    is_git: bool
    head_commit: str | None
    head_short: str | None
    branch: str | None
    dirty: bool
    untracked_files: tuple[str, ...]
    git_error: str | None = None
    status_digest: str = ""


@dataclass(frozen=True)
class _GitLayout:
    work_tree: str
    git_dir: str
    common_dir: str
    rel_subpath: str


def _base_git_env(root: Path, safe_cwd: str) -> dict[str, str]:
    env = rio.safe_child_env(safe_cwd, target_root=root)
    env["PATH"] = rpf.safe_executable_path(root)
    env["GIT_CONFIG_NOSYSTEM"] = "1"
    env["GIT_CONFIG_GLOBAL"] = "/dev/null"
    env["GIT_ATTR_NOSYSTEM"] = "1"
    env["GIT_ATTR_GLOBAL"] = "/dev/null"
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["GIT_OPTIONAL_LOCKS"] = "0"
    env["GIT_PAGER"] = "cat"
    env["GIT_SSH_COMMAND"] = "false"
    env["GIT_ASKPASS"] = ""
    env["SSH_ASKPASS"] = ""
    env["GIT_EXTERNAL_DIFF"] = ""
    env["GIT_PROXY_COMMAND"] = ""
    env["GIT_ALLOW_PROTOCOL"] = ""
    env.pop("XDG_CONFIG_HOME", None)
    return env


def has_git_marker(root: Path | str) -> bool:
    cur = os.path.realpath(str(root))
    while True:
        if os.path.lexists(os.path.join(cur, ".git")):
            return True
        parent = os.path.dirname(cur)
        if parent == cur:
            return False
        cur = parent


def _read_small_regular_file(path: str, max_bytes: int) -> tuple[bytes | None, str | None]:
    real = os.path.realpath(path)
    try:
        lst = os.lstat(path)
    except FileNotFoundError:
        return None, "not_found"
    except OSError:
        return None, "stat_failed"
    if stat.S_ISLNK(lst.st_mode):
        return None, "symlink_rejected"
    return rpf.read_regular_file_bytes(Path(real), Path(os.path.sep), max_bytes=max_bytes)


def _verify_gitfile_target(cur_dir: str, cand_git_dir: str) -> bool:
    """Accept a .git file pointer only for a verified linked worktree or ancestor submodule."""
    real_cur = os.path.realpath(cur_dir)
    expected_dotgit = os.path.join(real_cur, ".git")
    back_raw, back_err = _read_small_regular_file(os.path.join(cand_git_dir, "gitdir"), _MAX_SMALL_GIT_FILE)
    if back_raw is not None and back_err is None:
        back_line = back_raw.decode("utf-8", errors="replace").splitlines()[0].strip() if back_raw else ""
        if back_line:
            resolved_back = (
                os.path.realpath(back_line)
                if os.path.isabs(back_line)
                else os.path.realpath(os.path.join(cand_git_dir, back_line))
            )
            if resolved_back == expected_dotgit:
                return True
    parent = os.path.dirname(real_cur)
    while parent != real_cur:
        modules_dir = os.path.join(parent, ".git", "modules")
        if os.path.isdir(modules_dir) and rpp.is_inside(cand_git_dir, os.path.realpath(modules_dir)):
            return True
        nxt = os.path.dirname(parent)
        if nxt == parent:
            break
        parent = nxt
    return False


def _resolve_gitfile_pointer(cur: str, dotgit: str) -> tuple[str | None, str | None, str | None]:
    raw, err = _read_small_regular_file(dotgit, _MAX_SMALL_GIT_FILE)
    if raw is None:
        return None, None, f"git_inspection_failed: dotgit_unreadable ({err})"
    first = raw.decode("utf-8", errors="replace").splitlines()[0].strip() if raw else ""
    if not first.startswith("gitdir:"):
        return None, None, "git_inspection_failed: invalid_gitfile"
    target_str = first[len("gitdir:"):].strip()
    if not target_str:
        return None, None, "git_inspection_failed: empty_gitfile"
    cand = os.path.realpath(target_str if os.path.isabs(target_str) else os.path.join(cur, target_str))
    if not os.path.isdir(cand) or not _verify_gitfile_target(cur, cand):
        return None, None, "git_inspection_failed: unverified_gitdir_pointer"
    cd_raw, _cd_err = _read_small_regular_file(os.path.join(cand, "commondir"), _MAX_SMALL_GIT_FILE)
    if cd_raw is not None:
        cd_line = cd_raw.decode("utf-8", errors="replace").splitlines()[0].strip() if cd_raw else ""
        common_dir = os.path.realpath(cd_line if os.path.isabs(cd_line) else os.path.join(cand, cd_line))
    else:
        common_dir = cand
    return cand, common_dir, None


def _resolve_git_layout(real_root: str) -> tuple[_GitLayout | None, str | None]:
    cur = real_root
    while True:
        dotgit = os.path.join(cur, ".git")
        try:
            lst = os.lstat(dotgit)
        except FileNotFoundError:
            parent = os.path.dirname(cur)
            if parent == cur:
                return None, None
            cur = parent
            continue
        except OSError:
            return None, "git_inspection_failed: dotgit_stat_failed"
        if stat.S_ISLNK(lst.st_mode):
            return None, "git_inspection_failed: symlink_git_entry"
        if stat.S_ISDIR(lst.st_mode):
            git_dir = os.path.realpath(dotgit)
            common_dir = git_dir
            break
        if not stat.S_ISREG(lst.st_mode):
            return None, "git_inspection_failed: non_regular_git_entry"
        git_dir_opt, common_dir_opt, ptr_err = _resolve_gitfile_pointer(cur, dotgit)
        if git_dir_opt is None or common_dir_opt is None:
            return None, ptr_err or "git_inspection_failed: invalid_gitfile"
        git_dir, common_dir = git_dir_opt, common_dir_opt
        break
    work_tree = os.path.realpath(cur)
    raw_sub = "" if real_root == work_tree else os.path.relpath(real_root, work_tree)
    rel_sub = raw_sub.replace("\\", "/") if rpp.BACKSLASH_IS_SEP else raw_sub
    return _GitLayout(work_tree=work_tree, git_dir=git_dir, common_dir=common_dir, rel_subpath=rel_sub), None


def _apply_config_kv(
    low: str,
    val: str,
    core_vals: dict[str, str],
    ext_vals: dict[str, str],
    unknown_ext: list[str],
) -> tuple[str | None, str | None]:
    """Return (new_fmt_ver, error) for one lowercased git config key and value."""
    if low == "core.bare" and val == "true":
        return None, "git_inspection_failed: bare_repository_unsupported"
    if low == "core.repositoryformatversion" and val in {"0", "1"}:
        return val, None
    if low.startswith("core."):
        sub = low[5:]
        if sub in _ALLOWLISTED_CORE_BOOLS and val in {"true", "false"}:
            core_vals[sub] = val
    elif low.startswith("extensions."):
        sub = low[11:]
        if sub in _ALLOWLISTED_EXTENSIONS and val in _ALLOWLISTED_EXTENSIONS[sub]:
            ext_vals[sub] = val
        elif sub not in _IGNORED_SAFE_EXTENSIONS:
            unknown_ext.append(sub)
    return None, None


def _format_sanitized_git_config(fmt_ver: str, core_vals: dict[str, str], ext_vals: dict[str, str]) -> str:
    lines = [
        "[core]",
        f"\trepositoryformatversion = {fmt_ver}",
        "\tbare = false",
        "\tfsmonitor = false",
        "\thooksPath = /dev/null",
        "\tattributesFile = /dev/null",
    ]
    lines.extend(f"\t{k} = {v}" for k, v in sorted(core_vals.items()))
    if fmt_ver == "1" and ext_vals:
        lines.append("[extensions]")
        lines.extend(f"\t{k} = {v}" for k, v in sorted(ext_vals.items()))
    return "\n".join(lines) + "\n"


def _read_allowlisted_git_config(
    git_exe: str, cfg_path: str, env: dict[str, str], safe_cwd: str
) -> tuple[str | None, str | None]:
    """Validate cfg_path syntax via git config --file (no --includes) and build sanitized config."""
    try:
        lst = os.lstat(cfg_path)
    except OSError:
        return None, "git_inspection_failed: git_config_missing"
    if stat.S_ISLNK(lst.st_mode) or not stat.S_ISREG(lst.st_mode):
        return None, "git_inspection_failed: git_config_not_regular"
    try:
        proc = subprocess.run(
            [git_exe, "config", "--file", cfg_path, "--list", "-z"],
            cwd=safe_cwd, env=env, capture_output=True, text=True, timeout=10, check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None, "git_inspection_failed: git_config_parse_error"
    if proc.returncode != 0:
        return None, f"git_inspection_failed: {proc.stderr.strip() or f'git config exited {proc.returncode}'}"
    fmt_ver = "0"
    core_vals: dict[str, str] = {}
    ext_vals: dict[str, str] = {}
    unknown_ext: list[str] = []
    for rec in proc.stdout.split("\x00"):
        if not rec or "\n" not in rec:
            continue
        key, val = rec.split("\n", 1)
        new_ver, kv_err = _apply_config_kv(key.lower(), val.strip().lower(), core_vals, ext_vals, unknown_ext)
        if kv_err is not None:
            return None, kv_err
        if new_ver is not None:
            fmt_ver = new_ver
    if fmt_ver == "1" and unknown_ext:
        return None, f"git_inspection_failed: unsupported_extensions ({','.join(sorted(set(unknown_ext)))})"
    return _format_sanitized_git_config(fmt_ver, core_vals, ext_vals), None


class _ShadowGitDir:
    """Private 0o700 shadow GIT_DIR with allowlisted config and no repo-owned hooks/filters."""

    def __init__(self, git_exe: str, layout: _GitLayout, base_env: dict[str, str], safe_cwd: str) -> None:
        self._git_exe = git_exe
        self._layout = layout
        self._base_env = base_env
        self._safe_cwd = safe_cwd
        self.path: str | None = None
        self.error: str | None = None
        self.head_sha256: str = ""

    def _link_if_real(self, src: str, dst: str, *, expect_dir: bool, required: bool = False) -> str | None:
        try:
            lst = os.lstat(src)
        except FileNotFoundError:
            return f"missing_git_entry: {os.path.basename(src)}" if required else None
        except OSError:
            return f"stat_failed: {os.path.basename(src)}"
        if stat.S_ISLNK(lst.st_mode):
            return f"symlink_git_entry: {os.path.basename(src)}"
        if expect_dir and not stat.S_ISDIR(lst.st_mode):
            return f"not_dir_git_entry: {os.path.basename(src)}"
        if not expect_dir and not stat.S_ISREG(lst.st_mode):
            return f"not_file_git_entry: {os.path.basename(src)}"
        os.symlink(os.path.realpath(src), dst)
        return None

    def __enter__(self) -> _ShadowGitDir:
        cfg_text, cfg_err = _read_allowlisted_git_config(
            self._git_exe, os.path.join(self._layout.common_dir, "config"), self._base_env, self._safe_cwd
        )
        if cfg_text is None:
            self.error = cfg_err or "git_inspection_failed: config_error"
            return self
        head_raw, head_err = _read_small_regular_file(os.path.join(self._layout.git_dir, "HEAD"), _MAX_SMALL_GIT_FILE)
        if head_raw is None:
            self.error = f"git_inspection_failed: HEAD_unreadable ({head_err})"
            return self
        self.head_sha256 = hashlib.sha256(head_raw).hexdigest()
        created = tempfile.mkdtemp(prefix="rr-sgit-", dir=self._safe_cwd)
        os.chmod(created, 0o700)
        self.path = created
        Path(created, "config").write_text(cfg_text, encoding="utf-8")  # single-writer: private mkdtemp dir
        Path(created, "HEAD").write_bytes(head_raw)  # single-writer: private mkdtemp dir
        checks = [
            (os.path.join(self._layout.common_dir, "objects"), "objects", True, True),
            (os.path.join(self._layout.common_dir, "refs"), "refs", True, False),
            (os.path.join(self._layout.common_dir, "reftable"), "reftable", True, False),
            (os.path.join(self._layout.common_dir, "packed-refs"), "packed-refs", False, False),
            (os.path.join(self._layout.git_dir, "index"), "index", False, False),
            (os.path.join(self._layout.common_dir, "shallow"), "shallow", False, False),
        ]
        for src, name, expect_dir, req in checks:
            err = self._link_if_real(src, os.path.join(created, name), expect_dir=expect_dir, required=req)
            if err is not None:
                self.error = f"git_inspection_failed: {err}"
                return self
        info_dir = os.path.join(self._layout.common_dir, "info")
        if os.path.islink(info_dir):
            self.error = "git_inspection_failed: symlink_git_entry: info"
            return self
        excl_raw, excl_err = _read_small_regular_file(
            os.path.join(info_dir, "exclude"), _MAX_EXCLUDE_FILE
        )
        if excl_err not in {None, "not_found"}:
            self.error = f"git_inspection_failed: info_exclude_unreadable ({excl_err})"
            return self
        if excl_raw is not None:
            os.mkdir(os.path.join(created, "info"), 0o700)
            Path(created, "info", "exclude").write_bytes(excl_raw)  # single-writer: private mkdtemp dir
        return self

    def __exit__(self, _exc_type: Any, _exc: Any, _tb: Any) -> None:
        if self.path is not None:
            shutil.rmtree(self.path, ignore_errors=True)
            self.path = None


def _exec_shadow_git(
    git_exe: str, shadow_path: str, layout: _GitLayout,
    base_env: dict[str, str], safe_cwd: str, args: list[str],
) -> tuple[int | None, str, str]:
    run_args = list(args)
    if run_args and run_args[0] == "status" and "--ignore-submodules=all" not in run_args:
        run_args.append("--ignore-submodules=all")
    if layout.rel_subpath and run_args and run_args[0] in {"status", "log", "ls-files"} and "--" not in run_args:
        run_args.extend(["--", layout.rel_subpath])
    env = {**base_env, "GIT_DIR": shadow_path, "GIT_WORK_TREE": layout.work_tree}
    try:
        proc = subprocess.run(
            [git_exe, *_GIT_SAFE_CONFIG_ARGS, *run_args],
            cwd=safe_cwd, env=env, capture_output=True, text=True, timeout=15, check=False,
        )
        return proc.returncode, proc.stdout, proc.stderr
    except (OSError, subprocess.SubprocessError) as exc:
        return None, "", str(exc)


def run_git_isolated_result(root: Path, args: list[str]) -> tuple[int | None, str, str]:
    """Run git against a private shadow GIT_DIR with only allowlisted config keys."""
    real_root = os.path.realpath(str(root))
    layout, layout_err = _resolve_git_layout(real_root)
    if layout is None:
        if layout_err is None:
            return 128, "", "fatal: not a git repository"
        return None, "", layout_err
    safe_cwd = rio.safe_discovery_cwd(root)
    if safe_cwd is None:
        return None, "", "git_inspection_failed: no_safe_cwd"
    base_env = _base_git_env(root, safe_cwd)
    git_exe, exe_err = rpf.resolve_safe_executable("git", target_root=root, safe_path=base_env.get("PATH", ""))
    if git_exe is None:
        return None, "", exe_err or "git_not_found"
    with _ShadowGitDir(git_exe, layout, base_env, safe_cwd) as shadow:
        if shadow.error or shadow.path is None:
            return None, "", shadow.error or "git_inspection_failed"
        return _exec_shadow_git(git_exe, shadow.path, layout, base_env, safe_cwd, args)


def run_git_isolated(root: Path, args: list[str]) -> str | None:
    rc, stdout, _stderr = run_git_isolated_result(root, args)
    return stdout.strip() if rc == 0 else None


def _parse_porcelain_z(raw: str) -> tuple[bool, tuple[str, ...]]:
    parts = raw.split("\x00")
    untracked: list[str] = []
    has_changes = False
    idx = 0
    while idx < len(parts):
        entry = parts[idx]
        idx += 1
        if not entry:
            continue
        has_changes = True
        status = entry[:2]
        raw_path = entry[3:]
        path_str = raw_path.replace("\\", "/") if rpp.BACKSLASH_IS_SEP else raw_path
        if status == "??":
            untracked.append(path_str)
        elif status[0] in {"R", "C"} or status[1] in {"R", "C"}:
            idx += 1
    return has_changes, tuple(sorted(untracked))


def _read_shadow_snapshot(
    git_exe: str, sp: str, head_sha256: str, layout: _GitLayout, base_env: dict[str, str], safe_cwd: str
) -> GitSnapshot:
    head_rc, head_out, head_err = _exec_shadow_git(git_exe, sp, layout, base_env, safe_cwd, ["rev-parse", "HEAD"])
    head = head_out.strip() if head_rc == 0 else None
    hs_rc, hs_out, _ = (
        _exec_shadow_git(git_exe, sp, layout, base_env, safe_cwd, ["rev-parse", "--short", "HEAD"]) if head else (1, "", "")
    )
    br_rc, br_out, _ = _exec_shadow_git(git_exe, sp, layout, base_env, safe_cwd, ["rev-parse", "--abbrev-ref", "HEAD"])
    head_short, branch = (hs_out.strip() if hs_rc == 0 else None), (br_out.strip() if br_rc == 0 else None)
    st_rc, st_out, st_err = _exec_shadow_git(
        git_exe, sp, layout, base_env, safe_cwd, ["status", "--porcelain=v1", "-uall", "-z", "--ignore-submodules=all"],
    )
    if st_rc != 0:
        return GitSnapshot(True, head, head_short, branch, True, (), f"git_status_failed: {st_err.strip() or f'exit {st_rc}'}")
    ls_rc, ls_out, ls_err = _exec_shadow_git(git_exe, sp, layout, base_env, safe_cwd, ["ls-files", "--stage", "-z"])
    if ls_rc != 0:
        return GitSnapshot(True, head, head_short, branch, True, (), f"git_index_failed: {ls_err.strip() or f'exit {ls_rc}'}")
    git_err = (
        f"git_head_failed: {head_err.strip() or f'exit {head_rc}'}"
        if head_rc != 0 and "unknown revision" not in head_err.lower() else None
    )
    dirty, untracked = _parse_porcelain_z(st_out)
    if layout.rel_subpath:
        pref = layout.rel_subpath.rstrip("/") + "/"
        untracked = tuple(u[len(pref):] if u.startswith(pref) else u for u in untracked)
    digest = hashlib.sha256(f"{head_sha256}\0\0{st_out}\0\0{ls_out}".encode("utf-8", errors="surrogateescape")).hexdigest()
    return GitSnapshot(True, head, head_short, branch, dirty, untracked, git_err, digest)


def compare_git_snapshot(expected: Any, current: GitSnapshot) -> str | None:
    """Return a changed_evidence reason if any bound Git metadata or staging entry drifted."""
    if current.git_error:
        return f"changed_evidence: {current.git_error}"
    if not current.is_git:
        return "changed_evidence: repository lost its .git metadata"
    for label, old_v, new_v in (
        ("HEAD", expected.head_commit, current.head_commit),
        ("branch", expected.branch, current.branch),
        ("dirty state", expected.dirty, current.dirty),
    ):
        if new_v != old_v:
            return f"changed_evidence: git {label} changed ({old_v} -> {new_v})"
    if current.untracked_files != expected.untracked_files:
        return "changed_evidence: git untracked files changed"
    if not expected.git_status_digest or current.status_digest != expected.git_status_digest:
        return "changed_evidence: git staging or status state changed"
    return None


def git_status_snapshot(root: Path) -> GitSnapshot:
    """Inspect git state via shadow GIT_DIR without treating failures as clean or non-Git."""
    layout, layout_err = _resolve_git_layout(os.path.realpath(str(root)))
    if layout is None:
        return GitSnapshot(False, None, None, None, False, (), None) if layout_err is None else GitSnapshot(True, None, None, None, True, (), layout_err)
    safe_cwd = rio.safe_discovery_cwd(root)
    if safe_cwd is None:
        return GitSnapshot(True, None, None, None, True, (), "git_inspection_failed: no_safe_cwd")
    base_env = _base_git_env(root, safe_cwd)
    git_exe, exe_err = rpf.resolve_safe_executable("git", target_root=root, safe_path=base_env.get("PATH", ""))
    if git_exe is None:
        return GitSnapshot(True, None, None, None, True, (), f"git_inspection_failed: {exe_err or 'git_not_found'}")
    with _ShadowGitDir(git_exe, layout, base_env, safe_cwd) as shadow:
        if shadow.error or shadow.path is None:
            return GitSnapshot(True, None, None, None, True, (), shadow.error or "git_inspection_failed")
        return _read_shadow_snapshot(git_exe, shadow.path, shadow.head_sha256, layout, base_env, safe_cwd)
