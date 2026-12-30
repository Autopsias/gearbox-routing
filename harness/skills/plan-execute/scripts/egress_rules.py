"""Whose rules the secret scan before a Codex dispatch obeys: the default branch's, not the scanned tree's.

A session that could write `.gitleaks.toml` or `.gitleaksignore` in its worktree could switch the scan off for the
next dispatch. The review gate already refuses a change that edits either file; a dispatch had no such rule.
"""
import os
import re
import subprocess
import tempfile
from pathlib import Path

CONFIG, PINS = ".gitleaks.toml", ".gitleaksignore"
_REFS = ("refs/remotes/origin/HEAD", "refs/remotes/origin/main", "refs/remotes/origin/master",
         "refs/heads/main", "refs/heads/master")


def _git(root, *args):
    return subprocess.run(["git", "-C", str(root), *args], capture_output=True, timeout=60, check=False)


def rules_dir(real_root, stack):
    """A temp folder with both files as the default branch has them. A repository with commits and none of `_REFS`
    gets the built-in rules and no pins. A tree with no commit has only its own rules: then `real_root`, as before."""
    ref = next((r for r in (*_REFS, "HEAD") if _git(real_root, "rev-parse", "--verify", "-q", r + "^{commit}").returncode == 0), None)
    if ref is None:
        return Path(real_root)
    d = Path(os.path.realpath(stack.enter_context(tempfile.TemporaryDirectory())))
    for name, default in ((CONFIG, b"[extend]\nuseDefault = true\n"), (PINS, b"")):
        got = _git(real_root, "show", f"{ref}:./{name}")
        d.joinpath(name).write_bytes(  # path-contained: a constant name in our own new folder
            got.stdout if ref != "HEAD" and got.returncode == 0 and got.stdout.strip() else default)  # single-writer: the same folder
    return d


def absolute_pin(folders):
    """The reason to refuse when a folder's own `.gitleaksignore` pins an absolute path, or None.

    gitleaks loads that file from each folder it scans, whatever `--gitleaks-ignore-path` says. We hand it absolute
    folders, so only a pin with an absolute path fits (measured on 8.30.0, `/` and `\\` both). The commit hook writes
    relative ones, so nobody needs such a pin."""
    for folder in folders:
        own = Path(folder) / PINS
        try:
            text = own.read_bytes().decode("utf-8", errors="replace")
        except (FileNotFoundError, NotADirectoryError):
            continue
        except OSError as e:
            return f"{own} (the secret scan's pin file cannot be read: {type(e).__name__})"
        if re.search(r"^\s*[/\\]", text, re.M):
            return f"{own} (a pin with an absolute path switches the secret scan off for that file)"
    return None
