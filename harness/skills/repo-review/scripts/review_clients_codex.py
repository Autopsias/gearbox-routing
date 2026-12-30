#!/usr/bin/env python3
"""review_clients_codex.py — Codex (`codex exec`) adapter for /repo-review.

Stdlib-only. Passes reasoning effort via `-c model_reasoning_effort=<level>`,
runs strictly read-only (`-s read-only`, `--ephemeral`, `--ignore-user-config`,
`--ignore-rules`, `-C <private_ro_dir>`), and parses JSONL + `-o` output.
"""
from __future__ import annotations

import os
import stat
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping

import review_clients_exec as rce
import review_clients_types as rct
import review_io as rio
import review_models as rm
import review_packet_fs as rpf
import review_packet_types as rpt


def _safe_codex_home(
    codex_home: Path | str | None,
    target_root: Path,
    base_env: Mapping[str, str],
) -> str | None:
    raw = str(codex_home) if codex_home is not None else (base_env.get("CODEX_HOME") or "").strip()
    if not raw or not os.path.isabs(raw):
        return None
    real_home = os.path.realpath(raw)
    if not os.path.isdir(real_home):
        return None
    real_target = os.path.realpath(str(target_root))
    if real_home == real_target or real_home.startswith(real_target + os.sep):
        return None
    if rio._git_root_for(real_home) is not None:
        return None
    return real_home


def build_codex_invocation(
    *,
    entry: rm.ModelEntry,
    recipient: rpt.RecipientBinding,
    thinking_level: str | None,
    packet_bytes: bytes,
    target_root: Path,
    input_ro_dir: Path,
    schema_path: Path,
    out_dir: Path,
    executables: rct.ClientExecutables,
    codex_home: Path | str | None = None,
    parent_env: Mapping[str, str] | None = None,
) -> tuple[rct.ClientInvocation | None, str | None]:
    """Validate eligibility and build an isolated `codex exec` invocation."""
    elig_err = rct.validate_level_eligibility(entry, thinking_level, recipient)
    if elig_err is not None:
        return None, elig_err
    if entry.destination_provider != "openai" or entry.client != "codex":
        return None, f"invalid_codex_target: {entry.destination_provider}/{entry.client}"

    exe_path, exe_err = rpf.resolve_safe_executable(
        executables.codex,
        target_root=target_root,
        allow_explicit_path=executables.allow_explicit_paths,
    )
    if exe_path is None:
        return None, exe_err or "codex_executable_not_found"

    level = str(thinking_level).strip().lower()
    last_message_path = out_dir / "codex_last_message.json"
    argv = (
        exe_path,
        "exec",
        "-m",
        entry.canonical_model_id,
        "-c",
        f"model_reasoning_effort={level}",
        "-s",
        "read-only",
        "-C",
        str(input_ro_dir),
        "--ephemeral",
        "--skip-git-repo-check",
        "--ignore-user-config",
        "--ignore-rules",
        "--color",
        "never",
        "--json",
        "--output-schema",
        str(schema_path),
        "-o",
        str(last_message_path),
        "-",
    )
    child_env = rio.safe_child_env(str(input_ro_dir), target_root=target_root)
    child_env.pop("CLAUDE_CODE_EFFORT_LEVEL", None)
    child_env.pop("CLAUDE_CONFIG_DIR", None)
    src_env = os.environ if parent_env is None else parent_env
    safe_home = _safe_codex_home(codex_home, target_root, src_env)
    if safe_home is not None:
        child_env["CODEX_HOME"] = safe_home

    stdin_bytes = rct.STATIC_REVIEW_PROMPT.encode("utf-8") + b"\n" + packet_bytes
    accepted = tuple(dict.fromkeys((entry.canonical_model_id, *entry.aliases)))
    return (
        rct.ClientInvocation(
            argv=argv,
            cwd=str(input_ro_dir),
            env=child_env,
            stdin_bytes=stdin_bytes,
            requested_model=entry.canonical_model_id,
            requested_thinking_level=level,
            accepted_model_ids=accepted,
            last_message_path=last_message_path,
        ),
        None,
    )


