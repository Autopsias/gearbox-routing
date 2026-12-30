#!/usr/bin/env python3
"""Hardened CLI wrapper for vendored grill-with-ui/server.mjs."""
from __future__ import annotations

import argparse
import contextlib
import fcntl
import hashlib
import json
import os
import shlex
import signal
import subprocess
import sys
import time
from collections.abc import Generator
from pathlib import Path
from typing import Any
from urllib import error as uerr, parse as uparse, request as ureq

import progress
import sandbox_preview as sbx

SERVER_MJS = Path(__file__).resolve().parent.parent / "vendor" / "grill-with-ui" / "server.mjs"
TOP_KEYS = frozenset({"topic", "intent", "doc", "project", "created", "note", "finished", "agent", "terms", "questions", "axes", "visual"})
STR_TOP = ("topic", "intent", "doc", "project", "created", "note")
Q_KEYS = frozenset({"id", "round", "title", "status", "rec", "multi", "body", "deps", "options", "level", "levelReason", "answer", "explore", "durable", "updated", "thread"})
STATUSES, LEVELS, POLL_SLICE_S = frozenset({"open", "answered", "deferred", "reopened"}), frozenset({"skim", "check", "careful", "yours"}), 1.0
def _fail(msg: str, code: int = 2) -> int:
    sys.stderr.write(f"ask_page: {msg}\n")
    return code
def _num(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)
def _pid_alive(pid: Any) -> bool:
    if not (isinstance(pid, int) and not isinstance(pid, bool) and 0 < pid <= 2**31 - 1):
        return False
    try:
        return os.kill(pid, 0) is None
    except (OverflowError, OSError) as exc:
        return isinstance(exc, PermissionError)
def _read_json(path: Path) -> Any:
    with contextlib.suppress(OSError, UnicodeDecodeError, json.JSONDecodeError):
        return json.loads(path.read_text(encoding="utf-8"))
    return None
@contextlib.contextmanager
def state_lock(path: Path) -> Generator[None]:
    with path.with_suffix(".lock").open("a+", encoding="utf-8") as fh:
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
def _write_json(path: Path, data: Any, raw: bytes | None = None) -> None:
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    tmp.write_bytes((json.dumps(data, indent=2) + "\n").encode("utf-8") if raw is None else raw)
    os.replace(tmp, path)  # single-writer: called under state_lock exclusive flock
def _read_events(session: Path) -> list[dict[str, Any]]:
    try:
        text = (session / "events.jsonl").read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return []
    out: list[dict[str, Any]] = []
    for raw_line in text.split("\n"):
        if (line := raw_line.rstrip("\r")).strip():
            with contextlib.suppress(json.JSONDecodeError):
                if isinstance(obj := json.loads(line), dict):
                    out.append(obj)
    return out
def _answer_hash(act: dict[str, Any]) -> str:
    body = {"q": act.get("q"), "kind": act.get("kind"), "option": act.get("option"), "options": sorted(str(x) for x in act["options"]) if isinstance(act.get("options"), list) else None, "text": act["text"].strip() if isinstance(act.get("text"), str) else None}
    return hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
