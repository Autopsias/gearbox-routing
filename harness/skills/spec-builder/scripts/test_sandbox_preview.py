"""Containment and CLI tests for sandbox_preview.py and ask_page.py preview (prv-03)."""
from __future__ import annotations

import argparse
import base64
import fcntl
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
from html.parser import HTMLParser
from pathlib import Path
from unittest import mock
from urllib import request as ureq

import pytest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import ask_page  # noqa: E402
import sandbox_preview as sbx  # noqa: E402
from sandbox_preview import PreviewError, build_sandboxed_preview  # noqa: E402

ASK_PAGE = HERE / "ask_page.py"
VENDOR = HERE.parent / "vendor" / "grill-with-ui"
META_PREFIX = '<!DOCTYPE html>\n<meta http-equiv="Content-Security-Policy" content="'
SCRIPT = "document.body.style.background = 'rgb(255,0,255)';\nconst b = document.querySelector('button');\nb.addEventListener('click', () => { b.textContent = 'clicked'; });"
CLEAN = f"<!doctype html><html><head><style>button {{ color: red; }}</style></head><body><button>Go</button><script>{SCRIPT}</script></body></html>"
NEW = CLEAN.replace("Go", "New")
BOM = chr(0xFEFF)


def _b64(body: str) -> str:
    return "sha256-" + base64.b64encode(hashlib.sha256(body.encode("utf-8")).digest()).decode()


