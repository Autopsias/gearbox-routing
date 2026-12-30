#!/usr/bin/env python3
"""Build a locked-down visual.html for spec-builder's question page (prototype previews).

The vendored grill-with-ui server serves /visual with `content-security-policy: sandbox allow-scripts`.
This module adds a second policy as a <meta> tag, placed as the first element of the document:
`default-src 'none'` plus a SHA-256 hash for each inline script, so only the exact scripts that
passed these checks run, and no subresource (fetch, XHR, WebSocket, img, font, style or script
URL) loads. It does NOT stop the frame from navigating itself, so it is not an anti-exfiltration
boundary. Stdlib only.

It also holds ask_page.py's `preview` and `serve` commands and the prototype guards of `patch`
and `health`, so ask_page.py stays under its size limit.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import re
import os
import shlex
import signal
import subprocess
import sys
import time
from dataclasses import dataclass
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

MAX_BYTES = 65_536
BASE_POLICY = "default-src 'none'; style-src 'unsafe-inline'; img-src data:; font-src data:; form-action 'none'; base-uri 'none'"
URL_ATTRS = frozenset({"src", "href", "xlink:href", "action", "formaction", "srcset", "imagesrcset", "poster", "data", "background", "cite", "ping", "manifest", "codebase", "archive", "longdesc", "icon"})
EXTERNAL_URL = re.compile(r"(?:^|[\s,])(?:https?:)?//", re.IGNORECASE)
CSS_EXTERNAL = re.compile(r"(?:url\(\s*['\"]?\s*(?:https?:)?//|@import)", re.IGNORECASE)
DOCTYPE = re.compile(r"\A\s*<!doctype[^>]*>", re.IGNORECASE)


class PreviewError(ValueError):
    """The input is not a safe prototype preview; the message names what to fix."""


@dataclass(frozen=True)
class PreviewResult:
    html: str
    csp: str
    script_hashes: tuple[str, ...]
    sha256: str  # hex digest of html encoded as UTF-8: what ask_page.py records for health


def normalise(text: str) -> str:
    """Strip a leading BOM and turn CRLF / lone CR into LF, as the browser does before hashing."""
    return text.removeprefix("\ufeff").replace("\r\n", "\n").replace("\r", "\n")


def script_hash(body: str) -> str:
    return "sha256-" + base64.b64encode(hashlib.sha256(body.encode("utf-8")).digest()).decode("ascii")


class _Scanner(HTMLParser):
    def __init__(self, text: str) -> None:
        super().__init__(convert_charrefs=True)
        self.text = text
        self.line_starts = [0] + [m.end() for m in re.finditer("\n", text)]
        self.errors: list[str] = []
        self.scripts: list[str] = []
        self.strip: list[tuple[int, int]] = []
        self.script_at: int | None = None
        self._style_at: int | None = None

    def _offset(self) -> int:
        line, col = self.getpos()
        return self.line_starts[line - 1] + col

    def _err(self, msg: str) -> None:
        self.errors.append(f"line {self.getpos()[0]}: {msg}")

    def _check_attrs(self, tag: str, amap: dict[str, str]) -> None:
        for name, value in amap.items():
            if name.startswith("on"):
                self._err(f"<{tag} {name}=...> inline event handlers are refused; attach listeners from an inline <script>")
            elif name in URL_ATTRS and EXTERNAL_URL.search(value):
                self._err(f"<{tag} {name}={value[:60]!r}> external URLs are refused; inline the asset as a data: URL")
            elif name == "style" and CSS_EXTERNAL.search(value):
                self._err(f"<{tag} style=...> external CSS url()/@import is refused")

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        start, raw = self._offset(), self.get_starttag_text() or ""
        names = [k.lower() for k, _ in attrs]
        if dups := sorted({n for n in names if names.count(n) > 1}):
            # browsers keep the first copy and a dict keeps the last, so a repeat could hide what is checked
            self._err(f"<{tag}> repeats attribute(s) {', '.join(dups)}; each attribute may appear once")
        amap = {k.lower(): (v or "") for k, v in attrs}
        self._check_attrs(tag, amap)
        equiv = amap.get("http-equiv", "").strip().lower()
        if tag == "base":
            self._err("<base> is refused")
        elif tag == "meta" and equiv == "refresh":
            self._err('<meta http-equiv="refresh"> is refused')
        elif tag == "meta" and equiv == "content-security-policy":
            self.strip.append((start, start + len(raw)))  # author CSP: ours replaces it
        elif tag == "script":
            if {"src", "href", "xlink:href"} & amap.keys():
                self._err("<script src=...> is refused; put the code inline")
            self.script_at = start + len(raw)
        elif tag == "style":
            self._style_at = start + len(raw)

    def handle_endtag(self, tag: str) -> None:
        if tag == "script" and self.script_at is not None:
            self.scripts.append(self.text[self.script_at:self._offset()])
            self.script_at = None
        elif tag == "style" and self._style_at is not None:
            if CSS_EXTERNAL.search(self.text[self._style_at:self._offset()]):
                self._err("<style> with external url()/@import is refused")
            self._style_at = None


def build_sandboxed_preview(html_text: str, *, max_bytes: int = MAX_BYTES) -> PreviewResult:
    """Validate html_text and return it wrapped in a hash-pinned default-src 'none' CSP."""
    size = len(html_text.encode("utf-8"))
    if size > max_bytes:
        raise PreviewError(f"preview is {size} bytes; the cap is {max_bytes} bytes")
    text = DOCTYPE.sub("", normalise(html_text), count=1)
    scanner = _Scanner(text)
    scanner.feed(text)
    scanner.close()
    if scanner.script_at is not None:
        scanner.errors.append("unclosed <script>: add </script>")
    if scanner.errors:
        raise PreviewError("; ".join(scanner.errors))
    for start, end in sorted(scanner.strip, reverse=True):
        text = text[:start] + text[end:]
    hashes = tuple(dict.fromkeys(script_hash(body) for body in scanner.scripts))
    csp = f"{BASE_POLICY}; script-src " + (" ".join(f"'{h}'" for h in hashes) if hashes else "'none'")
    # A meta CSP covers only what follows it, so it is the first element, before any author markup.
    out = f'<!DOCTYPE html>\n<meta http-equiv="Content-Security-Policy" content="{csp}">\n{text}'
    return PreviewResult(out, csp, hashes, hashlib.sha256(out.encode("utf-8")).hexdigest())


# ---- question-page wiring: ask_page.py's preview and serve, and its patch and health guards ----
# `ap` is the calling ask_page module (passed in, so its helpers and test monkeypatches apply).
LOOPBACK = frozenset({"127.0.0.1", "localhost", "::1", "::ffff:127.0.0.1"})  # server.mjs isLoopbackHost
VIA_PREVIEW = "only ask_page.py preview publishes a prototype"
STAGED = "visual.html.staged"  # preview's next file; server.mjs never serves it, so a crash leftover is inert
REGISTER_WAIT_S = 12.0


def is_proto(st: Any) -> bool:
    return isinstance(st, dict) and isinstance(st.get("visual"), dict) and st["visual"].get("kind") == "prototype"


def proto_patch_errs(patch: Any, st: Any) -> list[str]:
    """Plain `patch` may not enter prototype state, nor change visual.kind/version once in it."""
    if not isinstance(patch, dict) or "visual" not in patch:
        return []
    v, proto = patch["visual"], is_proto(st)
    if not isinstance(v, dict):
        return [f"visual cannot be replaced on a prototype session; {VIA_PREVIEW}"] if proto else []
    if not proto:
        return [f"visual.kind 'prototype' cannot be set by patch; {VIA_PREVIEW}"] if v.get("kind") == "prototype" else []
    return [f"visual.{k} cannot change on a prototype session; {VIA_PREVIEW}" for k in ("kind", "version") if k in v and v[k] != st["visual"].get(k)]


def health_errors(session: Path, st: Any, ws: Any) -> list[str]:
    """Does the served visual.html match the version state.json shows? Ignores a leftover staged file."""
    ws = ws if isinstance(ws, dict) else {}
    want, pend = ws.get("prototype_sha256"), ws.get("prototype_pending")
    if not is_proto(st):  # preview renames its file in only after the patch lands, so only a recorded hash counts here
        return [] if want is None else ["a prototype was published but visual.kind is no longer 'prototype' (state.json changed outside ask_page.py)"]
    landed = isinstance(pend, dict) and pend.get("version") == st["visual"].get("version")
    if landed:  # the pending patch landed: its staged file is the published one, renamed in or about to be
        want = pend.get("sha256")
    try:
        got = hashlib.sha256((session / "visual.html").read_bytes()).hexdigest()
    except OSError:
        got = None
    if got is not None and want == got:
        return []
    if landed:
        return [f"visual.html is not the file published as version {pend.get('version')}: a preview stopped before its rename, or the file changed since (run ask_page.py preview again)"]
    return ["prototype visual.html changed outside preview (republish it with ask_page.py preview)"]


def locked_health(ap: Any, session: Path) -> list[str]:
    """health_errors on one snapshot: preview changes state.json, visual.html and the hash under this lock."""
    if not session.is_dir():  # nothing to lock; health reports the missing folder through its other checks
        return []
    with ap.state_lock(state_file := session / "ask_page_state.json"):
        return health_errors(session, ap._read_json(session / "state.json"), ap._read_json(state_file))


def server_guard(ap: Any, session: Path) -> str | None:
    """None when exactly this session's server.mjs is alive and bound to loopback; else why not."""
    if (pid := ap._server_pid(session)) is None or not ap._pid_alive(pid):
        return "no live server for this session: start it with ask_page.py serve (loopback) first"
    cmd = ap._pid_cmdline(pid)
    try:
        tokens = cmd if isinstance(cmd, list) else shlex.split(cmd or "")
    except ValueError:
        tokens = []
    if not tokens or not ap._cmd_matches_server(tokens, session):
        return f"cannot confirm pid {pid} is this session's server.mjs (command line unreadable or foreign); refusing"
    hosts = [tokens[i + 1] if i + 1 < len(tokens) else "" for i, t in enumerate(tokens) if t == "--host"]
    if "--lan" in tokens or any(h not in LOOPBACK for h in hosts) or not bound_loopback(ap, session):
        return "the server listens beyond loopback (--lan or a non-loopback --host); prototypes publish only on loopback"
    return None


