"""Find an eslint to run for the dashboard script gate (structural_gate.py)."""
import os
import shutil
from pathlib import Path


def find_eslint():
    """eslint on PATH, else the newest npx-cached copy that can run, else None.

    `npx --no-install --offline eslint` fails with ENOTCACHED even when a copy
    sits in the npx cache, so the gate skipped on every run.
    """
    found = shutil.which("eslint")
    if found:
        return found
    usable = []
    for path in Path.home().glob(".npm/_npx/*/node_modules/.bin/eslint"):
        try:   # npx can leave a dangling link or a copy that cannot run
            if path.is_file() and os.access(path, os.X_OK):
                usable.append((path.stat().st_mtime, str(path)))
        except OSError:
            continue
    return max(usable)[1] if usable else None
