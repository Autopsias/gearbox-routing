"""End-to-end tests for Plan Board HTML renderer and 127.0.0.1 action server."""

from __future__ import annotations

from collections.abc import Generator
import concurrent.futures
import contextlib
import http.client
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import threading
import time
from typing import Any

import pytest

from scripts.plan_board._render_js import BOARD_JS
from scripts.plan_board.model import (
    BoardSnapshot,
    HardeningInfo,
    LifecycleState,
    PlanRecord,
    RepoInfo,
    WaveGroup,
)
from scripts.plan_board.reconcile import ReconcileResult
from scripts.plan_board.render import render_board_html
from scripts.plan_board.serve import PlanBoardServer, create_server
from scripts.plan_board.waves import ScheduleResult

_REPO_ROOT = Path(__file__).resolve().parents[2]


def _assert_under_tmp(tmp_path: Path, *paths: Path | str | None) -> None:
    root = os.path.realpath(tmp_path)
    for raw in paths:
        if raw is None:
            continue
        real = os.path.realpath(raw)
        if os.path.commonpath([root, real]) != root:
            raise AssertionError(f"Path {real} escapes isolated tmp_path {root}")


def _git(repo: Path, *args: str) -> str:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update({
        "GIT_AUTHOR_NAME": "Test User",
        "GIT_AUTHOR_EMAIL": "test@example.com",
        "GIT_COMMITTER_NAME": "Test User",
        "GIT_COMMITTER_EMAIL": "test@example.com",
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": "/dev/null",
    })
    res = subprocess.run(
        ["git", "-C", str(repo), *args],
        check=True,
        capture_output=True,
        text=True,
        env=env,
    )
    return res.stdout.strip()


def _init_git_repo(repo: Path) -> Path:
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, "init", "-b", "main")
    (repo / "README.md").write_text("# demo\n", encoding="utf-8")
    _git(repo, "add", "README.md")
    _git(repo, "commit", "-m", "initial")
    return repo