_CODEX_COMPLETION_EVENTS: frozenset[str] = frozenset({"turn.completed", "response.completed"})
_CODEX_START_EVENTS: frozenset[str] = frozenset({"turn.started", "response.created"})
_CODEX_ITEM_DONE_EVENTS: frozenset[str] = frozenset({"item.completed", "response.output_item.done"})
_CODEX_PROGRESS_SUFFIXES: tuple[str, ...] = (".started", ".updated", ".created", ".in_progress", ".delta")
_CODEX_ERROR_EVENTS: frozenset[str] = frozenset(
    {"error", "turn.failed", "turn.incomplete", "turn.cancelled", "response.failed", "response.incomplete", "response.cancelled"}
)
_CODEX_TERMINAL_STATUSES: frozenset[str] = frozenset({"completed"})


@dataclass
class _TurnEpoch:
    """Self-contained state for a single Codex turn; never shared across turns."""

    status: str = "idle"
    turn_id: str | None = None
    pending_text: str | None = None
    committed_text: str | None = None
    models: list[Any] = field(default_factory=list)
    efforts: list[Any] = field(default_factory=list)
    cost_usd: float | None = None


def _collect_confirmed_fields(
    container: Mapping[str, Any],
    models: list[Any],
    efforts: list[Any],
) -> None:
    """Collect provider-confirmed model and effort fields (never request metadata)."""
    models.extend((container.get("model"), container.get("served_model")))
    efforts.extend(
        (
            container.get("reasoning_effort"),
            container.get("model_reasoning_effort"),
            container.get("effort"),
            container.get("thinking_level"),
        )
    )
    reasoning = container.get("reasoning")
    if isinstance(reasoning, Mapping):
        efforts.extend((reasoning.get("effort"), reasoning.get("reasoning_effort")))


def _extract_codex_error(event: Mapping[str, Any], ev_type: str, is_completed: bool) -> str | None:
    """Check outer event, nested response/turn/item, and response.output for errors or nonterminal state."""
    if ev_type in _CODEX_ERROR_EVENTS:
        raw_err = event.get("message") or event.get("error")
        if isinstance(raw_err, Mapping):
            nested = rct.normalize_optional_str(raw_err.get("message") or raw_err.get("error"))
            return nested or "codex_event_error"
        return str(raw_err) if raw_err else "codex_event_error"
    if is_completed:
        return rct.check_terminal_response(
            event,
            allowed_statuses=_CODEX_TERMINAL_STATUSES,
            allowed_types=_CODEX_COMPLETION_EVENTS,
            allowed_subtypes=rct.TERMINAL_SUCCESS_SUBTYPES,
            require_type=True,
        )
    return rct.extract_explicit_error(event)


def _extract_content_text(content: Any) -> str | None:
    if not isinstance(content, list):
        return None
    parts: list[str] = []
    for block in content:
        if not isinstance(block, Mapping):
            continue
        btype = (rct.normalize_optional_str(block.get("type")) or "").lower()
        if btype not in {"output_text", "text"}:
            continue
        txt = block.get("text")
        if isinstance(txt, str) and txt.strip():
            parts.append(txt.strip())
    return "\n".join(parts) if parts else None


def _extract_assistant_message_text(item: Any) -> str | None:
    """Return text ONLY from a completed assistant/agent message item."""
    if not isinstance(item, Mapping):
        return None
    if "status" in item:
        item_status = rct.normalize_optional_str(item["status"])
        if item_status is None or item_status.lower() != "completed":
            return None
    item_type = (rct.normalize_optional_str(item.get("type")) or "").lower()
    role = rct.normalize_optional_str(item.get("role"))
    role_low = role.lower() if role is not None else None
    is_assistant = (
        (item_type == "agent_message" and role_low in {None, "assistant"})
        or (item_type == "message" and role_low == "assistant")
    )
    if not is_assistant:
        return None
    text = item.get("text")
    if isinstance(text, str) and text.strip():
        return text.strip()
    return _extract_content_text(item.get("content"))


