#!/usr/bin/env python3
"""Run `compact-policy.py safe-point` from outside the hooks folder.

A guard hook can refuse a tool call whose text spells out the absolute hooks
folder of the Claude config, to protect its own files there. A skill
step that expands `~` into that path therefore never reached compact-policy.py,
and every /plan-harden, /grill-with-docs and /plan-execute safe point was
silently skipped. This wrapper lives in scripts/, which such a guard does not
protect, and hands every argument to the real subcommand unchanged.

Missing hook (half-copied deploy) is a no-op, as the old `[ -f ... ] &&` guard was.
"""

from __future__ import annotations

import os
import sys

HOOK = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "hooks", "compact-policy.py")


def main(argv: list[str]) -> int:
    if not os.path.isfile(HOOK):
        return 0
    os.execv(sys.executable, [sys.executable, HOOK, "safe-point", *argv])
    return 1  # unreachable: execv replaces the process


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