def _load_ws(session: Path) -> dict[str, Any]:
    raw = _read_json(session / "ask_page_state.json")
    if not isinstance(raw, dict):
        return {"handled_answers": {}, "synced_seq": 0, "cursor": 0, "skipped_seqs": [], "skipped_actions": {}, "reopened_after_seq": {}}
    ha = {k: v for k, v in raw["handled_answers"].items() if isinstance(k, str) and isinstance(v, str)} if isinstance(raw.get("handled_answers"), dict) else {}
    ss = sorted({x for x in raw["skipped_seqs"] if isinstance(x, int) and not isinstance(x, bool)}) if isinstance(raw.get("skipped_seqs"), list) else []
    sa = {k: sorted({i for i in v if isinstance(i, int) and not isinstance(i, bool)}) for k, v in raw["skipped_actions"].items() if isinstance(k, str) and isinstance(v, list)} if isinstance(raw.get("skipped_actions"), dict) else {}
    ras = {k: v for k, v in raw["reopened_after_seq"].items() if isinstance(k, str) and isinstance(v, int) and not isinstance(v, bool) and v >= 0} if isinstance(raw.get("reopened_after_seq"), dict) else {}
    return {"handled_answers": ha, "synced_seq": int(raw.get("synced_seq") or 0), "cursor": int(raw.get("cursor") or 0), "skipped_seqs": ss, "skipped_actions": sa, "reopened_after_seq": ras, **{k: raw[k] for k, t in (("prototype_sha256", str), ("prototype_pending", dict)) if isinstance(raw.get(k), t)}}
def _apply_handled_actions(ev: dict[str, Any], skip_idx: set[int], ws: dict[str, Any]) -> None:
    seq, ha, ras = int(ev.get("seq") or 0), ws["handled_answers"], ws["reopened_after_seq"]
    for idx, act in enumerate(ev.get("actions") or []):
        if idx in skip_idx or not isinstance(act, dict):
            continue
        if isinstance(qid := act.get("q"), str) and qid and seq > ras.get(qid, 0):
            if act.get("type") == "reopen":
                ha.pop(qid, None)
            elif act.get("type") == "answer":
                ha[qid] = _answer_hash(act)
def _sync_handled(session: Path) -> dict[str, Any]:
    ws, st = _load_ws(session), _read_json(session / "state.json")
    h = st["agent"].get("handled") if isinstance(st, dict) and isinstance(st.get("agent"), dict) else 0
    handled = h if isinstance(h, int) and not isinstance(h, bool) and h > 0 else 0
    if handled > ws["synced_seq"]:
        skipped_seqs = set(ws["skipped_seqs"])
        for ev in _read_events(session):
            seq = int(ev.get("seq") or 0)
            if ws["synced_seq"] < seq <= handled and seq not in skipped_seqs:
                _apply_handled_actions(ev, set(ws["skipped_actions"].get(str(seq), ())), ws)
        ws["synced_seq"] = handled
        ws["skipped_seqs"] = [s for s in ws["skipped_seqs"] if s > handled]
        ws["skipped_actions"] = {k: v for k, v in ws["skipped_actions"].items() if k.isdigit() and int(k) > handled}
    ws["cursor"] = max(ws["cursor"], handled)
    return ws