def _output_item_turn_matches(item: Mapping[str, Any], expected_turn_id: str | None) -> bool:
    for key in ("turn_id", "response_id"):
        if key in item and item[key] is not None:
            norm = rct.normalize_optional_str(item[key])
            if norm is None or norm != expected_turn_id:
                return False
    return True


def _extract_completion_text(event: Mapping[str, Any], expected_turn_id: str | None) -> str | None:
    item = event.get("item")
    if isinstance(item, Mapping) and _output_item_turn_matches(item, expected_turn_id):
        direct = _extract_assistant_message_text(item)
        if direct is not None:
            return direct
    resp = event.get("response")
    if isinstance(resp, Mapping) and isinstance(resp.get("output"), list):
        found: str | None = None
        for out_item in resp["output"]:
            if isinstance(out_item, Mapping) and _output_item_turn_matches(out_item, expected_turn_id):
                txt = _extract_assistant_message_text(out_item)
                if txt is not None:
                    found = txt
        return found
    return None


def _event_turn_id(event: Mapping[str, Any]) -> tuple[str | None, bool]:
    """Return (turn_id_or_none, is_invalid) without coercing invalid values to anonymous."""
    candidates: list[Any] = [event.get("turn_id"), event.get("response_id")]
    for key in ("turn", "response"):
        sub = event.get(key)
        if isinstance(sub, Mapping):
            candidates.append(sub.get("id"))
    item = event.get("item")
    if isinstance(item, Mapping):
        candidates.extend((item.get("turn_id"), item.get("response_id")))
    seen: list[str] = []
    for cand in candidates:
        if cand is None:
            continue
        norm = rct.normalize_optional_str(cand)
        if norm is None:
            return None, True
        if norm not in seen:
            seen.append(norm)
    if len(seen) > 1:
        return None, True
    return (seen[0] if seen else None), False


def _collect_completion_meta(
    event: Mapping[str, Any],
) -> tuple[list[Any], list[Any], float | None]:
    models: list[Any] = []
    efforts: list[Any] = []
    _collect_confirmed_fields(event, models, efforts)
    cost = rct.parse_optional_cost_usd(event.get("cost_usd"))
    for sub_key in ("response", "turn"):
        sub = event.get(sub_key)
        if isinstance(sub, Mapping):
            _collect_confirmed_fields(sub, models, efforts)
            if cost is None:
                cost = rct.parse_optional_cost_usd(sub.get("cost_usd"))
    return models, efforts, cost


def _read_last_message(path: Path | None, max_bytes: int) -> tuple[str | None, str | None]:
    if path is None or not path.exists():
        return None, None
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    fd = -1
    try:
        fd = os.open(path, flags)
        fst = os.fstat(fd)
        if not stat.S_ISREG(fst.st_mode):
            return None, "malformed_response: codex last_message is not a regular file"
        with os.fdopen(fd, "rb") as fh:
            fd = -1
            data = fh.read(max_bytes + 1)
    except OSError:
        if path.is_symlink():
            return None, "malformed_response: codex last_message is not a regular file"
        return None, "malformed_response: unreadable codex last_message"
    finally:
        if fd >= 0:
            os.close(fd)
    if len(data) > max_bytes:
        return None, "malformed_response: codex last_message exceeded size cap"
    try:
        return data.decode("utf-8"), None
    except UnicodeDecodeError:
        return None, "malformed_response: codex last_message is invalid UTF-8"


def _apply_completion_event(
    epoch: _TurnEpoch, ev: Mapping[str, Any], ev_turn_id: str | None,
    *, has_error: bool, completed_ids: set[str],
) -> tuple[_TurnEpoch, str | None]:
    if has_error:
        return _TurnEpoch(status="in_progress", turn_id=ev_turn_id), None
    if epoch.status == "completed":
        return _TurnEpoch(status="in_progress"), "malformed_response: duplicate codex completion event without new turn"
    if epoch.status == "in_progress" and epoch.turn_id != ev_turn_id:
        return epoch, None
    ms, efs, cost = _collect_completion_meta(ev)
    inline = _extract_completion_text(ev, ev_turn_id)
    inherited = epoch.pending_text if epoch.status == "in_progress" else None
    if ev_turn_id is not None:
        completed_ids.add(ev_turn_id)
    return _TurnEpoch(
        status="completed", turn_id=ev_turn_id, committed_text=inline if inline is not None else inherited,
        models=ms, efforts=efs, cost_usd=cost,
    ), None


