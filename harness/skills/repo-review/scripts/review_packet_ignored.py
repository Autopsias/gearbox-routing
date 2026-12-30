"""review_packet_ignored.py — git-ignored untracked files stay out of the packet and the stale check.

They are not review content. A change, a new file or a new folder there (for example a hook
rewriting notes/.cache/memory/handoff.md) is reported as an `ignored_changed` warning. Packet
files stay covered by their SHA-256 and tracked files by the git status digest.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Mapping

import review_packet_git as rpg
import review_packet_tree as rptree

# (real_root, tree_manifest_digest) -> {relpath: record}; process-local, set at build time.
_BASELINES: dict[tuple[str, str], dict[str, str]] = {}


def ignored_untracked(root: Path) -> frozenset[str]:
    """Ignored untracked files, plus wholly ignored directories as 'dir/' (so a new file there is covered)."""
    base = ["ls-files", "-oi", "--exclude-standard", "-z"]
    outs = (rpg.run_git_isolated(root, base), rpg.run_git_isolated(root, [*base, "--directory"]))
    return frozenset(p for out in outs for p in (out or "").split("\0") if p)


def walk_manifest(root_fd: int, root: Path, skip_dirs: Any, skip_rel_dirs: Any) -> tuple[Any, str | None]:
    return rptree.walk_tree_manifest(
        root_fd, skip_tree_dirs=frozenset({".git"}), skip_content_dirs=frozenset(skip_dirs),
        skip_content_rel_dirs=frozenset(skip_rel_dirs), ignored=ignored_untracked(root),
    )


def remember(root: Path | str, manifest: Any) -> None:
    _BASELINES[(str(root), manifest.digest)] = dict(manifest.ignored_records)


def warnings_for(root: Path | str, manifest: Any, bound: Mapping[str, str]) -> tuple[str, ...]:
    """`ignored_changed: <path>` for each ignored, non-packet file that differs from the build-time record."""
    base = _BASELINES.get((str(root), manifest.digest))
    if base is None:
        return ()
    cur = dict(manifest.ignored_records)
    changed = {p for p in base.keys() | cur.keys() if base.get(p) != cur.get(p) and p not in bound}
    return tuple(f"ignored_changed: {p}" for p in sorted(changed))