def _validate_patch(patch: Any, existing: Any) -> list[str]:
    if not isinstance(patch, dict):
        return ["patch must be a JSON object"]
    allowed = ", ".join(sorted(TOP_KEYS))
    errs = [f"unknown top-level key {k!r} (allowed: {allowed})" for k in patch if k not in TOP_KEYS]
    errs.extend(f"{k} must be a string" for k in STR_TOP if patch.get(k) is not None and not isinstance(patch[k], str))
    if (ag := patch.get("agent")) is not None:
        errs.extend(["agent must be an object"] if not isinstance(ag, dict) else [m for bad, m in ((ag.get("status") not in (None, "waiting", "working"), 'agent.status must be "waiting" or "working"'), (ag.get("handled") is not None and (not isinstance(ag["handled"], int) or isinstance(ag["handled"], bool) or ag["handled"] < 0), "agent.handled must be a non-negative integer")) if bad])
    if (qs := patch.get("questions")) is not None:
        if not isinstance(qs, list):
            return [*errs, "questions must be an array"]
        cur = existing.get("questions") if isinstance(existing, dict) else None
        known = {q["id"] for q in cur if isinstance(q, dict) and isinstance(q.get("id"), str)} if isinstance(cur, list) else set()
        for i, q in enumerate(qs):
            if not isinstance(q, dict):
                errs.append(f"questions[{i}] must be an object")
                continue
            qid, opts = q.get("id"), q.get("options")
            lbl, is_new = (qid if isinstance(qid, str) and qid else f"questions[{i}]"), isinstance(qid, str) and bool(qid) and qid not in known
            errs.extend(f"{lbl}: unknown question key {qk!r}" for qk in q if qk not in Q_KEYS)
            errs.extend(m for bad, m in (
                (not isinstance(qid, str) or not qid, f"questions[{i}].id must be a non-empty string"), (is_new and (not isinstance(q.get("title"), str) or not q.get("title")), f"{lbl}: new question requires non-empty string title"),
                (is_new and not _num(q.get("round")), f"{lbl}: new question requires numeric round"), (is_new and not isinstance(q.get("rec"), dict), f"{lbl}: new question requires object rec"),
                (q.get("title") is not None and not isinstance(q["title"], str), f"{lbl}.title must be a string"), (q.get("round") is not None and not _num(q["round"]), f"{lbl}.round must be a number"),
                (q.get("status") is not None and (not isinstance(q["status"], str) or q["status"] not in STATUSES), f"{lbl}.status must be one of {sorted(STATUSES)}"), (q.get("rec") is not None and not isinstance(q["rec"], dict), f"{lbl}.rec must be an object"),
                (q.get("level") is not None and (not isinstance(q["level"], str) or q["level"] not in LEVELS), f"{lbl}.level must be one of {sorted(LEVELS)}"), (is_new and q.get("level") is not None and (not isinstance(q.get("levelReason"), str) or not q["levelReason"].strip()), f"{lbl}.levelReason is required when level is set"),
                (opts is not None and (not isinstance(opts, list) or not all(isinstance(o, dict) and isinstance(o.get("k"), str) for o in opts)), f'{lbl}.options must be an array of {{"k","text"}} objects'),
            ) if bad)
    return errs
def _run_node(args: list[str], *, input_bytes: bytes | None = None, forward: bool = True) -> int:
    proc = subprocess.run(["node", str(SERVER_MJS), *args], input=input_bytes, capture_output=True)
    if forward:
        sys.stdout.buffer.write(proc.stdout)
        sys.stderr.buffer.write(proc.stderr)
    return proc.returncode
def _is_dup_action(act: Any, seq: int, active: dict[tuple[str, bool], str], ras: dict[str, int]) -> bool:
    if not (isinstance(act, dict) and isinstance(qid := act.get("q"), str) and qid):
        return False
    key = (qid, seq > ras.get(qid, 0))
    if act.get("type") == "reopen":
        active.pop(key, None)
    elif act.get("type") == "answer":
        if active.get(key) == (h := _answer_hash(act)):
            return True
        active[key] = h
    return False
def _filter_send(ev: dict[str, Any], active: dict[tuple[str, bool], str], ws: dict[str, Any]) -> tuple[dict[str, Any] | None, bool]:
    seq = int(ev.get("seq") or 0)
    if seq in ws["skipped_seqs"]:
        return None, True
    if not isinstance(actions := ev.get("actions"), list) or not actions:
        return ev, False
    prior_skip = set(ws["skipped_actions"].get(str(seq), ()))
    kept, skipped_idx = [], set(prior_skip)
    for idx, act in enumerate(actions):
        if idx in prior_skip or _is_dup_action(act, seq, active, ws["reopened_after_seq"]):
            skipped_idx.add(idx)
        else:
            kept.append(act)
    if not kept and skipped_idx:
        ws["skipped_seqs"] = sorted({*ws["skipped_seqs"], seq})
        ws["skipped_actions"].pop(str(seq), None)
        return None, True
    if skipped_idx:
        ws["skipped_actions"][str(seq)] = sorted(skipped_idx)
    return {**ev, "actions": kept}, False
def _server_pid(session: Path) -> int | None:
    pid = info.get("pid") if isinstance(info := _read_json(session / "server.json"), dict) else None
    return pid if isinstance(pid, int) and not isinstance(pid, bool) else None
