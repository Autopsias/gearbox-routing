#!/usr/bin/env python3
"""Global ADR-0005 PreToolUse guard hook for domain-contract.json v1.

Validates Write, Edit, MultiEdit, and (--codex) apply_patch calls targeting paths matched by the
current repository's `runtime_guards` against `<repo>/domain-contract.json` (or
`<repo>/.claude/domain-contract.json`; root wins when both exist). Each repo
defines and enforces its own distinct contract; repos without a contract exit
immediately in Claude's shell fast path. Codex also checks additions and moves
against safe-refactor-advisory.sh, even without a contract.

Registered globally in Gearbox's `settings.json` (`matcher: "Write|Edit|MultiEdit"`,
`timeout: 30`, `"onFailure": "block"`). The wrapper first checks for a contract and
exits 0 in a repo without one, before it reads the input or starts Python. Where a
failure blocks (plans fail-closed-guards-2026-12-08 and fail-closed-followups-2026-12-09):
- a timeout or a wrapper that cannot start blocks the write in every repo;
- an unreadable input, a crash, or bad input blocks it only in contract repos.
Bad input exits 2 with one line on stderr: input that is empty, not JSON or not an
object, and a Write/Edit/MultiEdit call whose tool_input is not an object or whose
file_path is not a non-empty string. Explicit contract violations deny via
`permissionDecision: "deny"`.

Known limits:
- A timeout or start-up failure of the wrapper blocks every Write/Edit/MultiEdit,
  in any repo (`"onFailure": "block"`).
- `$CLAUDE_PROJECT_DIR` stays at the checkout where the session started, so a
  session that enters another worktree (including a worktree nested under
  `.claude/worktrees/`) is not guarded there.
- Bash writes (`cat >> file`, `sed -i`, shell redirections) are an explicit
  non-goal: this hook never parses shell commands; `/repo-health`'s
  `cq.domain-contract` probe runs `ontology_cli.py check-guarded` over every
  tracked guarded file as the backstop.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

try:
    import fcntl
except ImportError:  # pragma: no cover
    fcntl = None  # type: ignore[assignment]

_GEARBOX_ROOT = Path(__file__).resolve().parent.parent
if str(_GEARBOX_ROOT) not in sys.path:
    sys.path.insert(0, str(_GEARBOX_ROOT))

from lib.ontology import (  # noqa: E402
    glob_match,
    load_contract,
    locate_contract,
    match_runtime_guards,
    validate_contract,
    validate_guarded_text,
)

_SUPPORTED_TOOLS = frozenset({"Write", "Edit", "MultiEdit"})


class _BadInput(ValueError):
    """A write this guard cannot locate: it is refused, never waved through."""


def _deny_payload(reason: str) -> dict[str, Any]:
    return {
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "deny",
            "permissionDecisionReason": reason,
        }
    }


def _scan_canonical_casing(resolved: Path) -> Path:
    parts = resolved.parts
    if len(parts) <= 1:
        return resolved
    cur = Path(parts[0])
    for part in parts[1:]:
        folded = part.casefold()
        matched_name = part
        try:
            with os.scandir(cur) as it:
                for entry in it:
                    if entry.name == part:
                        matched_name = entry.name
                        break
                    if entry.name.casefold() == folded:
                        matched_name = entry.name
        except OSError:
            return resolved
        cur = cur / matched_name
    return cur


def _canonical_disk_path(path: Path) -> Path:
    """Resolve an existing path to its canonical on-disk letter casing."""
    resolved = path.resolve()
    f_getpath = getattr(fcntl, "F_GETPATH", None) if fcntl is not None else None
    fcntl_fn = getattr(fcntl, "fcntl", None) if fcntl is not None else None
    if f_getpath is not None and callable(fcntl_fn):
        try:
            fd = os.open(str(resolved), os.O_RDONLY)
        except OSError:
            fd = -1
        if fd >= 0:
            try:
                raw = fcntl_fn(fd, f_getpath, b"\x00" * 1024)
                if isinstance(raw, (bytes, bytearray)):
                    canon = os.fsdecode(bytes(raw).split(b"\x00", 1)[0])
                    if canon:
                        return Path(canon)
            except OSError:
                pass
            finally:
                os.close(fd)
    return _scan_canonical_casing(resolved)


def _is_case_insensitive_fs(existing_file: Path) -> bool:
    name = existing_file.name
    swapped = name.swapcase()
    if swapped == name:
        return False
    probe = existing_file.with_name(swapped)
    try:
        return probe.exists() and os.path.samefile(existing_file, probe)
    except OSError:
        return False


def _nearest_existing_ancestor(path: Path) -> Path:
    cur = path
    while not cur.exists():
        parent = cur.parent
        if parent == cur:
            break
        cur = parent
    return _canonical_disk_path(cur)


def _resolve_target_path(raw_path: str, base_dir: Path) -> Path:
    p = Path(raw_path).expanduser()
    if not p.is_absolute():
        p = base_dir / p
    p = Path(os.path.normpath(str(p)))
    if p.exists():
        return _canonical_disk_path(p)
    parts: list[str] = []
    cur = p
    while not cur.exists():
        parts.append(cur.name)
        parent = cur.parent
        if parent == cur:
            break
        cur = parent
    parts.reverse()
    return _canonical_disk_path(cur).joinpath(*parts)


def _enclosing_git_root(path: Path) -> Path | None:
    cur = path if path.is_dir() else path.parent
    for cand in (cur, *cur.parents):
        if (cand / ".git").exists():
            return _canonical_disk_path(cand)
    return None


def _target_in_starting_checkout(target: Path, start_dir: Path) -> tuple[bool, Path | None]:
    """Return (in_same_checkout, checkout_root). Excludes outside paths and nested worktrees."""
    start_resolved = _canonical_disk_path(start_dir) if start_dir.exists() else start_dir.resolve()
    start_git = _enclosing_git_root(start_resolved)
    ancestor = _nearest_existing_ancestor(target)
    target_git = _enclosing_git_root(ancestor)
    if start_git is not None:
        if target_git != start_git:
            return False, start_git
        return target.is_relative_to(start_git), start_git
    if target_git is not None and target_git != start_resolved:
        return False, start_resolved
    return target.is_relative_to(start_resolved), start_resolved


def _find_contract(repo_root: Path) -> Path | None:
    loc = locate_contract(repo_root, allow_cache=False)
    return _canonical_disk_path(loc.path) if loc is not None else None


def _apply_one_edit(text: str, edit: dict[str, Any]) -> str | None:
    old = edit.get("old_string")
    new = edit.get("new_string")
    if not isinstance(old, str) or not isinstance(new, str):
        return None
    if not old:  # Claude Code creates a missing or empty file from an empty old_string
        return None if text else new
    replace_all = bool(edit.get("replace_all", False))
    count = text.count(old)
    if replace_all:
        return text.replace(old, new) if count >= 1 else None
    return text.replace(old, new, 1) if count == 1 else None


def _build_resulting_text(tool_name: str, tool_input: dict[str, Any], target: Path) -> str | None:
    if tool_name == "Write":
        content = tool_input.get("content")
        return content if isinstance(content, str) else None
    try:
        text = target.read_text(encoding="utf-8") if target.exists() else ""
    except OSError:
        return None
    if tool_name == "Edit":
        return _apply_one_edit(text, tool_input)
    if tool_name == "MultiEdit":
        edits = tool_input.get("edits")
        if not isinstance(edits, list) or not edits:
            return None
        for edit in edits:
            if not isinstance(edit, dict):
                return None
            updated = _apply_one_edit(text, edit)
            if updated is None:
                return None
            text = updated
        return text
    return None


def _text_fields_ok(tool_name: str, tool_input: dict[str, Any]) -> bool:
    """Do the fields this tool writes from all hold text (the shape Claude Code sends)?"""
    if tool_name == "Write":
        return isinstance(tool_input.get("content"), str)
    edits = [tool_input] if tool_name == "Edit" else tool_input.get("edits")
    return (isinstance(edits, list) and bool(edits) and all(
        isinstance(e, dict) and isinstance(e.get("old_string"), str) and isinstance(e.get("new_string"), str)
        for e in edits))


def _format_finding(entity: str, finding: dict[str, Any]) -> str:
    code = finding.get("code", "validation_error")
    field = finding.get("path", "$")
    msg = str(finding.get("message", "validation failed"))
    suggestions = finding.get("suggestions")
    if isinstance(suggestions, list) and suggestions and "suggestions:" not in msg:
        msg = f"{msg}; closest valid values: {', '.join(str(s) for s in suggestions)}"
    return f"[{entity}/{code} @ {field}] {msg}"


def _load_and_validate_contract(contract_path: Path) -> tuple[dict[str, Any] | None, str | None]:
    try:
        contract = load_contract(contract_path)
        schema_findings = validate_contract(contract)
    except Exception as exc:  # noqa: BLE001
        return None, f"failed to load or validate domain contract '{contract_path}': {exc}"
    if schema_findings:
        first = schema_findings[0]
        detail = "; ".join(
            f"{f.get('path', '$')}: {f.get('message', f.get('code', 'invalid'))}"
            for f in schema_findings[:3]
        )
        return None, (
            f"domain contract '{contract_path}' failed schema validation "
            f"({len(schema_findings)} error(s), e.g. {first.get('code', 'error')}): {detail}"
        )
    return contract, None


def _extract_request(
    payload: dict[str, Any], project_dir: str | None
) -> tuple[str, dict[str, Any], Path, Path] | None:
    tool_name = payload.get("tool_name")
    tool_input = payload.get("tool_input")
    if tool_name not in _SUPPORTED_TOOLS:
        return None
    if not isinstance(tool_input, dict):
        kind = "missing" if "tool_input" not in payload else "null" if tool_input is None else type(tool_input).__name__
        raise _BadInput(f"tool_input is {kind}, not an object")
    raw_path = tool_input.get("file_path")
    if not isinstance(raw_path, str) or not raw_path.strip():
        raise _BadInput("tool_input.file_path must be a non-empty string")  # never echo the value: it may be large or sensitive
    base_str = project_dir if project_dir is not None else (
        os.environ.get("CLAUDE_PROJECT_DIR") or payload.get("cwd") or os.getcwd()
    )
    start_dir = Path(str(base_str))
    cwd_dir = Path(str(payload.get("cwd") or base_str))
    return str(tool_name), tool_input, _resolve_target_path(raw_path, cwd_dir), start_dir


def _match_guards(
    contract: dict[str, Any], relpath: str, *, case_insensitive: bool
) -> list[dict[str, Any]]:
    exact = [g for g in match_runtime_guards(contract, relpath) if g.get("status") == "certified"]
    if not case_insensitive:
        return exact
    exact_ids = {id(g) for g in exact}
    folded_rel = relpath.casefold()
    matched: list[dict[str, Any]] = []
    for guard in contract.get("runtime_guards") or []:
        if not isinstance(guard, dict) or guard.get("status") != "certified":
            continue
        pattern = guard.get("path_glob")
        if not isinstance(pattern, str) or not pattern:
            continue
        if id(guard) in exact_ids or glob_match(pattern.casefold(), folded_rel):
            matched.append(guard)
    return matched


def _run_guards(
    contract: dict[str, Any], guards: list[dict[str, Any]], resulting_text: str
) -> list[str]:
    problems: list[str] = []
    for guard in guards:
        entity = str(guard.get("entity", "<unknown>"))
        for finding in validate_guarded_text(contract, guard, resulting_text):
            problems.append(_format_finding(entity, finding))
    return problems


def evaluate_hook_payload(
    payload: dict[str, Any], *, project_dir: str | None = None, proposed_text: Callable[[], str] | None = None,
) -> tuple[int, dict[str, Any] | None, str]:
    """Evaluate one PreToolUse payload -> (exit_code, stdout_json_or_None, stderr_text)."""
    try:
        req = _extract_request(payload, project_dir)
    except _BadInput as exc:
        return 2, None, f"domain-contract-guard: refusing this {payload.get('tool_name')}: {exc}\n"
    if req is None:
        return 0, None, ""
    tool_name, tool_input, target, start_dir = req

    in_checkout, repo_root = _target_in_starting_checkout(target, start_dir)
    if not in_checkout or repo_root is None:
        return 0, None, ""

    contract_path = _find_contract(repo_root)
    if contract_path is None:
        return 0, None, ""

    contract, contract_err = _load_and_validate_contract(contract_path)
    if contract_err is not None or contract is None:
        if target == contract_path:
            return 0, None, ""
        return 0, _deny_payload(contract_err or f"invalid domain contract '{contract_path}'"), ""

    relpath = target.relative_to(repo_root).as_posix()
    guards = _match_guards(
        contract, relpath, case_insensitive=_is_case_insensitive_fs(contract_path)
    )
    if not guards:
        return 0, None, ""

    resulting_text = proposed_text() if proposed_text else _build_resulting_text(tool_name, tool_input, target)
    if resulting_text is None:
        if _text_fields_ok(tool_name, tool_input):
            return 0, None, ""  # well-formed edit that does not apply: the tool itself reports the error
        # fail closed: content or edits that are not text cannot be checked against the contract
        return 0, _deny_payload(
            f"domain-contract guard cannot check {tool_name} on '{relpath}' (contract: {contract_path}): "
            "the call's content or edits are missing or not text"), ""

    try:
        problems = _run_guards(contract, guards, resulting_text)
    except Exception as exc:  # noqa: BLE001  (fail-closed on guarded paths only)
        return 2, None, f"domain-contract-guard error ({contract_path}): {exc}\n"

    if not problems:
        return 0, None, ""

    reason = (
        f"domain-contract guard denied {tool_name} on '{relpath}' "
        f"(contract: {contract_path}): " + "; ".join(problems)
    )
    return 0, _deny_payload(reason), ""


def main() -> int:
    # Fail closed (plan fail-closed-guards-2026-12-08): the settings.json wrapper starts this only in
    # a repo with a domain contract, so input it cannot read is refused, never waved through.
    try:
        payload = json.loads(sys.stdin.read())
    except (OSError, ValueError, RecursionError) as exc:
        payload = exc
    if not isinstance(payload, dict):
        sys.stderr.write("domain-contract-guard: refusing this call: its hook input is empty or not a JSON "
                         f"object ({type(payload).__name__}).\n")
        return 2
    if "--codex" in sys.argv:
        try:
            from codex_patch import evaluate_patch

            cwd = Path(payload["cwd"]).resolve()
            rc, out, err = evaluate_patch(payload, evaluate_hook_payload, _enclosing_git_root(cwd) or cwd)
        except (ValueError, KeyError, TypeError, AttributeError, ImportError, OSError,
                RuntimeError, subprocess.SubprocessError) as exc:
            sys.stderr.write(f"Gearbox could not approve this patch: {exc}\n")
            return 2
    else:
        try:
            rc, out, err = evaluate_hook_payload(payload)
        except UnicodeDecodeError as exc:  # an edit of a guarded file: its result cannot be checked
            rc, out = 2, None
            err = f"domain-contract-guard: refusing this call: the file on disk is not UTF-8 text (byte {exc.start}). Repair the file first.\n"
    if err:
        sys.stderr.write(err)
    if out is not None:
        sys.stdout.write(json.dumps(out) + "\n")
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
