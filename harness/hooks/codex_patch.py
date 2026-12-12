"""Translate Codex apply_patch input for the existing Write and domain checks. Never apply the patch."""
from __future__ import annotations

import re
import subprocess
from functools import partial
from pathlib import Path

HEADER = re.compile(r"^\*\*\* (Add|Update|Delete) File: (.*)$", re.M)


def _changes(command: str, cwd: Path):
    command = command.replace("\r\n", "\n").strip()
    parts = HEADER.split(command.removesuffix("\n*** End Patch"))
    if parts[0] != "*** Begin Patch\n" or len(parts) < 4 or not command.endswith("\n*** End Patch"):
        raise ValueError("missing patch headers")
    for i in range(1, len(parts), 3):
        action, name, body = parts[i:i + 3]
        lines = body.strip("\n").split("\n") if body.strip("\n") else []
        dest = name
        if action == "Update" and lines and lines[0].startswith("*** Move to: "):
            dest = lines.pop(0).removeprefix("*** Move to: ")
        if not name.strip() or not dest.strip():
            raise ValueError("missing file name")
        yield action, cwd / name.strip(), cwd / dest.strip(), lines


def _find(lines, old, start, eof=False):
    if not old:
        return len(lines)
    last = len(lines) - len(old)
    for i in range(max(start, last) if eof else start, last + 1):
        if lines[i:i + len(old)] == old:
            return i
    raise ValueError("guarded patch context did not match exactly")


def _hunks(lines):
    anchor, old, new = "", [], []
    for row in lines:
        if row.startswith("@@") or row == "*** End of File":
            if old or new:
                yield anchor, old, new, row == "*** End of File"
            anchor, old, new = row[2:].strip(), [], []
            continue
        if row and row[0] not in " +-":
            raise ValueError("unrecognized guarded patch operation")
        if not row.startswith("+"):
            old.append(row[1:])
        if not row.startswith("-"):
            new.append(row[1:])
    if old or new:
        yield anchor, old, new, False


def _candidate(action, source, lines, root, repeated):
    """Only reconstruct certified paths. Ambiguous changes require a patch with exact context."""
    if repeated:
        raise ValueError("combine edits to the same guarded file before checking the patch")
    if action == "Add":
        if any(not s.startswith("+") for s in lines):
            raise ValueError("invalid addition")
        return "".join(s[1:] + "\n" for s in lines)
    if not source.resolve().is_relative_to(root) or not source.is_file():
        raise ValueError("missing source in this checkout")
    current = source.read_text(encoding="utf-8").removesuffix("\n").split("\n")
    offset = 0
    for anchor, old, new, eof in _hunks(lines):
        if anchor:
            offset = _find(current, [anchor], offset) + 1
        at = _find(current, old, offset, eof)
        current[at:at + len(old)] = new
        offset = at + len(new)
    return "\n".join(current) + "\n"


def _check_splits(paths):
    if not paths:
        return
    script = Path(__file__).with_name("safe-refactor-advisory.sh")
    r = subprocess.run(["bash", str(script), "--paths", *paths], stdin=subprocess.DEVNULL,
                       capture_output=True, text=True, timeout=5)
    if r.returncode:
        raise ValueError(r.stderr.strip() or "safe-refactor check failed")


def evaluate_patch(payload, evaluate_write, root):
    cwd = Path(payload["cwd"])
    if payload.get("tool_name") != "apply_patch" or not cwd.is_absolute():
        raise ValueError("expected an apply_patch event with an absolute working directory")
    seen = set()
    paths = []
    for action, source, target, lines in _changes(payload["tool_input"]["command"], cwd):
        if action == "Delete":
            continue  # no new content to validate
        repeated = target.resolve() in seen or source.resolve() in seen
        seen.add(target.resolve())
        if action == "Add" or target != source:
            paths.append(str(target.resolve()))
        write = {"tool_name": "Write", "cwd": str(cwd), "tool_input": {"file_path": str(target)}}
        result = evaluate_write(write, project_dir=str(cwd),
                                proposed_text=partial(_candidate, action, source, lines, root, repeated))
        if result[0] or result[1]:
            return result
    _check_splits(paths)
    return 0, None, ""