def _safe_resolve(p: str) -> Path | None:
    try:
        return Path(p).resolve()
    except (OSError, ValueError):
        return None
def _cmd_matches_server(cmdline: str | list[str], session: Path) -> bool:
    try:
        tokens = cmdline if isinstance(cmdline, list) else shlex.split(cmdline)
    except ValueError:
        return False
    if "serve" not in tokens or not any(t == str(SERVER_MJS) or (t.endswith("server.mjs") and _safe_resolve(t) == SERVER_MJS) for t in tokens):
        return False
    target = session.resolve()
    vals = [tokens[i + 1] if t == "--session" and i + 1 < len(tokens) else t.split("=", 1)[1] for i, t in enumerate(tokens) if (t == "--session" and i + 1 < len(tokens)) or t.startswith("--session=")]
    return any(_safe_resolve(v) == target for v in vals)
def _pid_cmdline(pid: int) -> str | list[str] | None:
    with contextlib.suppress(OSError):
        if raw := Path(f"/proc/{pid}/cmdline").read_bytes():
            return [t.decode("utf-8", "surrogateescape") for t in raw.split(b"\x00") if t]
    for cmd in (["ps", "-ww", "-p", str(pid), "-o", "args="], ["ps", "-p", str(pid), "-o", "args="]):
        if (ps := subprocess.run(cmd, capture_output=True, text=True)).returncode == 0 and ps.stdout.strip():
            return ps.stdout.strip()
    return None
def _apply_reopen_patch(session: Path, ws: dict[str, Any], reopened: list[str], pre_reopen_seq: int) -> None:
    active = {(k, True): v for k, v in ws["handled_answers"].items()}
    for ev in _read_events(session):
        if ws["cursor"] < int(ev.get("seq") or 0) <= pre_reopen_seq:
            _filter_send(ev, active, ws)
    for qid in reopened:
        ws["handled_answers"].pop(qid, None)
        ws["reopened_after_seq"][qid] = max(ws["reopened_after_seq"].get(qid, 0), pre_reopen_seq)
def _cmd_patch(args: argparse.Namespace) -> int:
    if not (session := Path(args.session).resolve()).is_dir():
        return _fail(f"no such session folder: {session}")
    try:
        raw = Path(args.file).read_bytes() if args.file else (b"" if sys.stdin.isatty() else sys.stdin.buffer.read())
        if not raw.strip():
            return _fail("no patch: pipe JSON on stdin or pass --file <path>")
        patch = progress.with_header(json.loads(raw.decode("utf-8")), session)  # so the count cannot drift
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        return _fail(f"invalid patch input: {exc}")
    with state_lock(state_file := session / "ask_page_state.json"):  # held from the state read through the write; shared with serve and preview
        if errs := _validate_patch(patch, st := _read_json(session / "state.json")) + sbx.proto_patch_errs(patch, st):
            return _fail(f"patch rejected ({len(errs)} error(s)):\n" + "\n".join(f"  - {e}" for e in errs))
        reopened = [q["id"] for q in (patch.get("questions") or []) if isinstance(q, dict) and q.get("status") == "reopened" and isinstance(q.get("id"), str)]
        pre_reopen_seq = max((int(e.get("seq") or 0) for e in _read_events(session)), default=0) if reopened else 0
        if (rc := _run_node(["patch", "--session", str(session)], input_bytes=json.dumps(patch).encode())) == 0:
            ws = _sync_handled(session)
            if reopened:
                _apply_reopen_patch(session, ws, reopened, pre_reopen_seq)
            _write_json(state_file, ws)
    return rc