def _create_plan_dir(
    repo: Path,
    slug: str,
    *,
    title: str = "Demo Plan",
    session_status: str = "DONE",
    with_worktree_claim: bool = True,
    branch: str | None = None,
    commit_plan: bool = True,
) -> Path:
    plan_dir = repo / "_plans" / slug
    plan_dir.mkdir(parents=True, exist_ok=True)
    manifest = {
        "slug": slug,
        "title": title,
        "priority": "P1",
        "created": "2026-11-30",
        "sessions": [{"id": "s01", "title": "Session 1"}],
    }
    spec = {
        "slug": slug,
        "title": title,
        "priority": "P1",
        "created": "2026-11-30",
        "items": [{"id": "i1", "touches": ["src/app.py"]}],
    }
    (plan_dir / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    (plan_dir / "spec.json").write_text(json.dumps(spec), encoding="utf-8")
    (plan_dir / "PLAN.html").write_text(
        "<!DOCTYPE html>\n<html><body>\n"
        f"<!-- ARTICLE:s01:BEGIN -->\n"
        f'<article id="s01" data-session="s01" data-status="{session_status}"><h1>{title}</h1></article>\n'
        f"<!-- ARTICLE:s01:END -->\n"
        "</body></html>\n",
        encoding="utf-8",
    )
    if with_worktree_claim:
        wt_payload: dict[str, Any] = {"slug": slug, "branch": branch or f"plan/{slug}"}
        (plan_dir / "_plan_worktree.json").write_text(json.dumps(wt_payload), encoding="utf-8")
    if commit_plan and (repo / ".git").exists():
        _git(repo, "add", "_plans")
        _git(repo, "commit", "-m", f"add plan {slug}")
    return plan_dir


def _http_request(
    port: int,
    method: str,
    path: str,
    *,
    host: str | None = None,
    headers: dict[str, str] | None = None,
    body: bytes | str | None = None,
) -> tuple[int, dict[str, str], bytes]:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    try:
        conn.putrequest(method, path, skip_host=True)
        if host is not None:
            conn.putheader("Host", host)
        req_headers = dict(headers or {})
        raw_body: bytes | None = None
        if body is not None:
            raw_body = body.encode("utf-8") if isinstance(body, str) else body
            req_headers.setdefault("Content-Length", str(len(raw_body)))
        for k, v in req_headers.items():
            conn.putheader(k, v)
        conn.endheaders()
        if raw_body is not None:
            conn.send(raw_body)
        resp = conn.getresponse()
        data = resp.read()
        resp_headers = {k.lower(): v for k, v in resp.getheaders()}
        return resp.status, resp_headers, data
    finally:
        conn.close()


def _post_headers(server: PlanBoardServer, *, extra: dict[str, str] | None = None) -> dict[str, str]:
    hdrs = {
        "Content-Type": "application/json",
        "Origin": f"http://127.0.0.1:{server.port}",
        "X-Plan-Board-Token": server.csrf_token,
    }
    if extra:
        hdrs.update(extra)
    return hdrs


@contextlib.contextmanager
def _running_server(
    tmp_path: Path,
    *,
    roots: list[str],
    cache_path: Path,
    config_path: Path,
    static_html_path: Path | None = None,
) -> Generator[PlanBoardServer, None, None]:
    _assert_under_tmp(tmp_path, *roots, cache_path, config_path, static_html_path)
    srv = create_server(
        "127.0.0.1",
        0,
        roots=roots,
        config_path=config_path,
        cache_path=cache_path,
        static_html_path=static_html_path,
    )
    t = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    t.start()
    try:
        yield srv
    finally:
        srv.shutdown()
        srv.server_close()
        t.join(timeout=5)


def test_render_html_xss_safety_lanes_and_static_fallback(tmp_path: Path) -> None:
    repo_root = str(tmp_path / "repo a")
    evil_title = 'Plan <script>alert("xss")</script> " onclick="alert(1)'
    p_dir = str(tmp_path / "repo a" / "_plans" / "plan one")
    snap = BoardSnapshot(
        generated_at="2026-12-01T10:00:00Z",
        repos=[RepoInfo(canonical_primary_repo_root=repo_root, repo_id="repo-a")],
        plans=[
            PlanRecord(
                slug="plan-flight", plan_dir=p_dir + "-f", canonical_primary_repo_root=repo_root,
                repo_id="repo-a", lifecycle_state=LifecycleState.IN_FLIGHT, title="Active Plan",
                total_sessions=4, done_sessions=2, lock_active=True,
            ),
            PlanRecord(
                slug="plan-ready", plan_dir=p_dir, canonical_primary_repo_root=repo_root,
                repo_id="repo-a", lifecycle_state=LifecycleState.READY, title=evil_title,
                total_sessions=2, done_sessions=0,
            ),
            PlanRecord(
                slug="plan-harden", plan_dir=p_dir + "-h", canonical_primary_repo_root=repo_root,
                repo_id="repo-a", lifecycle_state=LifecycleState.HARDEN_BLOCKED, title="Blocked Harden",
                hardening=HardeningInfo(state="blocked", blockers_remaining=3),
            ),
            PlanRecord(
                slug="plan-zombie", plan_dir=p_dir + "-z", canonical_primary_repo_root=repo_root,
                repo_id="repo-a", lifecycle_state=LifecycleState.NEEDS_CLOSEOUT, title="Zombie Plan",
            ),
            PlanRecord(
                slug="plan-closed", plan_dir=p_dir + "-c", canonical_primary_repo_root=repo_root,
                repo_id="repo-a", lifecycle_state=LifecycleState.CLOSED, title="Done Plan",
                close_reason="CLOSEOUT.md",
            ),
        ],
    )
    sched = ScheduleResult(
        snapshot=snap,
        in_flight=[f"{repo_root}::plan-flight"],
        waves=[WaveGroup(1, "Wave 1", [f"{repo_root}::plan-ready"], {f"{repo_root}::plan-ready": ['waits on <img src=x onerror=alert(1)>']})],
        harden_unblock=[f"{repo_root}::plan-harden"],
        closeout=[f"{repo_root}::plan-zombie"],
        closed=[f"{repo_root}::plan-closed"],
    )
    recs = {p_dir + "-z": ReconcileResult(classification="merged_zombie", integrated=True, base_ref="main")}

    static_html = render_board_html(sched, reconciliations=recs, mode="static", csrf_token="MUST_NOT_LEAK")
    assert "MUST_NOT_LEAK" not in static_html
    assert 'data-mode="static"' in static_html
    assert '<script>alert("xss")</script>' not in static_html
    assert "<img src=x onerror=alert(1)>" not in static_html
    assert "&lt;script&gt;alert(&quot;xss&quot;)&lt;/script&gt;" in static_html
    assert "file://" in static_html
    assert "repo%20a/_plans/plan%20one/PLAN.html" in static_html
    assert "innerHTML" not in BOARD_JS
    assert "document.write" not in BOARD_JS

    script_part = static_html.split("<script>", 1)[1].split("</script>", 1)[0]
    assert evil_title not in script_part
    assert "plan-ready" not in script_part

    node_chk = subprocess.run(["node", "--check"], input=BOARD_JS, text=True, capture_output=True)
    assert node_chk.returncode == 0, node_chk.stderr


def test_server_refuses_non_loopback_and_enforces_host_csp_and_csrf(tmp_path: Path) -> None:
    for bad_host in ("0.0.0.0", "::", "localhost", "192.168.1.5"):
        with pytest.raises(ValueError, match="127.0.0.1"):
            create_server(bad_host, 0, roots=[str(tmp_path)], cache_path=tmp_path / "cache.json")

    repo = _init_git_repo(tmp_path / "ws" / "repo1")
    plan_dir = _create_plan_dir(repo, "alpha-2026-12-01", title="Alpha Plan")
    _git(repo, "checkout", "-b", "plan/alpha-2026-12-01")
    (repo / "work.txt").write_text("unmerged change\n", encoding="utf-8")
    _git(repo, "add", "work.txt")
    _git(repo, "commit", "-m", "wip")
    _git(repo, "checkout", "main")

    with _running_server(
        tmp_path,
        roots=[str(tmp_path / "ws")],
        cache_path=tmp_path / "cache.json",
        config_path=tmp_path / "missing-config.json",
        static_html_path=tmp_path / "board.html",
    ) as srv:
        # GET / succeeds with strict Host and frame-ancestors 'none'
        st, hdrs, body = _http_request(srv.port, "GET", "/", host=f"127.0.0.1:{srv.port}")
        assert st == 200
        assert hdrs.get("content-security-policy") == "frame-ancestors 'none'"
        assert srv.csrf_token.encode("utf-8") in body
        assert srv.csrf_token not in (tmp_path / "board.html").read_text(encoding="utf-8")

        # GET / rejects bad or missing Host (DNS rebinding guard)
        for bad_host in ("evil.example:8080", f"127.0.0.1:{srv.port + 1}", None):
            st_bad, _, _ = _http_request(srv.port, "GET", "/", host=bad_host)
            assert st_bad == 403

        # POST /api/refresh rejects missing/wrong/non-ASCII CSRF or Origin
        st_no_tok, _, _ = _http_request(
            srv.port, "POST", "/api/refresh", host=f"127.0.0.1:{srv.port}",
            headers={"Origin": f"http://127.0.0.1:{srv.port}"}, body="{}",
        )
        assert st_no_tok == 403
        st_non_ascii_tok, _, raw_non_ascii = _http_request(
            srv.port, "POST", "/api/refresh", host=f"127.0.0.1:{srv.port}",
            headers={
                "Origin": f"http://127.0.0.1:{srv.port}",
                "X-Plan-Board-Token": "tok\u00e9n",
            },
            body="{}",
        )
        assert st_non_ascii_tok == 403
        assert "CSRF token" in json.loads(raw_non_ascii)["error"]
        st_bad_orig, _, _ = _http_request(
            srv.port, "POST", "/api/refresh", host=f"127.0.0.1:{srv.port}",
            headers={"Origin": "http://evil.example", "X-Plan-Board-Token": srv.csrf_token}, body="{}",
        )
        assert st_bad_orig == 403

        # Valid POST /api/refresh works
        st_ref, _, _ = _http_request(
            srv.port, "POST", "/api/refresh", host=f"127.0.0.1:{srv.port}",
            headers=_post_headers(srv), body="{}",
        )
        assert st_ref == 200

        # Unknown plan_dir rejected with 403
        outside = tmp_path / "outside-plan"
        outside.mkdir()
        st_unk, _, _ = _http_request(
            srv.port, "POST", "/api/close", host=f"127.0.0.1:{srv.port}",
            headers=_post_headers(srv),
            body=json.dumps({"plan_dir": str(outside), "reason": "nope"}),
        )
        assert st_unk == 403

        # Unmerged close without force returns 409; with force returns 200
        st_409, _, raw_409 = _http_request(
            srv.port, "POST", "/api/close", host=f"127.0.0.1:{srv.port}",
            headers=_post_headers(srv),
            body=json.dumps({"plan_dir": str(plan_dir), "reason": "done"}),
        )
        assert st_409 == 409
        assert json.loads(raw_409)["requires_force"] is True
        assert not (plan_dir / "CLOSEOUT.md").exists()

        st_force, _, _ = _http_request(
            srv.port, "POST", "/api/close", host=f"127.0.0.1:{srv.port}",
            headers=_post_headers(srv),
            body=json.dumps({"plan_dir": str(plan_dir), "reason": "force close", "force": True}),
        )
        assert st_force == 200
        assert (plan_dir / "CLOSEOUT.md").is_file()


def test_post_fetch_metadata_is_optional_but_validated_when_present(tmp_path: Path) -> None:
    _init_git_repo(tmp_path / "ws" / "repo1")
    with _running_server(
        tmp_path,
        roots=[str(tmp_path / "ws")],
        cache_path=tmp_path / "cache.json",
        config_path=tmp_path / "missing.json",
    ) as srv:
        for hdr_val, expected in (
            (None, 200),
            ("same-origin", 200),
            ("none", 200),
            ("cross-site", 403),
            ("same-site", 403),
        ):
            extra = {"Sec-Fetch-Site": hdr_val} if hdr_val is not None else None
            st, _, _ = _http_request(
                srv.port, "POST", "/api/refresh",
                host=f"127.0.0.1:{srv.port}",
                headers=_post_headers(srv, extra=extra),
                body="{}",
            )
            assert st == expected, f"Sec-Fetch-Site={hdr_val!r} returned {st}, expected {expected}"


def test_closeout_rejects_invalid_reason_and_force(tmp_path: Path) -> None:
    repo = _init_git_repo(tmp_path / "ws" / "repo1")
    plan_dir = _create_plan_dir(repo, "beta-2026-12-01", title="Beta Plan")
    _git(repo, "branch", "plan/beta-2026-12-01")

    with _running_server(
        tmp_path,
        roots=[str(tmp_path / "ws")],
        cache_path=tmp_path / "cache.json",
        config_path=tmp_path / "missing.json",
    ) as srv:
        bad_close_payloads: list[Any] = [
            "not-an-object",
            {"plan_dir": str(plan_dir)},
            {"plan_dir": str(plan_dir), "reason": ""},
            {"plan_dir": str(plan_dir), "reason": "   \t\n  "},
            {"plan_dir": str(plan_dir), "reason": 123},
            {"plan_dir": str(plan_dir), "reason": None},
            {"plan_dir": str(plan_dir), "reason": "valid", "force": "true"},
            {"plan_dir": str(plan_dir), "reason": "valid", "force": "false"},
            {"plan_dir": str(plan_dir), "reason": "valid", "force": 1},
            {"plan_dir": str(plan_dir), "reason": "valid", "force": 0},
            {"plan_dir": str(plan_dir), "reason": "valid", "force": None},
        ]
        for payload in bad_close_payloads:
            st, _, _ = _http_request(
                srv.port, "POST", "/api/close",
                host=f"127.0.0.1:{srv.port}", headers=_post_headers(srv), body=json.dumps(payload),
            )
            assert st == 400, f"/api/close accepted invalid payload: {payload!r}"

        bad_supersede_payloads: list[Any] = [
            {"plan_dir": str(plan_dir), "replaced_by": "next-plan"},
            {"plan_dir": str(plan_dir), "reason": "   ", "replaced_by": "next-plan"},
            {"plan_dir": str(plan_dir), "reason": 99, "replaced_by": "next-plan"},
            {"plan_dir": str(plan_dir), "reason": "valid", "replaced_by": "next-plan", "force": "true"},
            {"plan_dir": str(plan_dir), "reason": "valid", "replaced_by": "next-plan", "force": 1},
            {"plan_dir": str(plan_dir), "reason": "valid"},
            {"plan_dir": str(plan_dir), "reason": "valid", "replaced_by": ""},
            {"plan_dir": str(plan_dir), "reason": "valid", "replaced_by": "   "},
            {"plan_dir": str(plan_dir), "reason": "valid", "replaced_by": None},
            {"plan_dir": str(plan_dir), "reason": "valid", "replaced_by": 42},
        ]
        for payload in bad_supersede_payloads:
            st, _, _ = _http_request(
                srv.port, "POST", "/api/supersede",
                host=f"127.0.0.1:{srv.port}", headers=_post_headers(srv), body=json.dumps(payload),
            )
            assert st == 400, f"/api/supersede accepted invalid payload: {payload!r}"

        assert not (plan_dir / "CLOSEOUT.md").exists()
        assert not (plan_dir / "SUPERSEDED.md").exists()


def test_open_plan_link_resolves_only_discovered_plan_html(tmp_path: Path) -> None:
    repo = _init_git_repo(tmp_path / "ws" / "repo1")
    plan_dir = _create_plan_dir(repo, "gamma-2026-12-01", title="Gamma Plan", session_status="TODO", with_worktree_claim=False)
    escape_dir = _create_plan_dir(repo, "escape-2026-12-01", title="Escape Plan", session_status="TODO", with_worktree_claim=False)
    secret_file = tmp_path / "secret.html"
    secret_file.write_text("<h1>SECRET</h1>", encoding="utf-8")
    (escape_dir / "PLAN.html").unlink()
    (escape_dir / "PLAN.html").symlink_to(secret_file)

    with _running_server(
        tmp_path,
        roots=[str(tmp_path / "ws")],
        cache_path=tmp_path / "cache.json",
        config_path=tmp_path / "missing.json",
    ) as srv:
        st, _, html_bytes = _http_request(srv.port, "GET", "/", host=f"127.0.0.1:{srv.port}")
        assert st == 200
        html_text = html_bytes.decode("utf-8")
        good_id = srv.opaque_id_for(str(plan_dir))
        escape_id = srv.opaque_id_for(str(escape_dir))
        assert f"/plans/{good_id}/PLAN.html" in html_text

        st_ok, hdrs_ok, plan_bytes = _http_request(
            srv.port, "GET", f"/plans/{good_id}/PLAN.html", host=f"127.0.0.1:{srv.port}",
        )
        assert st_ok == 200
        assert hdrs_ok.get("content-security-policy") == "sandbox allow-scripts"
        assert b"Gamma Plan" in plan_bytes

        # Unknown opaque ID and non-PLAN.html targets rejected
        st_404, _, _ = _http_request(srv.port, "GET", f"/plans/{'0' * 24}/PLAN.html", host=f"127.0.0.1:{srv.port}")
        assert st_404 == 404
        st_spec, _, _ = _http_request(srv.port, "GET", f"/plans/{good_id}/spec.json", host=f"127.0.0.1:{srv.port}")
        assert st_spec == 404

        # Symlink escaping resolved plan directory is rejected
        st_esc, _, esc_body = _http_request(
            srv.port, "GET", f"/plans/{escape_id}/PLAN.html", host=f"127.0.0.1:{srv.port}",
        )
        assert st_esc == 403
        assert b"SECRET" not in esc_body


def test_conflicting_plan_mutations_are_serialized(tmp_path: Path) -> None:
    repo = _init_git_repo(tmp_path / "ws" / "repo1")
    plan_dir = _create_plan_dir(repo, "delta-2026-12-01", title="Delta Plan")
    _git(repo, "branch", "plan/delta-2026-12-01")

    with _running_server(
        tmp_path,
        roots=[str(tmp_path / "ws")],
        cache_path=tmp_path / "cache.json",
        config_path=tmp_path / "missing.json",
    ) as srv:
        barrier = threading.Barrier(2)

        def _fire(endpoint: str, payload: dict[str, Any]) -> int:
            barrier.wait(timeout=5)
            st, _, _ = _http_request(
                srv.port, "POST", endpoint,
                host=f"127.0.0.1:{srv.port}", headers=_post_headers(srv), body=json.dumps(payload),
            )
            return st

        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            f1 = pool.submit(_fire, "/api/close", {"plan_dir": str(plan_dir), "reason": "close wins"})
            f2 = pool.submit(
                _fire, "/api/supersede",
                {"plan_dir": str(plan_dir), "replaced_by": "delta-v2", "reason": "supersede wins"},
            )
            statuses = sorted([f1.result(timeout=15), f2.result(timeout=15)])

        assert statuses == [200, 409]
        markers = [p.name for p in (plan_dir / "CLOSEOUT.md", plan_dir / "SUPERSEDED.md") if p.exists()]
        assert len(markers) == 1


def test_reconcile_http_publishes_updated_state(tmp_path: Path) -> None:
    repo = _init_git_repo(tmp_path / "ws" / "repo1")
    plan_dir = _create_plan_dir(repo, "eps-2026-12-01", title="Epsilon Plan")
    _git(repo, "checkout", "-b", "plan/eps-2026-12-01")
    (repo / "feature.py").write_text("x = 1\n", encoding="utf-8")
    _git(repo, "add", "feature.py")
    _git(repo, "commit", "-m", "feat")
    _git(repo, "checkout", "main")

    with _running_server(
        tmp_path,
        roots=[str(tmp_path / "ws")],
        cache_path=tmp_path / "cache.json",
        config_path=tmp_path / "missing.json",
    ) as srv:
        st0, _, html0 = _http_request(srv.port, "GET", "/", host=f"127.0.0.1:{srv.port}")
        assert st0 == 200
        assert b"unmerged parked" in html0

        # Merge plan branch into main BEFORE POST /api/reconcile
        _git(repo, "merge", "--ff-only", "plan/eps-2026-12-01")
        before_files = {p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in plan_dir.iterdir() if p.is_file()}

        st_rec, _, rec_raw = _http_request(
            srv.port, "POST", "/api/reconcile",
            host=f"127.0.0.1:{srv.port}", headers=_post_headers(srv), body="{}",
        )
        assert st_rec == 200
        rec_data = json.loads(rec_raw)["reconciliations"][os.path.realpath(plan_dir)]
        assert rec_data["classification"] == "merged_zombie"
        assert rec_data["integrated"] is True

        # Plan files remained completely unchanged during reconcile
        after_files = {p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in plan_dir.iterdir() if p.is_file()}
        assert after_files == before_files

        # Next GET / renders updated merged_zombie classification
        st1, _, html1 = _http_request(srv.port, "GET", "/", host=f"127.0.0.1:{srv.port}")
        assert st1 == 200
        assert b"merged zombie" in html1
        assert b"unmerged parked" not in html1


def test_supersede_http_publishes_updated_state(tmp_path: Path) -> None:
    repo = _init_git_repo(tmp_path / "ws" / "repo1")
    plan_dir = _create_plan_dir(repo, "zeta-2026-12-01", title="Zeta Plan")
    _git(repo, "branch", "plan/zeta-2026-12-01")

    with _running_server(
        tmp_path,
        roots=[str(tmp_path / "ws")],
        cache_path=tmp_path / "cache.json",
        config_path=tmp_path / "missing.json",
    ) as srv:
        st, _, raw = _http_request(
            srv.port, "POST", "/api/supersede",
            host=f"127.0.0.1:{srv.port}",
            headers=_post_headers(srv),
            body=json.dumps({
                "plan_dir": str(plan_dir),
                "replaced_by": "zeta-v2-2026-12-02",
                "reason": "Consolidated into v2 architecture",
            }),
        )
        assert st == 200
        body = json.loads(raw)
        assert body["ok"] is True
        assert body["action"]["replaced_by"] == "zeta-v2-2026-12-02"

        marker = plan_dir / "SUPERSEDED.md"
        assert marker.is_file()
        marker_text = marker.read_text(encoding="utf-8")
        assert "zeta-v2-2026-12-02" in marker_text
        assert "Consolidated into v2 architecture" in marker_text

        st_get, _, html_bytes = _http_request(srv.port, "GET", "/", host=f"127.0.0.1:{srv.port}")
        assert st_get == 200
        html_text = html_bytes.decode("utf-8")
        assert re.search(r"Closed plans \(1\)", html_text)
        assert "SUPERSEDED.md" in html_text


def test_cache_publication_across_server_processes(tmp_path: Path) -> None:
    repo = _init_git_repo(tmp_path / "ws" / "repo1")
    plan_dir = _create_plan_dir(repo, "eta-2026-12-01", title="Eta Plan", session_status="TODO", with_worktree_claim=False)
    cache_path = tmp_path / "shared-cache.json"
    cfg_path = tmp_path / "missing-config.json"
    lock_held_file = tmp_path / "lock-held.flag"
    release_file = tmp_path / "release-lock.flag"
    _assert_under_tmp(tmp_path, repo, plan_dir, cache_path, cfg_path, lock_held_file, release_file)

    holder_script = "\n".join([
        "import sys, time",
        "from pathlib import Path",
        "from scripts.plan_board._io_cache import cache_lock, load_cache_entries, save_cache_entries",
        "cp, held, rel = Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3])",
        "with cache_lock(cp):",
        "    stale_entries, _ = load_cache_entries(cp)",
        "    assert stale_entries, 'expected initial cache entries'",
        "    held.write_text('LOCK_HELD', encoding='utf-8')",
        "    deadline = time.monotonic() + 15.0",
        "    while not rel.exists() and time.monotonic() < deadline:",
        "        time.sleep(0.02)",
        "    assert rel.exists(), 'timed out waiting for RELEASE signal'",
        "    save_cache_entries(cp, stale_entries)",
        "print('RELEASED')",
    ])
    env = {**os.environ, "PYTHONPATH": str(_REPO_ROOT)}

    with _running_server(
        tmp_path,
        roots=[str(tmp_path / "ws")],
        cache_path=cache_path,
        config_path=cfg_path,
    ) as srv:
        initial_cache = json.loads(cache_path.read_text(encoding="utf-8"))
        assert initial_cache["entries"][os.path.realpath(plan_dir)]["record"]["lifecycle_state"] == "unhardened"

        proc = subprocess.Popen(
            [sys.executable, "-c", holder_script, str(cache_path), str(lock_held_file), str(release_file)],
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        try:
            deadline = time.monotonic() + 10.0
            while not lock_held_file.exists() and time.monotonic() < deadline:
                assert proc.poll() is None, f"holder exited early: {proc.communicate()[1]}"
                time.sleep(0.02)
            assert lock_held_file.exists(), "child process did not acquire cache_lock in time"

            with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
                req_future = pool.submit(
                    _http_request,
                    srv.port,
                    "POST",
                    "/api/close",
                    host=f"127.0.0.1:{srv.port}",
                    headers=_post_headers(srv),
                    body=json.dumps({"plan_dir": str(plan_dir), "reason": "cross-process lock test", "force": True}),
                )

                # While child still holds cache_lock, server POST /api/close MUST remain blocked.
                done, _ = concurrent.futures.wait([req_future], timeout=0.4)
                assert not done, "POST /api/close completed while child process still held cache_lock"

                # Release child so it writes its stale 'unhardened' snapshot before unlocking.
                release_file.write_text("RELEASE", encoding="utf-8")
                out, err = proc.communicate(timeout=15)
                assert proc.returncode == 0, err
                assert "RELEASED" in out

                st_close, _, raw_close = req_future.result(timeout=15)
                assert st_close == 200, raw_close
        finally:
            if not release_file.exists():
                release_file.write_text("RELEASE", encoding="utf-8")
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=5)

        cache_data = json.loads(cache_path.read_text(encoding="utf-8"))
        entry = cache_data["entries"][os.path.realpath(plan_dir)]
        assert entry["record"]["lifecycle_state"] == "closed"
        assert entry["record"]["close_reason"] == "primary:CLOSEOUT.md"

        st_get, _, html_bytes = _http_request(srv.port, "GET", "/", host=f"127.0.0.1:{srv.port}")
        assert st_get == 200
        html_text = html_bytes.decode("utf-8")
        assert re.search(r"Closed plans \(1\)", html_text)
        assert "CLOSEOUT.md" in html_text


def test_static_closeout_card_emits_executable_cli_close_command(tmp_path: Path) -> None:
    import html as html_mod
    import shlex
    from scripts.plan_board import cli as pb_cli

    plan_dir = str(tmp_path / "repo" / "_plans" / "done-plan")
    plan = PlanRecord(
        slug="done-plan",
        plan_dir=plan_dir,
        canonical_primary_repo_root=str(tmp_path / "repo"),
        repo_id="repo",
        lifecycle_state=LifecycleState.NEEDS_CLOSEOUT,
        title="Done Plan",
        total_sessions=1,
        done_sessions=1,
    )
    snap = BoardSnapshot(
        generated_at="2026-12-01T00:00:00Z",
        repos=[RepoInfo(str(tmp_path / "repo"), "repo")],
        plans=[plan],
    )
    sched = ScheduleResult(snapshot=snap, closeout=[f"{plan.canonical_primary_repo_root}::{plan.slug}"])
    rendered = render_board_html(sched, mode="static", roots=[str(tmp_path)])
    m = re.search(r'data-copy-cmd="([^"]+)"[^>]*>Copy CLI close</button>', rendered)
    assert m is not None, "Copy CLI close button not found"
    cmd_str = html_mod.unescape(m.group(1))
    tokens = shlex.split(cmd_str)
    assert os.path.isabs(tokens[0]) and tokens[0].endswith("/plan-board")
    assert tokens[1] == "close"
    assert "--note" in tokens
    assert "--reason" not in tokens
    assert "--roots" in tokens
    parsed = pb_cli.build_parser().parse_args(tokens[1:])
    assert parsed.command == "close"
    assert parsed.target == plan_dir
    assert parsed.note == "Closing completed plan"
    assert parsed.roots == [os.path.realpath(tmp_path)]

    # Verify the emitted launcher actually runs from '/' with PYTHONPATH unset
    clean_env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
    proc = subprocess.run(
        [tokens[0], "close", "--help"],
        cwd="/",
        capture_output=True,
        text=True,
        check=False,
        env=clean_env,
        timeout=15,
    )
    assert proc.returncode == 0, f"launcher failed from /: {proc.stderr}\n{proc.stdout}"


def test_post_rejects_nan_and_infinity_json_constants(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.plan_board import serve as pb_serve

    repo = tmp_path / "repo"
    plan_dir = repo / "_plans" / "demo"
    plan_dir.mkdir(parents=True)
    (plan_dir / "manifest.json").write_text(json.dumps({"slug": "demo", "sessions": [{"id": "s01"}]}), encoding="utf-8")
    (plan_dir / "PLAN.html").write_text('<article class="session" data-session="s01" data-status="DONE"></article>', encoding="utf-8")
    called: list[str] = []

    def _boom(*args: Any, **kwargs: Any) -> Any:
        called.append("called")
        raise AssertionError("dispatcher should not run on invalid JSON constant")

    monkeypatch.setattr(pb_serve, "close_plan", _boom)
    with _running_server(
        tmp_path,
        roots=[str(tmp_path)],
        cache_path=tmp_path / "cache.json",
        config_path=tmp_path / "config.json",
    ) as srv:
        for bad_body in (
            json.dumps({"plan_dir": str(plan_dir), "reason": "ok"})[:-1] + ', "bad": NaN}',
            json.dumps({"plan_dir": str(plan_dir), "reason": "ok"})[:-1] + ', "bad": Infinity}',
            json.dumps({"plan_dir": str(plan_dir), "reason": "ok"})[:-1] + ', "bad": -Infinity}',
        ):
            status, _, raw = _http_request(
                srv.port,
                "POST",
                "/api/close",
                host=f"127.0.0.1:{srv.port}",
                headers=_post_headers(srv),
                body=bad_body,
            )
            assert status == 400, f"expected 400 for {bad_body}, got {status}: {raw!r}"
            assert json.loads(raw.decode("utf-8"))["error"] == "invalid JSON payload"
    assert called == []