def bound_loopback(ap: Any, session: Path) -> bool:
    """The host server.mjs recorded in server.json when it started listening (what it actually bound)."""
    info = ap._read_json(session / "server.json")
    return isinstance(info, dict) and info.get("host") in LOOPBACK


def _preview_patch(cur: dict[str, Any], args: argparse.Namespace) -> tuple[dict[str, Any] | None, str | None]:
    drawing = cur.get("drawing")
    if drawing is None and args.seq is not None:  # a repeat of a completed draw must not republish
        return None, f"no draw is in flight for --seq {args.seq} (visual.drawing is empty); omit --seq for a fresh publish"
    if drawing is not None and (args.seq is None or not isinstance(drawing, dict) or drawing.get("seq") != args.seq):
        return None, f"another draw is in flight (visual.drawing={json.dumps(drawing)}); pass --seq of the draw you are answering"
    ver = cur.get("version")
    vis = {"kind": "prototype", "version": (ver if isinstance(ver, int) and not isinstance(ver, bool) else 0) + 1, "stale": False}
    if args.note is not None:
        vis["note"] = args.note
    patch: dict[str, Any] = {"visual": vis}
    if drawing is not None:  # clear the claimed draw; the agent acknowledges the Send itself after every action in it (e.g. Finish) is done
        vis["drawing"] = None
    return patch, None