def _run_ask(*args: str, env: dict[str, str] | None = None, stdin: str | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run([sys.executable, str(ASK_PAGE), *args], input=stdin, env=env, capture_output=True, text=True)


def _new_session(tmp_path: Path) -> tuple[Path, dict[str, str]]:
    env = dict(os.environ, GRILL_HOME=str(tmp_path / "grill_home"))
    r = _run_ask("new", "--topic", "T", "--intent", "I", env=env)
    assert r.returncode == 0, r.stderr
    return Path(json.loads(r.stdout)["session"]), env


def _state(session: Path) -> dict:
    return json.loads((session / "state.json").read_text(encoding="utf-8"))


def _set_visual(session: Path, visual: dict) -> None:
    st = _state(session)
    st["visual"] = visual
    (session / "state.json").write_text(json.dumps(st), encoding="utf-8")


def _fake_server(monkeypatch, session: Path, *extra: str) -> None:
    """server.json names this live process; its command line is faked as server.mjs serve for session."""
    (session / "server.json").write_text(json.dumps({"pid": os.getpid(), "port": 1, "url": "http://127.0.0.1:1/", "host": "127.0.0.1"}), encoding="utf-8")
    monkeypatch.setattr(ask_page, "_pid_cmdline", lambda pid: ["node", str(ask_page.SERVER_MJS), "serve", "--session", str(session), *extra])


def _decoy(session: Path) -> subprocess.Popen[bytes]:
    """A live process whose command line reads as this session's loopback server.mjs (never binds a port)."""
    proc = subprocess.Popen([sys.executable, "-c", "import time;time.sleep(60)", str(ask_page.SERVER_MJS), "serve", "--session", str(session)])
    (session / "server.json").write_text(json.dumps({"pid": proc.pid, "port": 1, "url": "http://127.0.0.1:1/", "host": "127.0.0.1"}), encoding="utf-8")
    return proc


def _preview_ns(session: Path, src: Path, seq: int | None = None, note: str | None = None) -> argparse.Namespace:
    return argparse.Namespace(session=str(session), file=str(src), seq=seq, note=note)


# ---- (1)-(4), (6), (7), (10): the assembler ----

def test_clean_interactive_preview_gets_exact_hash_and_meta_first():
    res = build_sandboxed_preview(CLEAN)
    assert res.script_hashes == (_b64(SCRIPT),)
    assert res.html.startswith(META_PREFIX + "default-src 'none';")
    assert f"script-src '{_b64(SCRIPT)}'" in res.csp
    assert res.html.lower().count("<!doctype") == 1
    assert res.sha256 == hashlib.sha256(res.html.encode()).hexdigest()


def test_csp_closes_forms_and_base_and_defaults_scripts_to_none():
    res = build_sandboxed_preview("<p>static</p>")
    assert "form-action 'none'" in res.csp and "base-uri 'none'" in res.csp
    assert res.csp.endswith("script-src 'none'")


def test_oversized_payload_is_refused():
    with pytest.raises(PreviewError, match="65536"):
        build_sandboxed_preview("<p>" + "x" * 65_536 + "</p>")
    assert build_sandboxed_preview("x" * 65_536).html  # exactly at the cap is fine


@pytest.mark.parametrize("bad,needle", [
    ('<script src="app.js"></script>', "script src"),
    ("<img src='https://evil.test/p.png'>", "external URLs"),
    ('<img src="//evil.test/p.png">', "external URLs"),
    ('<img srcset="a.png 1x, http://evil.test/b.png 2x">', "external URLs"),
    ('<link rel="stylesheet" href="http://evil.test/s.css">', "external URLs"),
    ('<form action="https://evil.test/collect"></form>', "external URLs"),
    ('<button formaction="//evil.test/x">x</button>', "external URLs"),
    ("<style>body { background: url(https://evil.test/a.png) }</style>", "url()"),
    ("<style>@import 'x.css';</style>", "url()"),
    ('<div style="background:url(//evil.test/a.png)">x</div>', "url()"),
    ('<base href="/">', "<base>"),
    ('<meta http-equiv="Refresh" content="0;url=http://evil.test">', "refresh"),
    ('<button onclick="go()">x</button>', "event handlers"),
    ("<svg onload=alert(1)></svg>", "event handlers"),
    ("<script>let x = 1;", "unclosed"),
])
def test_unsafe_inputs_are_refused_with_named_reason(bad, needle):
    with pytest.raises(PreviewError) as exc:
        build_sandboxed_preview(bad)
    assert needle in str(exc.value), str(exc.value)


@pytest.mark.parametrize("bad", [
    '<img src="https://evil.test/x.png" src="data:,">',
    '<a href="//evil.test/" href="#ok">x</a>',
    '<div style="background:url(https://evil.test/x)" style="color:red">x</div>',
    '<button onclick="go()" onclick="">x</button>',
    '<img SRC="https://evil.test/x.png" src="data:,">',
])
def test_repeated_attribute_is_refused(bad):
    """Browsers keep the first copy of a repeated attribute; refuse any repeat (case-insensitive)."""
    with pytest.raises(PreviewError, match="repeats attribute"):
        build_sandboxed_preview(bad + "<script>let a=1;</script>")


def test_author_csp_meta_is_stripped():
    res = build_sandboxed_preview('<head><meta http-equiv="Content-Security-Policy" content="script-src *"></head><p>x</p>')
    assert "script-src *" not in res.html
    assert res.html.count("Content-Security-Policy") == 1


def test_crlf_and_bom_hash_the_lf_normalised_body():
    crlf = build_sandboxed_preview("<script>\r\nlet a = 1;\r\nlet b = 2;\r</script>")
    assert crlf.script_hashes == (_b64("\nlet a = 1;\nlet b = 2;\n"),)
    assert "\r" not in crlf.html
    bom = build_sandboxed_preview(BOM + "<script>let a = 1;</script>")
    assert bom.script_hashes == (_b64("let a = 1;"),) and BOM not in bom.html


@pytest.mark.parametrize("src", ["<p>fragment</p><script>let a=1;</script>", "<script>let a=1;</script><html><head><title>t</title></head><body></body></html>"])
def test_meta_is_first_element_for_fragment_and_script_before_head(src):
    html = build_sandboxed_preview(src).html
    assert html.startswith(META_PREFIX)
    assert html.index("Content-Security-Policy") < html.index("<script>")


# ---- (15): the vendor's outer sandbox stays exactly allow-scripts ----

class _Frames(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.sandbox: list[str | None] = []

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "iframe" and a.get("id") == "visual-frame":
            self.sandbox.append(a.get("sandbox"))


def test_vendor_visual_contract_unchanged():
    server = (VENDOR / "server.mjs").read_text(encoding="utf-8")
    visual = server[server.index('pathname === "/visual"'):][:900]
    assert '{ "content-security-policy": "sandbox allow-scripts" }' in visual
    frames = _Frames()
    frames.feed((VENDOR / "page.html").read_text(encoding="utf-8"))
    assert len(frames.sandbox) == 1 and frames.sandbox[0] is not None
    assert set(frames.sandbox[0].split()) == {"allow-scripts"}


# ---- (8): the redraw seq claim ----

def test_prototype_regenerate_completes_matching_draw(tmp_path, monkeypatch):
    session, _ = _new_session(tmp_path)
    _fake_server(monkeypatch, session)
    src = tmp_path / "p.html"
    src.write_text(CLEAN, encoding="utf-8")
    assert ask_page.main(["preview", "--session", str(session), "--file", str(src)]) == 0
    st = _state(session)
    st["agent"] = {"status": "working", "handled": 8}
    st["visual"]["drawing"] = {"seq": 9, "since": "2026-12-09T00:00:00Z"}
    (session / "state.json").write_text(json.dumps(st), encoding="utf-8")
    assert sbx.cmd_preview(ask_page, _preview_ns(session, src, seq=10)) != 0
    assert _state(session)["visual"]["version"] == 1
    assert sbx.cmd_preview(ask_page, _preview_ns(session, src)) != 0  # no --seq while a draw is claimed
    assert sbx.cmd_preview(ask_page, _preview_ns(session, src, seq=9, note="v2")) == 0
    st = _state(session)
    assert st["visual"]["version"] == 2 and "drawing" not in st["visual"] and st["visual"]["note"] == "v2"
    assert st["agent"] == {"status": "working", "handled": 8}  # the Send is not acknowledged here: a Finish in the same Send must survive a restart
    # a retry of the finished draw (no draw in flight) neither republishes nor bumps the version
    before = (session / "visual.html").read_bytes()
    src.write_text(CLEAN.replace("Go", "Retry"), encoding="utf-8")
    assert sbx.cmd_preview(ask_page, _preview_ns(session, src, seq=9)) != 0
    assert _state(session)["visual"]["version"] == 2 and (session / "visual.html").read_bytes() == before


def test_refused_or_failed_first_publish_leaves_nothing_behind(tmp_path, monkeypatch):
    session, _ = _new_session(tmp_path)
    _fake_server(monkeypatch, session)
    src = tmp_path / "p.html"
    for body in ("", "<p>static</p>"):
        src.write_text(body, encoding="utf-8")
        assert sbx.cmd_preview(ask_page, _preview_ns(session, src)) != 0
    monkeypatch.setattr(ask_page, "_run_node", lambda a, **kw: 1)  # a valid first publish whose patch fails
    src.write_text(CLEAN, encoding="utf-8")
    assert sbx.cmd_preview(ask_page, _preview_ns(session, src)) == 1
    assert not any((session / n).exists() for n in ("visual.html", sbx.STAGED, "ask_page_state.json"))
    assert "kind" not in (_state(session).get("visual") or {})
    assert sbx.health_errors(session, _state(session), {"prototype_sha256": "x"})  # one-way: a published hash on a non-prototype state
    assert sbx.health_errors(session, _state(session), {"prototype_pending": {"version": 1, "sha256": "x"}}) == []  # never landed: inert


# ---- (9): loopback in both directions ----

@pytest.mark.parametrize("extra,ok", [((), True), (("--host", "127.0.0.1"), True), (("--host", "::1"), True), (("--lan",), False), (("--host", "0.0.0.0"), False), (("--host", "192.168.1.5"), False)])
def test_preview_requires_loopback_in_both_directions(tmp_path, monkeypatch, extra, ok):
    session, _ = _new_session(tmp_path)
    _fake_server(monkeypatch, session, *extra)
    src = tmp_path / "p.html"
    src.write_text(CLEAN, encoding="utf-8")
    assert (sbx.cmd_preview(ask_page, _preview_ns(session, src)) == 0) is ok
    assert (session / "visual.html").exists() is ok


@pytest.mark.parametrize("flags,needle", [(["--lan"], "prototype"), (["--host", "0.0.0.0"], "prototype"), (["--port=--lan"], "looks like an option"), (["--host=--lan"], "looks like an option"), (["--port", "80a"], "integer"), (["--port", "70000"], "integer")])
def test_serve_refuses_lan_or_bad_flags_on_prototype_session(tmp_path, flags, needle):
    session, env = _new_session(tmp_path)
    _set_visual(session, {"kind": "prototype", "version": 1})
    r = _run_ask("serve", "--session", str(session), "--detach", *flags, env=env)
    assert r.returncode == 2 and needle in r.stderr, r.stderr
    assert not (session / "server.json").exists()


def test_serve_stops_prototype_listener_registered_beyond_loopback(tmp_path, monkeypatch):
    session, _ = _new_session(tmp_path)
    _set_visual(session, {"kind": "prototype", "version": 1})
    victim = subprocess.Popen([sys.executable, "-c", "import time;time.sleep(60)"])

    def fake_node(a, **kw):  # stands in for a server.mjs that came up on all interfaces
        (session / "server.json").write_text(json.dumps({"pid": victim.pid, "port": 1, "url": "http://127.0.0.1:1/", "host": "0.0.0.0"}), encoding="utf-8")
        return 0

    monkeypatch.setattr(ask_page, "_run_node", fake_node)
    ns = argparse.Namespace(session=str(session), port=None, host=None, open_command=None, lan=False, open=False, detach=True)
    try:
        assert sbx.cmd_serve(ask_page, ns) == 1
        assert victim.wait(timeout=5) is not None
    finally:
        victim.kill()


def test_serve_foreground_registration_wait_is_bounded(tmp_path, monkeypatch):
    session, _ = _new_session(tmp_path)
    monkeypatch.setattr(sbx, "REGISTER_WAIT_S", 0.5)
    monkeypatch.setattr(ask_page, "SERVER_MJS", tmp_path / "hang.mjs")
    (tmp_path / "hang.mjs").write_text("setTimeout(() => {}, 60000);\n", encoding="utf-8")
    ns = argparse.Namespace(session=str(session), port=None, host=None, open_command=None, lan=False, open=False, detach=False)
    t0 = time.monotonic()
    assert sbx.cmd_serve(ask_page, ns) == 1
    assert time.monotonic() - t0 < 10


def test_preview_refuses_unreadable_missing_or_exposed_server(tmp_path, monkeypatch):
    session, _ = _new_session(tmp_path)
    src = tmp_path / "p.html"
    src.write_text(CLEAN, encoding="utf-8")
    assert sbx.cmd_preview(ask_page, _preview_ns(session, src)) != 0  # no server.json at all
    _fake_server(monkeypatch, session)
    info = json.loads((session / "server.json").read_text(encoding="utf-8"))
    (session / "server.json").write_text(json.dumps({**info, "host": "0.0.0.0"}), encoding="utf-8")  # bound beyond loopback
    assert "beyond loopback" in (sbx.server_guard(ask_page, session) or "")
    monkeypatch.setattr(ask_page, "_pid_cmdline", lambda pid: None)
    assert "unreadable" in (sbx.server_guard(ask_page, session) or "")
    assert sbx.cmd_preview(ask_page, _preview_ns(session, src)) != 0
    assert not (session / "visual.html").exists()


# ---- (11): stage, patch, then rename; the state on disk decides commit or abort ----

@pytest.mark.parametrize("mode", ["fail", "raise", "silent", "interrupt", "late_fail", "late_interrupt", "crash_after_rename"])
def test_state_on_disk_decides_commit_or_abort(tmp_path, monkeypatch, mode):
    """Whatever stops the patch (exit code, launch error, Ctrl-C), visual.html changes only if state.json moved."""
    published, raised = mode.startswith("late") or mode == "crash_after_rename", {"interrupt": KeyboardInterrupt, "late_interrupt": KeyboardInterrupt, "crash_after_rename": RuntimeError}.get(mode)
    session, _ = _new_session(tmp_path)
    _fake_server(monkeypatch, session)
    src = tmp_path / "p.html"
    src.write_text(CLEAN, encoding="utf-8")
    assert sbx.cmd_preview(ask_page, _preview_ns(session, src)) == 0
    old, new = (session / "visual.html").read_bytes(), build_sandboxed_preview(NEW).html.encode("utf-8")
    src.write_text(NEW, encoding="utf-8")
    real = ask_page._run_node

    def node(a, **kw):
        if published:
            assert real(a, **kw) == 0  # the patch lands first
        if mode == "raise":
            raise FileNotFoundError("node")
        if mode.endswith("interrupt"):
            raise KeyboardInterrupt
        return 0 if mode in ("silent", "crash_after_rename") else 1

    monkeypatch.setattr(ask_page, "_run_node", node)
    if mode == "crash_after_rename":  # the process dies after the rename, before the hash record
        monkeypatch.setattr(ask_page, "_sync_handled", mock.Mock(side_effect=RuntimeError("died")))
    if raised:
        with pytest.raises(raised):
            sbx.cmd_preview(ask_page, _preview_ns(session, src))
    else:
        assert (sbx.cmd_preview(ask_page, _preview_ns(session, src)) == 0) is published
    assert (session / "visual.html").read_bytes() == (new if published else old)
    assert _state(session)["visual"]["version"] == (2 if published else 1) and not (session / sbx.STAGED).exists()
    ws = json.loads((session / "ask_page_state.json").read_text(encoding="utf-8"))
    assert ("prototype_pending" in ws) is (mode == "crash_after_rename")  # only there did the hash record never run
    assert sbx.health_errors(session, _state(session), ws) == []


@pytest.mark.parametrize("when", ["before_patch", "after_patch"])
def test_crash_mid_publish_keeps_health_consistent(tmp_path, when):
    """SIGKILL of preview (no finally runs) between stage and patch, or between patch and rename."""
    session, env = _new_session(tmp_path)
    assert (real_node := shutil.which("node"))
    (bindir := tmp_path / "bin").mkdir()
    patch_first = f'"{real_node}" "$@"; ' if when == "after_patch" else ""
    (bindir / "node").write_text(f'#!/bin/sh\nif [ "$2" = patch ] && [ -n "$CRASH" ]; then {patch_first}kill -9 $PPID; exit 1; fi\nexec "{real_node}" "$@"\n', encoding="utf-8")
    (bindir / "node").chmod(0o755)
    env = dict(env, PATH=f"{bindir}:{env['PATH']}")
    decoy = _decoy(session)
    try:
        assert _run_ask("preview", "--session", str(session), env=env, stdin=CLEAN).returncode == 0
        old = (session / "visual.html").read_bytes()
        assert _run_ask("preview", "--session", str(session), env=dict(env, CRASH="1"), stdin=NEW).returncode == -9
        st, ws = _state(session), ask_page._load_ws(session)  # _load_ws: what every later ask_page command keeps
        assert (session / "visual.html").read_bytes() == old and (session / sbx.STAGED).exists()
        assert st["visual"]["version"] == (1 if when == "before_patch" else 2) and ws["prototype_pending"]["version"] == 2
        errs = sbx.health_errors(session, st, ws)
        assert errs == [] if when == "before_patch" else (len(errs) == 1 and "version 2" in errs[0]), errs
        health = json.loads(_run_ask("health", "--session", str(session), env=env).stdout)
        assert health["prototype_visual_ok"] is (when == "before_patch"), health
        assert _run_ask("preview", "--session", str(session), env=env, stdin=CLEAN.replace("Go", "Third")).returncode == 0
    finally:
        decoy.kill()
    assert not (session / sbx.STAGED).exists() and _state(session)["visual"]["version"] == (2 if when == "before_patch" else 3)
    assert sbx.health_errors(session, _state(session), ask_page._load_ws(session)) == []


# ---- (12): plain patch cannot enter or move prototype state ----

def test_plain_patch_cannot_create_first_prototype(tmp_path):
    session, env = _new_session(tmp_path)
    r = _run_ask("patch", "--session", str(session), env=env, stdin=json.dumps({"visual": {"kind": "prototype", "version": 1}}))
    assert r.returncode == 2 and "cannot be set by patch" in r.stderr, r.stderr
    _set_visual(session, {"kind": "diagram", "version": 1})
    r = _run_ask("patch", "--session", str(session), env=env, stdin=json.dumps({"visual": {"kind": "prototype"}}))
    assert r.returncode == 2 and _state(session)["visual"]["kind"] == "diagram"


def test_plain_patch_cannot_bump_prototype_version(tmp_path):
    session, env = _new_session(tmp_path)
    _set_visual(session, {"kind": "diagram", "version": 1})
    real_node = shutil.which("node")
    assert real_node
    bindir, mark = tmp_path / "bin", tmp_path / "preview-in-patch"
    bindir.mkdir()
    # A slow node: preview's Node patch runs inside the session lock, so the window stays open.
    (bindir / "node").write_text(f'#!/bin/sh\nif [ "$2" = patch ] && [ ! -e "{mark}" ]; then touch "{mark}"; sleep 2; fi\nexec "{real_node}" "$@"\n', encoding="utf-8")
    (bindir / "node").chmod(0o755)
    slow = dict(env, PATH=f"{bindir}:{env['PATH']}")
    decoy = _decoy(session)
    src = tmp_path / "p.html"
    src.write_text(CLEAN, encoding="utf-8")
    try:
        prev = subprocess.Popen([sys.executable, str(ASK_PAGE), "preview", "--session", str(session), "--file", str(src)], env=slow, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        deadline = time.monotonic() + 10
        while not mark.exists() and time.monotonic() < deadline:
            time.sleep(0.02)
        assert mark.exists(), prev.communicate()
        plain = subprocess.Popen([sys.executable, str(ASK_PAGE), "patch", "--session", str(session)], env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        assert plain.stdin is not None
        plain.stdin.write(json.dumps({"visual": {"version": 3}}))  # allowed on the diagram it would see without the lock
        plain.stdin.close()
        time.sleep(0.8)
        assert plain.poll() is None, "plain patch ran while preview held the session lock"
        assert _state(session)["visual"] == {"kind": "diagram", "version": 1}
        assert prev.wait(timeout=20) == 0, prev.stderr.read() if prev.stderr else ""
        assert plain.wait(timeout=20) == 2
        assert plain.stderr is not None and "cannot change on a prototype session" in plain.stderr.read()
    finally:
        decoy.kill()
    st = _state(session)
    assert st["visual"]["kind"] == "prototype" and st["visual"]["version"] == 2


def test_plain_patch_may_touch_other_visual_fields_on_prototype(tmp_path):
    session, env = _new_session(tmp_path)
    _set_visual(session, {"kind": "prototype", "version": 3})
    r = _run_ask("patch", "--session", str(session), env=env, stdin=json.dumps({"visual": {"stale": True, "drawing": {"seq": 4}, "version": 3}}))
    assert r.returncode == 0, r.stderr
    assert _state(session)["visual"]["drawing"]["seq"] == 4


# ---- (13): health catches an edit made outside preview ----

def test_health_flags_prototype_visual_changed_outside_preview(tmp_path, monkeypatch):
    session, env = _new_session(tmp_path)
    _fake_server(monkeypatch, session)
    src = tmp_path / "p.html"
    src.write_text(CLEAN, encoding="utf-8")
    assert sbx.cmd_preview(ask_page, _preview_ns(session, src)) == 0
    ws = json.loads((session / "ask_page_state.json").read_text(encoding="utf-8"))
    assert sbx.health_errors(session, _state(session), ws) == []
    with (session / "visual.html").open("a", encoding="utf-8") as fh:
        fh.write("<script>alert(1)</script>")
    assert sbx.health_errors(session, _state(session), ws)
    r = _run_ask("health", "--session", str(session), env=env)
    data = json.loads(r.stdout)
    assert r.returncode == 1 and data["prototype_visual_ok"] is False, data
    assert any("changed outside preview" in e for e in data["errors"]), data


# ---- (14) and (5): one listener per session, shared lock, real round-trip ----

def test_serve_refuses_second_listener(tmp_path):
    session, env = _new_session(tmp_path)
    decoy = _decoy(session)
    try:
        r = _run_ask("serve", "--session", str(session), "--detach", env=env)
    finally:
        decoy.kill()
    assert r.returncode == 2 and "already runs" in r.stderr, r.stderr


def test_serve_and_preview_share_session_lock(tmp_path):
    session, env = _new_session(tmp_path)
    lock = (session / "ask_page_state.json").with_suffix(".lock").open("a+", encoding="utf-8")
    fcntl.flock(lock.fileno(), fcntl.LOCK_EX)  # stands in for a preview mid-publish
    serve = subprocess.Popen([sys.executable, str(ASK_PAGE), "serve", "--session", str(session), "--detach"], env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        time.sleep(0.8)
        assert serve.poll() is None and not (session / "server.json").exists()
        fcntl.flock(lock.fileno(), fcntl.LOCK_UN)
        assert serve.wait(timeout=20) == 0, serve.stderr.read() if serve.stderr else ""
    finally:
        lock.close()
        _run_ask("stop", "--session", str(session), env=env)
    # Foreground serve releases the lock once its listener is registered, while Node keeps running.
    fg = subprocess.Popen([sys.executable, str(ASK_PAGE), "serve", "--session", str(session)], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline and not (ask_page._pid_alive(ask_page._server_pid(session)) and ask_page._server_pid(session) != fg.pid and fg.poll() is None and _listening(session)):
            time.sleep(0.05)
        src = tmp_path / "p.html"
        src.write_text(CLEAN, encoding="utf-8")
        r = _run_ask("preview", "--session", str(session), "--file", str(src), "--note", "v1", env=env)
        assert r.returncode == 0, r.stderr
        assert fg.poll() is None
    finally:
        _run_ask("stop", "--session", str(session), env=env)
        fg.wait(timeout=10)


def _listening(session: Path) -> bool:
    try:
        url = json.loads((session / "server.json").read_text(encoding="utf-8"))["url"].rstrip("/") + "/listener"
        with ureq.urlopen(url, timeout=1) as resp:
            return resp.status == 200
    except (OSError, ValueError, KeyError):
        return False


def test_preview_round_trip_against_live_server(tmp_path):
    session, env = _new_session(tmp_path)
    assert _run_ask("serve", "--session", str(session), "--detach", env=env).returncode == 0
    try:
        for n in (1, 2):
            r = _run_ask("preview", "--session", str(session), env=env, stdin=CLEAN.replace("Go", f"Go {n}"))
            assert r.returncode == 0, r.stderr
            out = json.loads(r.stdout.strip().splitlines()[-1])
            st = _state(session)
            assert st["visual"]["kind"] == "prototype" and st["visual"]["version"] == n == out["version"]
            served = (session / "visual.html").read_bytes()
            assert out["sha256"] == hashlib.sha256(served).hexdigest()
        url = json.loads((session / "server.json").read_text(encoding="utf-8"))["url"].rstrip("/") + "/visual"
        with ureq.urlopen(url, timeout=5) as resp:
            assert resp.read() == served
            assert resp.headers["content-security-policy"] == "sandbox allow-scripts"
        health = json.loads(_run_ask("health", "--session", str(session), env=env).stdout)
        assert health["ok"] is True and health["prototype_visual_ok"] is True, health
    finally:
        _run_ask("stop", "--session", str(session), env=env)
