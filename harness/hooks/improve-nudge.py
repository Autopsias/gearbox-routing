#!/usr/bin/env python3
"""Emit bounded untrusted task signals for focused /improve checks (LEARN-01).

`prompt` and `finished` are signal-only (silent stdout, one untrusted JSON file in
`<state>/signals/` plus O(1) index pointers in `<state>/signal_index/`); `session-start`
keeps the 30-day `<state>/last-full-scope` freshness reminder. Never consults legacy
`.finished` markers or `improve_digest`.
State: ~/.gearbox-state/improve/ (override IMPROVE_NUDGE_STATE_DIR). Kill switch:
IMPROVE_NUDGE=off or <state>/DISABLED. Fails open (quiet exit 0).
"""

import hashlib
import itertools
import json
import os
import re
import sys
import threading
import time
import tomllib
from datetime import datetime, timezone
from pathlib import Path

_HOOK_DIR = str(Path(__file__).resolve().parent)
if _HOOK_DIR not in sys.path:
    sys.path.insert(0, _HOOK_DIR)

from improve_cmd_parse import MAX_CMD, CommandAnalysis, analyze_command  # noqa: E402

# Frozen: do not widen or narrow. Bare don't/stop/no words match ordinary instructions.
CORR = re.compile(r"(?i)(^\s*no\b[,.!]|\bwrong\b|i don'?t understand|what do you mean|not what i|why did you|i told you|you said|that'?s not|didn'?t work|still (broken|failing|wrong)|doesn'?t work|you missed|you forgot|don'?t do that|stop doing)")

SIGNAL_SCHEMA_VERSION, MAX_PROMPT, MAX_PRUNE_SCAN = 1, 600, 64
DAY = 86400
STALE_STAMP, THROTTLE, PRUNE_AGE = 30 * DAY, 7 * DAY, 14 * DAY

START_LINE = ("improve-nudge: no full-scope /improve in 30+ days. "
              "Offer the owner `/improve full` in one line.")


def _is_finishing_command(command: str, max_len: int | None = MAX_CMD) -> bool:
    return analyze_command(command, max_len=max_len).finishing


def _has_dry_run_hint(command: str, max_len: int | None = MAX_CMD) -> bool:
    return analyze_command(command, max_len=max_len).dry_run


def _has_help_hint(command: str, max_len: int | None = MAX_CMD) -> bool:
    return analyze_command(command, max_len=max_len).help_cmd


def state_dir() -> Path:
    return Path(os.environ.get("IMPROVE_NUDGE_STATE_DIR") or Path.home() / ".gearbox-state" / "improve")


def _sha(s: str) -> str:
    return hashlib.sha256(s.encode("utf-8")).hexdigest()


def _read_stdin():
    try:
        return json.loads(sys.stdin.read())
    except (OSError, ValueError, RecursionError):
        return None


def _session_id(data) -> str:
    sid = data.get("session_id") if isinstance(data, dict) else None
    return sid if isinstance(sid, str) else ""


_TASK_ID_ALLOW_RE = re.compile(r"^(?:task(?:-[a-z0-9]{1,12}){1,2}|t(?:-[a-z0-9]{1,12}|[0-9]{1,8}))$")


def _raw_str(data: dict, key: str) -> str:
    val = data.get(key)
    return val.strip() if isinstance(val, str) else ""


def _safe_task_id(raw: str) -> str:
    return raw if _TASK_ID_ALLOW_RE.fullmatch(raw) else ""


def _write_atomic(path: Path, text: str) -> None:
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.{time.time_ns()}.tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def _log(sd: Path, mode: str, sid_hash: str) -> None:
    line = f"{datetime.now(timezone.utc).isoformat()}\t{mode}\t{sid_hash}\t{os.getcwd()}\n"
    import shared_file

    shared_file.append_capped(sd / "fired.log", line.encode("utf-8"), 1024 * 1024, rule="drop_oldest_half")


def _prune(folder: Path) -> None:
    cutoff = time.time() - PRUNE_AGE
    try:
        with os.scandir(folder) as it:
            for entry in itertools.islice(it, MAX_PRUNE_SCAN):
                try:
                    if entry.stat(follow_symlinks=False).st_mtime < cutoff:
                        os.unlink(entry.path)
                except OSError:
                    pass
    except OSError:
        pass


def _is_pushback(prompt: str) -> bool:
    if len(prompt) > MAX_PROMPT or prompt.startswith("<"):
        return False
    return bool(CORR.search(prompt.replace("’", "'")))


def _codex_improve_available() -> bool:
    home = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
    skill = home / "skills/improve-harness/SKILL.md"
    if not skill.is_file():
        skill = Path.home() / ".agents/skills/improve-harness/SKILL.md"
    if not skill.is_file():
        return False
    config = home / "config.toml"
    if not config.exists():
        return True
    with config.open("rb") as stream:
        entries = tomllib.load(stream).get("skills", {}).get("config", [])
    return not any(
        isinstance(entry, dict)
        and entry.get("enabled") is False
        and (entry.get("name") == "improve-harness" or Path(str(entry.get("path", ""))).expanduser() == skill)
        for entry in entries
    )