def cmd_preview(ap: Any, args: argparse.Namespace) -> int:
    if not (session := Path(args.session).resolve()).is_dir():
        return int(ap._fail(f"no such session folder: {session}"))
    try:
        raw = Path(args.file).read_bytes() if args.file else (b"" if sys.stdin.isatty() else sys.stdin.buffer.read())
        res = build_sandboxed_preview(raw.decode("utf-8"))
    except (OSError, UnicodeDecodeError, PreviewError) as exc:
        return int(ap._fail(f"preview rejected: {exc}"))
    if not res.script_hashes:  # empty or static input is a diagram, not a prototype
        return int(ap._fail("preview rejected: no inline <script>; a prototype needs interaction (write a static diagram as visual.html instead)"))
    state_file = session / "ask_page_state.json"
    with ap.state_lock(state_file):  # the whole guard-stage-patch-rename runs under the session lock
        st = ap._read_json(session / "state.json")
        patch, err = _preview_patch(st["visual"] if isinstance(st, dict) and isinstance(st.get("visual"), dict) else {}, args)
        if patch is None or (err := err or server_guard(ap, session)) or (err := "; ".join(ap._validate_patch(patch, st))):
            return int(ap._fail(f"preview refused: {err}"))
        # Stage, record as pending, patch, then rename: visual.html changes only after state.json holds the new version.
        nxt, old_ws = patch["visual"]["version"], state_file.read_bytes() if state_file.is_file() else None
        landed, rc, why = False, 1, "preview patch did not land in state.json; visual.html unchanged"
        ap._write_json(  # single-writer: held under ap.state_lock(state_file); replaces any crash leftover
            session / STAGED, None, res.html.encode("utf-8"))  # path-contained: a fixed file name inside the resolved session folder
        ws = ap._load_ws(session)
        ws["prototype_pending"] = {"version": nxt, "sha256": res.sha256}  # lets health judge a crash at any step below
        ap._write_json(state_file, ws)  # single-writer: held under ap.state_lock(state_file)
        try:
            rc = ap._run_node(["patch", "--session", str(session)], input_bytes=json.dumps(patch).encode("utf-8"))
        except Exception as exc:  # noqa: BLE001 - launch failure or timeout: settled below like a nonzero exit
            rc, why = 1, f"preview patch failed: {exc}; visual.html unchanged"
        finally:  # also on KeyboardInterrupt: what state.json holds, not rc, decides commit or abort
            landed = _settle(ap, session, nxt, res.sha256, old_ws)
    if not landed:
        return int(ap._fail(why, rc or 1))
    print(json.dumps({"ok": True, "visual": str(session / "visual.html"), "version": nxt, "sha256": res.sha256, "scripts": len(res.script_hashes)}))
    return 0


