"""Tests for scripts/fleet/probe_live_apps.py and com.gearbox.live-probes.plist."""

from __future__ import annotations

import http.client
import json
import os
import plistlib
import sys
import threading
import urllib.error
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parent.parent
sys.path.insert(0, str(HERE))

import probe_live_apps as pla  # noqa: E402
import schedule as sch  # noqa: E402


@pytest.fixture()
def stub_server():
    """Local ThreadingHTTPServer with per-route configurable (status, body, content_type)."""
    routes: dict[tuple[str, str], tuple[int, str, str]] = {}

    class Handler(BaseHTTPRequestHandler):
        def _dispatch(self, method: str) -> None:
            length = int(self.headers.get("Content-Length", "0") or 0)
            if length:
                self.rfile.read(length)
            status, body, ctype = routes.get(
                (method, self.path), (404, "not found", "text/plain")
            )
            encoded = body.encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(encoded)))
            self.end_headers()
            self.wfile.write(encoded)

        def do_GET(self) -> None:  # noqa: N802
            self._dispatch("GET")

        def do_POST(self) -> None:  # noqa: N802
            self._dispatch("POST")

        def log_message(self, format: str, *args: object) -> None:
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    port = server.server_address[1]
    try:
        yield f"http://127.0.0.1:{port}", routes
    finally:
        server.shutdown()
        server.server_close()


def test_http_probe_200_with_canary_passes(stub_server):
    base, routes = stub_server
    routes[("GET", "/")] = (200, "<html><title>example-site shop</title></html>", "text/html")
    entry = {"name": "example-site", "slug": "example-site", "kind": "http", "url": f"{base}/", "canary_strings": ["example-site", "shop"]}
    rec = pla.run_probe(entry, slot="manual", now=datetime.now(timezone.utc))
    assert rec["status"] == "ok"
    assert rec["checks"][0]["ok"] is True


def test_http_probe_500_fails(stub_server):
    base, routes = stub_server
    routes[("GET", "/")] = (500, "<html>boom</html>", "text/html")
    entry = {"name": "example-site", "slug": "example-site", "kind": "http", "url": f"{base}/", "canary_strings": ["example-site"]}
    rec = pla.run_probe(entry, slot="manual", now=datetime.now(timezone.utc))
    assert rec["status"] == "fail"
    assert "HTTP 500" in rec["summary"]


def test_http_probe_missing_canary_fails(stub_server):
    base, routes = stub_server
    routes[("GET", "/")] = (200, "<html><body>parked domain</body></html>", "text/html")
    entry = {"name": "example-site", "slug": "example-site", "kind": "http", "url": f"{base}/", "canary_strings": ["example-site"]}
    rec = pla.run_probe(entry, slot="manual", now=datetime.now(timezone.utc))
    assert rec["status"] == "fail"
    assert "canary_strings" in rec["summary"]