def _write_signal_index(sd: Path, payload: dict, raw_json: str, *, raw_tid: str = "", raw_rev: str = "") -> None:
    idx_dir = sd / "signal_index"
    idx_dir.mkdir(parents=True, exist_ok=True)
    base = idx_dir.resolve()
    names: list[str] = []
    sh = str(payload.get("session_hash") or "")
    if sh and re.fullmatch(r"[0-9a-f]{64}", sh):
        names.append(f"s-{sh}.json")
    if raw_tid:
        names.append(f"k-{_sha(raw_tid)}.json")
        if raw_rev:
            names.append(f"t-{_sha(f'{raw_tid}\0{raw_rev}')}.json")
    for name in names:
        out = (idx_dir / name).resolve()
        if out.is_relative_to(base) and out.parent == base:
            _write_atomic(out, raw_json)  # single-writer: atomic os.replace of latest per-key signal pointer


def _emit_signal(sd: Path, payload: dict, *, raw_tid: str = "", raw_rev: str = "") -> None:
    sig_dir = sd / "signals"
    sig_dir.mkdir(parents=True, exist_ok=True)
    _prune(sig_dir)
    ns = time.time_ns()
    sh = re.sub(r"[^a-zA-Z0-9_-]", "", str(payload.get("session_hash", ""))[:16]) or "anon"
    kind = re.sub(r"[^a-zA-Z0-9_-]", "", str(payload.get("kind", "sig"))) or "sig"
    name = f"{ns}-{os.getpid()}-{sh}-{kind}.json"
    base = sig_dir.resolve()
    out = (sig_dir / name).resolve()
    if not out.is_relative_to(base) or out.parent != base:
        return
    raw_json = json.dumps(payload, separators=(",", ":"))
    _write_atomic(out, raw_json)  # single-writer: unique per-event filename (ns-pid-hash-kind)
    _write_signal_index(sd, payload, raw_json, raw_tid=raw_tid, raw_rev=raw_rev)


def _signal_payload(data: dict, sid: str, kind: str, source: str, **extra) -> tuple[dict, str, str]:
    raw_tid, raw_rev = _raw_str(data, "task_id"), _raw_str(data, "revision")
    payload = {
        "schema_version": SIGNAL_SCHEMA_VERSION, "trusted": False, "kind": kind, "source": source,
        "client": "codex" if "turn_id" in data else "claude", "session_hash": _sha(sid),
        "task_id": _safe_task_id(raw_tid),
        "task_hash": _sha(raw_tid) if raw_tid else "",
        "revision_hash": _sha(raw_rev) if raw_rev else "",
        "ts": round(time.time(), 3), **extra,
    }
    return payload, raw_tid, raw_rev


def mode_prompt(sd: Path) -> None:
    data = _read_stdin()
    sid = _session_id(data)
    if not sid or not isinstance(data, dict) or data.get("agent_id"):
        return
    prompt = data.get("prompt")
    if not isinstance(prompt, str) or not _is_pushback(prompt):
        return
    if "turn_id" in data and not _codex_improve_available():
        return
    payload, raw_tid, raw_rev = _signal_payload(data, sid, "prompt_correction", "hook:prompt")
    _emit_signal(sd, payload, raw_tid=raw_tid, raw_rev=raw_rev)


def mode_session_start(sd: Path) -> None:
    sid = _session_id(_read_stdin())
    sd.mkdir(parents=True, exist_ok=True)
    for folder_name in ("sessions", "signals", "signal_index"):
        if (sd / folder_name).is_dir():
            _prune(sd / folder_name)
    stamp, last, now = sd / "last-full-scope", sd / "last-start-nudge", time.time()
    try:
        stamp_age = now - stamp.stat().st_mtime
    except OSError:
        stamp.touch()  # first run: seed, stay silent
        return
    if stamp_age <= STALE_STAMP:
        return
    try:
        if now - last.stat().st_mtime <= THROTTLE:
            return
    except OSError:
        pass
    _log(sd, "session-start", _sha(sid) if sid else "-")
    last.touch()
    print(START_LINE)


def _extract_commands(ti: dict) -> list[str]:
    if isinstance(ti.get("command"), str):
        return [ti["command"][:MAX_CMD]]
    out: list[str] = []
    for v in ti.values():
        for s in (v if isinstance(v, list) else [v]):
            if isinstance(s, str):
                out.append(s[:MAX_CMD])
                if len(out) >= 16:
                    return out
    return out


def mode_finished(sd: Path) -> None:
    data = _read_stdin()
    sid = _session_id(data)
    if not sid or not isinstance(data, dict) or data.get("agent_id"):
        return
    ti = data.get("tool_input")
    if not isinstance(ti, dict):
        return
    matched: CommandAnalysis | None = next(
        (a for c in _extract_commands(ti) if (a := analyze_command(c)).finishing), None,
    )
    if matched is None or ("turn_id" in data and not _codex_improve_available()):
        return
    payload, raw_tid, raw_rev = _signal_payload(
        data, sid, "completion_intent", "hook:finished", intent_only=True,
        dry_run_hint=matched.dry_run, help_hint=matched.help_cmd,
    )
    _emit_signal(sd, payload, raw_tid=raw_tid, raw_rev=raw_rev)


def main() -> int:
    try:
        if os.environ.get("IMPROVE_NUDGE") == "off":
            return 0
        sd = state_dir()
        if (sd / "DISABLED").exists():
            return 0
        handlers = {"prompt": mode_prompt, "session-start": mode_session_start, "finished": mode_finished}
        handler = handlers.get(sys.argv[1] if len(sys.argv) > 1 else "")
        if handler is not None:
            handler(sd)
    except Exception:  # noqa: BLE001 — fail open: an unexpected error means no signal and a quiet exit
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
