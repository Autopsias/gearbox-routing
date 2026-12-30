"""Temp folders of Claude Code sessions: their sizes, and whether an open session owns them. Deletes nothing."""
from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Callable

sys.path.append(str(Path(__file__).resolve().parents[3] / "scripts"))
from janitor_paths import live_scratch_names, unsaved_git_work  # noqa: E402

BASE = Path(f"/private/tmp/claude-{os.getuid()}/s")
Rows = list[tuple[str, int]]


def scan(collect: Callable[[list[tuple[str, Path]]], tuple[Rows, list[str]]]) -> tuple[Rows, Rows, list[str]]:
    """(one total per owner state, the 6 largest folders, folders with no size). On 2026-12-28
    these folders held 72 GB, and the report had no row for them."""
    folders = [p for p in BASE.iterdir() if p.is_dir() and not p.is_symlink()] if BASE.is_dir() else []
    owned = live_scratch_names() if folders else set()
    targets = []
    for path in folders:
        state = "owner unknown" if owned is None else "open session" if path.name in owned else "closed session"
        targets.append((f"session temp, {state}: {path}", path))
    sized, timed_out = collect(targets)
    totals: dict[str, int] = {}
    for label, kb in sized:
        state = label.split(":")[0]
        totals[state] = totals.get(state, 0) + kb
    return sorted(totals.items(), key=lambda row: -row[1]), sized[:6], timed_out


def print_largest(rows: Rows) -> None:
    for label, kb in rows:
        print(f"    {kb * 1024 / 1e9:6.2f} GB  {label.removeprefix('session temp, ')}")


def print_unsaved_code(paths: list[Path]) -> None:
    """Name each folder with code changes that a delete would lose. On 2026-12-28 a delete card
    left out 9 such files. A repository with no remote is not named: tests make many of them."""
    for path in paths:
        try:
            unsaved = unsaved_git_work(str(path))
        except (OSError, ValueError) as e:
            print(f"  WARN: could not check {path} for unsaved code: {e}")
            continue
        if unsaved:
            print(f"  WARN: {path} holds code changes that git has nowhere else: save them, or name them in the card")