def _scan_events(session: Path, ws: dict[str, Any], *, after: int = 0, stop_first: bool = False) -> tuple[list[dict[str, Any]], int]:
    start, active, saw_valid, out = ws["cursor"], {(k, True): v for k, v in ws["handled_answers"].items()}, False, []
    for ev in _read_events(session):
        if (seq := int(ev.get("seq") or 0)) <= start:
            continue
        filtered, pure_dup = _filter_send(ev, active, ws)
        if pure_dup:
            if not saw_valid:
                ws["cursor"] = seq
            if seq > after:
                sys.stderr.write(f"ask_page: REPEAT_SEND_SKIPPED seq={seq}\n")
                after = seq
        else:
            saw_valid = True
            if seq > after and filtered is not None:
                out.append(filtered)
                if stop_first:
                    break
    return out, after
def _cmd_pending(args: argparse.Namespace) -> int:
    if not (session := Path(args.session).resolve()).is_dir():
        return _fail(f"no such session folder: {session}")
    with state_lock(state_file := session / "ask_page_state.json"):
        ws = _sync_handled(session)
        out, _ = _scan_events(session, ws, after=ws["cursor"])
        _write_json(state_file, ws)
    sys.stdout.write("".join(json.dumps(ev, separators=(",", ":")) + "\n" for ev in out))
    return 0
def _cmd_wait(args: argparse.Namespace) -> int:
    if not (session := Path(args.session).resolve()).is_dir():
        return _fail(f"no such session folder: {session}")
    if not _pid_alive(pid := _server_pid(session)):
        return _fail(f"SERVER_DEAD (pid {pid!r} not running)", 4)
    with state_lock(state_file := session / "ask_page_state.json"):
        ws = _sync_handled(session)
        scan_after = max(args.after, ws["cursor"]) if args.after is not None else max(max((int(e.get("seq") or 0) for e in _read_events(session)), default=0), ws["cursor"])
    deadline = time.monotonic() + float(args.timeout)
    while True:
        with state_lock(state_file):
            ws = _sync_handled(session)
            out, scan_after = _scan_events(session, ws, after=scan_after, stop_first=True)
            _write_json(state_file, ws)
        if out:
            sys.stdout.write(json.dumps(out[0], separators=(",", ":")) + "\n")
            return 0
        if not _pid_alive(pid := _server_pid(session)):
            return _fail(f"SERVER_DEAD (pid {pid!r} not running)", 4)
        if (rem := deadline - time.monotonic()) <= 0:
            return _fail("IDLE_TIMEOUT", 3)
        try:
            if (rc := _run_node(["wait", "--session", str(session), "--after", str(scan_after), "--timeout", f"{min(rem, POLL_SLICE_S):.3f}"], forward=False)) not in (0, 3):
                return rc
        except BlockingIOError:  # the machine cannot start a program now: keep listening
            time.sleep(POLL_SLICE_S)
