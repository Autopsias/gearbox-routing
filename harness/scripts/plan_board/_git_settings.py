"""Overrides that keep git from starting a program that a repository names in its own settings.

The board reads repositories that it does not know. ``git status`` alone can start a file monitor, a hook or a
content filter from ``.git/config``. The overrides travel in the environment: it wins over every settings file, and a
driver name may hold any character there.
"""

from __future__ import annotations

from collections.abc import Sequence
import os
from pathlib import Path

_NO_PROGRAMS = (("core.fsmonitor", "false"), ("core.hooksPath", os.devnull), ("log.showSignature", "false"))
_OFF = {"clean": "", "smudge": "", "process": "", "required": "false", "driver": "false"}  # driver: always a conflict
LIST_DRIVERS = ("config", "--show-scope", "--name-only", "-z", "--get-regexp", r"^(filter|merge)\..*\.")


def settings_env(more: Sequence[tuple[str, str]] = ()) -> dict[str, str]:
    """Environment for a git call without file monitor, hooks, signature check and fetch of missing objects."""
    settings = [*_NO_PROGRAMS, *more]
    env = {"GIT_CONFIG_COUNT": str(len(settings)), "GIT_NO_LAZY_FETCH": "1"}
    for i, (key, value) in enumerate(settings):
        env |= {f"GIT_CONFIG_KEY_{i}": key, f"GIT_CONFIG_VALUE_{i}": value}
    return env


def drivers_off(listing: str) -> dict[str, str]:
    """``settings_env`` plus "off" for each driver that the output of ``LIST_DRIVERS`` finds in the repository itself.

    Drivers from the owner's own settings (git-lfs) stay on."""
    words = listing.split("\0")
    own = [key for scope, key in zip(words[::2], words[1::2], strict=False) if scope in ("local", "worktree")]
    return settings_env([(key, _OFF[last]) for key in own if (last := key.rpartition(".")[2]) in _OFF])


def checked_out_submodule(listing: str, worktree: Path | str) -> str | None:
    """The first submodule in ``git ls-files -s -z`` whose files are here: it has settings, and filters, of its own."""
    links = [entry.split("\t", 1)[1] for entry in listing.split("\0") if entry.startswith("160000 ")]
    return next((x for x in links if (Path(worktree) / x / ".git").exists()), None)