def _settle(ap: Any, session: Path, nxt: int, sha: str, old_ws: bytes | None) -> bool:
    """Commit (rename the staged file in) if the patch landed in state.json, else abort; True when committed."""
    state_file, st = session / "ask_page_state.json", ap._read_json(session / "state.json")
    if not (is_proto(st) and st["visual"].get("version") == nxt):  # abort: visual.html and the version never moved
        (session / STAGED).unlink(missing_ok=True)
        if old_ws is None:
            state_file.unlink(missing_ok=True)
        else:
            ap._write_json(state_file, None, old_ws)  # single-writer: held under ap.state_lock(state_file) by cmd_preview
        return False
    os.replace(session / STAGED, session / "visual.html")  # single-writer: held under ap.state_lock(state_file) by cmd_preview
    ws = ap._sync_handled(session)
    ws.pop("prototype_pending", None)
    ws["prototype_sha256"] = sha
    ap._write_json(state_file, ws)  # single-writer: held under ap.state_lock(state_file) by cmd_preview
    return True


def _serve_arg_error(args: argparse.Namespace) -> str | None:
    """server.mjs reads a value starting with -- as a bare flag (--port=--lan would turn on LAN): refuse those."""
    for flag in ("port", "host", "open_command"):
        if isinstance(v := getattr(args, flag, None), str) and v.startswith("-"):
            return f"--{flag.replace('_', '-')} value {v!r} looks like an option; refusing"
    if args.port is not None and not (args.port.isascii() and args.port.isdigit() and int(args.port) <= 65535):
        return f"--port must be an integer 0-65535, got {args.port!r}"
    return None


def _stop_exposed(ap: Any, session: Path, pid: int | None) -> int:
    """A prototype session's listener came up beyond loopback: stop it and fail."""
    if pid is not None and ap._pid_alive(pid):
        os.kill(pid, signal.SIGTERM)
    return int(ap._fail("the server did not bind loopback (server.json host); stopped it: prototypes run only on loopback", 1))


def cmd_serve(ap: Any, args: argparse.Namespace) -> int:
    if not (session := Path(args.session).resolve()).is_dir():
        return int(ap._fail(f"no such session folder: {session}"))
    if err := _serve_arg_error(args):
        return int(ap._fail(err))
    args.session = str(session)  # never hand server.mjs a relative path that reads as a flag
    with ap.state_lock(session / "ask_page_state.json"):  # one listener per session; held until it is registered
        if is_proto(ap._read_json(session / "state.json")) and (args.lan or (args.host is not None and args.host not in LOOPBACK)):
            return int(ap._fail("refusing --lan or a non-loopback --host: this session shows a prototype, which runs only on loopback"))
        if (pid := ap._server_pid(session)) is not None and ap._pid_alive(pid) and ((cmd := ap._pid_cmdline(pid)) is None or ap._cmd_matches_server(cmd, session)):
            return int(ap._fail(f"a server (pid {pid}) already runs for this session: use url, or stop it first"))
        proto = is_proto(ap._read_json(session / "state.json"))
        if args.detach:  # server.mjs --detach returns once the child is listening and registered
            if (rc := int(ap._run_node(ap._node_args("serve", args)))) == 0 and proto and not bound_loopback(ap, session):
                return _stop_exposed(ap, session, ap._server_pid(session))
            return rc
        proc = subprocess.Popen(["node", str(ap.SERVER_MJS), *ap._node_args("serve", args)])
        deadline = time.monotonic() + REGISTER_WAIT_S  # bounded, so a stuck server never pins the session lock
        while proc.poll() is None and ap._server_pid(session) != proc.pid and time.monotonic() < deadline:
            time.sleep(0.05)
        if proc.poll() is None and ap._server_pid(session) != proc.pid:
            proc.terminate()
            return int(ap._fail(f"server did not register in server.json within {REGISTER_WAIT_S:.0f} s; stopped it", 1))
        if proc.poll() is None and proto and not bound_loopback(ap, session):
            return _stop_exposed(ap, session, proc.pid)
    return proc.wait()


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="sandbox_preview.py", description="Print a locked-down preview of an HTML file")
    p.add_argument("file")
    args = p.parse_args(argv)
    try:
        res = build_sandboxed_preview(Path(args.file).read_bytes().decode("utf-8"))  # bytes: the cap counts CRLF as read
    except (OSError, UnicodeDecodeError, PreviewError) as exc:
        sys.stderr.write(f"sandbox_preview: {exc}\n")
        return 2
    sys.stdout.write(res.html)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