def _cmd_health(args: argparse.Namespace) -> int:
    session, info, st = Path(args.session).resolve(), _read_json(Path(args.session).resolve() / "server.json"), _read_json(Path(args.session).resolve() / "state.json")
    pid, port, url = (info.get(k) if isinstance(info, dict) else None for k in ("pid", "port", "url"))
    pid_ok, port_ok, state_ok = _pid_alive(pid), False, isinstance(st, dict) and isinstance(st.get("questions"), list)
    errs = ([] if pid_ok else [f"server pid {pid!r} is not alive"]) + ([] if state_ok else ["state.json missing or invalid"])
    if isinstance(url, str) and url:
        try:
            u = uparse.urlsplit(url)
            with ureq.urlopen(uparse.urlunsplit((u.scheme, u.netloc, "/listener", u.query, "")), timeout=1.5) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
                port_ok = resp.status == 200 and isinstance(payload, dict) and payload.get("session") == str(session)
            errs += [] if port_ok else [f"listener at {url} did not match session"]
        except (uerr.URLError, OSError, UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
            errs.append(f"port unreachable at {url}: {exc}")
    else:
        errs.append("server.json missing url")
    errs.extend(proto := sbx.locked_health(sys.modules[__name__], session))
    ok = pid_ok and port_ok and state_ok and not proto
    print(json.dumps({"ok": ok, "session": str(session), "pid": pid, "pid_alive": pid_ok, "port": port, "port_reachable": port_ok, "state_valid": state_ok, "prototype_visual_ok": not proto, "errors": errs}))
    return int(not ok)
def _cmd_stop(args: argparse.Namespace) -> int:
    session = Path(args.session).resolve()
    if not _pid_alive(pid := _server_pid(session)) or pid is None:
        return 0 if print(json.dumps({"ok": True, "stopped": False, "pid": pid, "reason": "not running"})) is None else 0
    if (cmdline := _pid_cmdline(pid)) is None or not _cmd_matches_server(cmdline, session):
        return _fail(f"refusing to stop pid {pid}: command does not match vendored server.mjs for this session", 1)
    try:
        with contextlib.suppress(ProcessLookupError):
            os.kill(pid, signal.SIGTERM)
    except PermissionError:
        return _fail(f"permission denied stopping pid {pid}", 1)
    end = time.monotonic() + 2.0
    while _pid_alive(pid) and time.monotonic() < end:
        time.sleep(0.05)
    print(json.dumps({"ok": not (still := _pid_alive(pid)), "stopped": not still, "pid": pid, **({"reason": "still running after SIGTERM"} if still else {})}))
    return int(still)
def _node_args(sub: str, args: argparse.Namespace) -> list[str]:
    cmd = [sub] + [x for f, a in (("--session", "session"), ("--topic", "topic"), ("--intent", "intent"), ("--doc", "doc"), ("--port", "port"), ("--host", "host"), ("--open-command", "open_command"), ("--timeout", "timeout")) if (v := getattr(args, a, None)) is not None for x in (f, str(v))]
    return cmd + [f for f, a in (("--lan", "lan"), ("--open", "open"), ("--detach", "detach"), ("--all", "all")) if getattr(args, a, False)]
def _build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="ask_page.py", description="Hardened CLI wrapper for grill-with-ui/server.mjs")
    sub, sess = p.add_subparsers(dest="cmd", required=True), argparse.ArgumentParser(add_help=False)
    sess.add_argument("--session", required=True)
    sp, sv = sub.add_parser("new"), sub.add_parser("serve", parents=[sess])
    for flag in ("--topic", "--intent", "--doc"):
        sp.add_argument(flag, default="")
    for flag in ("--port", "--host", "--open-command"):
        sv.add_argument(flag)
    for flag in ("--lan", "--open", "--detach"):
        sv.add_argument(flag, action="store_true")
    sp = sub.add_parser("url", parents=[sess])
    sp.add_argument("--timeout")
    sp.add_argument("--all", action="store_true")
    sub.add_parser("patch", parents=[sess]).add_argument("--file")
    sp = sub.add_parser("preview", parents=[sess])
    for flag, kind in (("--file", str), ("--note", str), ("--seq", int)):
        sp.add_argument(flag, type=kind)
    sp = sub.add_parser("wait", parents=[sess])
    sp.add_argument("--after", type=int)
    sp.add_argument("--timeout", type=float, default=480.0)
    for name in ("stop", "pending", "health"):
        sub.add_parser(name, parents=[sess])
    return p
def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    # preview and serve (with its prototype guards) live in sandbox_preview.py, which gets this module
    fn = {"preview": lambda a: sbx.cmd_preview(sys.modules[__name__], a), "serve": lambda a: sbx.cmd_serve(sys.modules[__name__], a), "patch": _cmd_patch, "pending": _cmd_pending, "wait": _cmd_wait, "health": _cmd_health, "stop": _cmd_stop}.get(args.cmd)
    return fn(args) if fn else _run_node(_node_args(args.cmd, args))
if __name__ == "__main__":
    raise SystemExit(main())