def _apply_item_done_event(
    epoch: _TurnEpoch, ev: Mapping[str, Any], ev_turn_id: str | None, completed_ids: set[str]
) -> tuple[_TurnEpoch, str | None]:
    msg = _extract_assistant_message_text(ev.get("item"))
    if epoch.status in {"idle", "completed"}:
        if ev_turn_id is not None and ev_turn_id in completed_ids:
            return _TurnEpoch(status="in_progress"), f"malformed_response: codex item for completed turn ID '{ev_turn_id}'"
        return _TurnEpoch(status="in_progress", turn_id=ev_turn_id, pending_text=msg), None
    if msg is not None and epoch.turn_id == ev_turn_id:
        epoch.pending_text = msg
    return epoch, None


def _apply_turn_event(
    epoch: _TurnEpoch, ev: Mapping[str, Any], ev_type: str,
    *, has_error: bool, completed_ids: set[str],
) -> tuple[_TurnEpoch, str | None]:
    ev_turn_id, id_invalid = _event_turn_id(ev)
    if id_invalid:
        return _TurnEpoch(status="in_progress"), "malformed_response: codex event has conflicting or invalid turn ID"
    if ev_type in _CODEX_START_EVENTS:
        if ev_turn_id in completed_ids:
            return _TurnEpoch(status="in_progress"), f"malformed_response: codex reused completed turn ID '{ev_turn_id}'"
        return _TurnEpoch(status="in_progress", turn_id=ev_turn_id), None
    if ev_type in _CODEX_COMPLETION_EVENTS:
        return _apply_completion_event(epoch, ev, ev_turn_id, has_error=has_error, completed_ids=completed_ids)
    if ev_type in _CODEX_ITEM_DONE_EVENTS:
        return _apply_item_done_event(epoch, ev, ev_turn_id, completed_ids)
    if epoch.status == "completed" and ev_type.endswith(_CODEX_PROGRESS_SUFFIXES):
        return _TurnEpoch(status="in_progress", turn_id=ev_turn_id), None
    if epoch.status == "idle" and ev_type == "response.in_progress":
        return _TurnEpoch(status="in_progress", turn_id=ev_turn_id), None
    return epoch, None


def _parse_codex_jsonl(
    stdout_text: str,
) -> tuple[str | None, str | None, str | None, str | None, float | None, str | None, str | None, bool, str | None]:
    epoch = _TurnEpoch()
    completed_ids: set[str] = set()
    event_err: str | None = None
    protocol_err: str | None = None
    for raw_line in stdout_text.split("\n"):
        line = raw_line.strip()
        if not line:
            continue
        try:
            ev = rct.loads_strict_json(line)
        except ValueError:
            return None, None, None, None, None, None, None, False, "malformed_response: codex JSONL line is not valid JSON"
        if not isinstance(ev, dict):
            return None, None, None, None, None, None, None, False, "malformed_response: codex JSONL event must be an object"
        ev_type = (rct.normalize_optional_str(ev.get("type")) or "").lower()
        err = _extract_codex_error(ev, ev_type, ev_type in _CODEX_COMPLETION_EVENTS)
        if err is not None and event_err is None:
            event_err = err
        epoch, step_err = _apply_turn_event(
            epoch, ev, ev_type, has_error=err is not None, completed_ids=completed_ids
        )
        if step_err is not None and protocol_err is None:
            protocol_err = step_err
    obs_model, model_conflict = rct.resolve_observed_field(epoch.models)
    obs_effort, level_conflict = rct.resolve_observed_field(epoch.efforts)
    has_completed = epoch.status == "completed" and protocol_err is None
    return (
        obs_model, model_conflict, obs_effort, level_conflict,
        epoch.cost_usd, event_err, epoch.committed_text if has_completed else None, has_completed, protocol_err,
    )