def test_transient_urlerror_retry_recovers(monkeypatch):
    calls = {"n": 0}
    sleeps: list[float] = []

    class FakeResp:
        status = 200

        def read(self) -> bytes:
            return b"<html>example-site</html>"

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    def fake_urlopen(req, timeout=None):
        calls["n"] += 1
        if calls["n"] < 3:
            raise urllib.error.URLError("temporary DNS failure")
        return FakeResp()

    monkeypatch.setattr(pla.urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setattr(pla, "SLEEP", lambda s: sleeps.append(s))
    status, body, err = pla._http_request("https://example.com/", timeout=5.0)
    assert err is None and status == 200 and "example-site" in body
    assert calls["n"] == 3
    assert sleeps == [pla.RETRY_BACKOFF_S, pla.RETRY_BACKOFF_S]


def test_atomic_heartbeat_and_date_based_history_retention_no_line_cap(tmp_path):
    start = datetime(2026, 10, 1, 8, 15, tzinfo=timezone.utc)
    # Write 500 scheduled RunAtLoad runs over 60 days: day 1 must NOT be evicted.
    hist_path = tmp_path / "example-site.history.jsonl"
    old_91d = {
        "ts": (start + timedelta(days=60) - timedelta(days=91)).isoformat(),
        "slot": "scheduled",
        "status": "ok",
        "summary": "ancient",
        "checks": [],
    }
    lines = [json.dumps(old_91d)]
    for i in range(499):
        ts = start + timedelta(hours=i * 2.8)
        lines.append(
            json.dumps(
                {"ts": ts.isoformat(), "slot": "scheduled", "status": "ok", "summary": f"run-{i}", "checks": []}
            )
        )
    hist_path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    now = start + timedelta(days=60)
    rec = {"ts": now.isoformat(), "name": "example-site", "slug": "example-site", "slot": "scheduled", "status": "ok", "summary": "run-500", "checks": []}
    hb = pla.write_probe_outputs(tmp_path, "example-site", rec, slot="scheduled", now=now)
    assert hb == tmp_path / "example-site.json"
    assert json.loads(hb.read_text(encoding="utf-8"))["summary"] == "run-500"

    kept = [json.loads(ln) for ln in hist_path.read_text(encoding="utf-8").splitlines() if ln.strip()]
    assert len(kept) == 500  # 499 within 60d + 1 new; 91-day-old pruned
    assert kept[0]["summary"] == "run-0"
    assert kept[-1]["summary"] == "run-500"

    # Manual run writes heartbeat but MUST NOT append to history.jsonl
    manual_rec = {**rec, "slot": "manual", "summary": "manual-check"}
    pla.write_probe_outputs(tmp_path, "example-site", manual_rec, slot="manual", now=now + timedelta(minutes=5))
    assert json.loads(hb.read_text(encoding="utf-8"))["summary"] == "manual-check"
    after_manual = [ln for ln in hist_path.read_text(encoding="utf-8").splitlines() if ln.strip()]
    assert len(after_manual) == 500


def test_out_dir_override_preserves_containment(tmp_path, stub_server):
    base, routes = stub_server
    routes[("GET", "/")] = (200, "<html>example-site</html>", "text/html")
    cfg = tmp_path / "fleet.config.json"
    out_dir = tmp_path / "custom-out"
    cfg.write_text(
        json.dumps(
            {
                "live_probes": [
                    {
                        "name": "example-site",
                        "slug": "example-site",
                        "kind": "http",
                        "url": f"{base}/",
                        "canary_strings": ["example-site"],
                        "heartbeat": str(out_dir / "example-site.json"),
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    rc = pla.main(["--config", str(cfg), "--out-dir", str(out_dir), "--slot", "manual"])
    assert rc == 0
    assert (out_dir / "example-site.json").is_file()
    assert not (out_dir / "example-site.history.jsonl").exists()


def test_heartbeat_of_another_job_is_left_alone(tmp_path):
    hb = tmp_path / "mac-backup.json"
    hb.write_text("written by the backup", encoding="utf-8")
    cfg = tmp_path / "fleet.config.json"
    cfg.write_text(json.dumps({"live_probes": [{"name": "Mac backup", "slug": "mac-backup", "kind": "heartbeat",
                                                "heartbeat": str(hb)}]}), encoding="utf-8")
    assert pla.main(["--config", str(cfg), "--out-dir", str(tmp_path), "--slot", "scheduled"]) == 0
    assert hb.read_text(encoding="utf-8") == "written by the backup"
    assert not (tmp_path / "mac-backup.history.jsonl").exists()


def test_symlink_and_path_escape_refused(tmp_path):
    out_root = tmp_path / "probes"
    out_root.mkdir()
    outside = tmp_path / "outside.json"
    outside.write_text("do-not-touch", encoding="utf-8")
    (out_root / "evil.json").symlink_to(outside)

    now = datetime.now(timezone.utc)
    rec = {"ts": now.isoformat(), "name": "Evil", "slug": "evil", "slot": "scheduled", "status": "ok", "summary": "x", "checks": []}
    with pytest.raises(ValueError, match="escapes output root"):
        pla.write_probe_outputs(out_root, "evil", rec, slot="scheduled", now=now)
    assert outside.read_text(encoding="utf-8") == "do-not-touch"

    with pytest.raises(ValueError, match="invalid probe slug"):
        pla.write_probe_outputs(out_root, "../escape", rec, slot="scheduled", now=now)


def test_schedule_installed_live_probes_and_plist_contract(tmp_path, monkeypatch):
    assert "live-probes" in sch.JOBS
    monkeypatch.setattr(sch, "LAUNCHD_DIR", str(tmp_path))

    class _Res:
        returncode = sch.LAUNCHCTL_NOT_LOADED

    monkeypatch.setattr(sch, "LAUNCHCTL_RUNNER", lambda *a, **kw: _Res())
    assert sch.installed("live-probes") is False
    (tmp_path / "com.gearbox.live-probes.plist").write_text("<plist/>", encoding="utf-8")
    assert sch.installed("live-probes") is True

    plist_path = REPO_ROOT / "scripts" / "launchd" / "com.gearbox.live-probes.plist"
    parsed = plistlib.loads(plist_path.read_bytes())
    assert parsed["Label"] == "com.gearbox.live-probes"
    assert parsed["RunAtLoad"] is True
    assert "--slot scheduled" in " ".join(parsed["ProgramArguments"])
    slots = [(d["Hour"], d["Minute"]) for d in parsed["StartCalendarInterval"]]
    assert slots == [(2, 15), (8, 15), (14, 15), (20, 15)]


def test_incomplete_read_isolates_failure_and_runs_remaining_probes(tmp_path, monkeypatch):
    cfg = tmp_path / "fleet.config.json"
    out = tmp_path / "probes"
    cfg.write_text(
        json.dumps(
            {
                "live_probes": [
                    {"name": "First", "slug": "first", "kind": "http", "url": "http://bad.local/"},
                    {"name": "Second", "slug": "second", "kind": "http", "url": "http://good.local/"},
                ]
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(pla, "SLEEP", lambda _s: None)

    class _GoodResp:
        status = 200

        def read(self) -> bytes:
            return b"<html>ok</html>"

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    def fake_urlopen(req, timeout=None):
        if "bad.local" in req.full_url:
            raise http.client.IncompleteRead(b"part", 8)
        return _GoodResp()

    monkeypatch.setattr(pla.urllib.request, "urlopen", fake_urlopen)
    rc = pla.main(["--config", str(cfg), "--out-dir", str(out), "--slot", "scheduled"])
    assert rc == 0
    first = json.loads((out / "first.json").read_text(encoding="utf-8"))
    second = json.loads((out / "second.json").read_text(encoding="utf-8"))
    assert first["status"] == "fail"
    assert "IncompleteRead" in first["summary"]
    assert second["status"] == "ok"