def parse_codex_output(
    outcome: rce.SubprocessOutcome,
    last_message_path: Path | None,
    *,
    max_output_bytes: int = rce.DEFAULT_MAX_OUTPUT_BYTES,
) -> rct.ParsedClientOutput:
    """Parse Codex JSONL events and structured `-o` last-message JSON."""
    stderr_text = outcome.stderr_bytes.decode("utf-8", errors="replace").strip()
    if outcome.stdout_truncated:
        return rct.ParsedClientOutput(
            None, None, None, None, "malformed_response: codex stdout exceeded output cap",
            is_malformed=True,
        )
    try:
        stdout_text = outcome.stdout_bytes.decode("utf-8")
    except UnicodeDecodeError:
        return rct.ParsedClientOutput(
            None, None, None, None, "malformed_response: codex stdout is invalid UTF-8",
            is_malformed=True,
        )

    (
        obs_model, model_conflict, obs_effort, level_conflict,
        cost_usd, event_err, last_text, has_completed, parse_err,
    ) = _parse_codex_jsonl(stdout_text)
    if outcome.returncode != 0:
        combined = " ".join(x for x in (event_err, stderr_text, stdout_text[:400]) if x)
        is_quota = rct.is_quota_error_text(combined)
        err_msg = event_err or stderr_text or f"codex exited with code {outcome.returncode}"
        return rct.ParsedClientOutput(
            None, obs_model, obs_effort, cost_usd, err_msg, is_quota_error=is_quota,
            model_conflict=model_conflict, level_conflict=level_conflict,
        )
    if event_err is not None:
        return rct.ParsedClientOutput(
            None, obs_model, obs_effort, cost_usd, event_err,
            is_quota_error=rct.is_quota_error_text(event_err),
            model_conflict=model_conflict, level_conflict=level_conflict,
        )
    if parse_err is not None:
        return rct.ParsedClientOutput(
            None, obs_model, obs_effort, cost_usd, parse_err, is_malformed=True,
            model_conflict=model_conflict, level_conflict=level_conflict,
        )
    if not has_completed:
        return rct.ParsedClientOutput(
            None, obs_model, obs_effort, cost_usd,
            "malformed_response: codex stream missing completed turn event",
            is_malformed=True,
            model_conflict=model_conflict, level_conflict=level_conflict,
        )

    file_text, file_err = _read_last_message(last_message_path, max_output_bytes)
    if file_err is not None:
        return rct.ParsedClientOutput(
            None, obs_model, obs_effort, cost_usd, file_err, is_malformed=True,
            model_conflict=model_conflict, level_conflict=level_conflict,
        )
    raw_payload_text = file_text if (file_text is not None and file_text.strip()) else last_text
    if not raw_payload_text:
        return rct.ParsedClientOutput(
            None, obs_model, obs_effort, cost_usd,
            "malformed_response: codex produced no structured review output",
            is_malformed=True,
            model_conflict=model_conflict, level_conflict=level_conflict,
        )
    try:
        raw_obj = rct.loads_strict_json(raw_payload_text)
    except ValueError:
        return rct.ParsedClientOutput(
            None, obs_model, obs_effort, cost_usd,
            "malformed_response: codex review output is not valid JSON",
            is_malformed=True,
            model_conflict=model_conflict, level_conflict=level_conflict,
        )
    valid_payload, val_err = rct.validate_review_payload(raw_obj)
    if val_err is not None:
        return rct.ParsedClientOutput(
            None, obs_model, obs_effort, cost_usd, val_err, is_malformed=True,
            model_conflict=model_conflict, level_conflict=level_conflict,
        )
    return rct.ParsedClientOutput(
        valid_payload, obs_model, obs_effort, cost_usd, None,
        model_conflict=model_conflict, level_conflict=level_conflict,
    )
