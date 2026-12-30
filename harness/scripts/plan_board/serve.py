"""Local-only 127.0.0.1 CSRF-protected HTTP server for Plan Board."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
import hashlib
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import secrets
from typing import Any
from urllib.parse import urlsplit

from ._io_cache import CacheLockToken, cache_lock
from .actions import SafetyRefusalError, close_plan, supersede_plan
from .collect import DEFAULT_CACHE_PATH, collect_board
from .discover import discover_workspace
from .model import BoardSnapshot
from .reconcile import ReconcileResult, reconcile_board
from .render import render_board_html, write_board_html
from .waves import ScheduleResult, compute_schedule

_PLAN_HTML_ROUTE_RE = re.compile(r"^/plans/([0-9a-f]{24})/PLAN\.html$")
_MAX_BODY_BYTES = 262_144
_ALLOWED_FETCH_SITES = frozenset({"same-origin", "none"})


@dataclass
class _BoardState:
    snapshot: BoardSnapshot
    schedule: ScheduleResult
    reconciliations: dict[str, ReconcileResult] = field(default_factory=dict)
    plan_link_ids: dict[str, str] = field(default_factory=dict)


def _validate_bind_host(host: str) -> None:
    if host != "127.0.0.1":
        raise ValueError(f"PlanBoardServer refuses non-loopback bind host {host!r}; only '127.0.0.1' is permitted")


def _parse_closeout_payload(
    body: Any,
    *,
    require_replaced_by: bool,
) -> tuple[dict[str, Any] | None, str | None]:
    if not isinstance(body, Mapping):
        return None, "request body must be a JSON object"
    plan_dir = body.get("plan_dir")
    if not isinstance(plan_dir, str) or not plan_dir.strip():
        return None, "plan_dir must be a non-empty string"
    reason = body.get("reason")
    if not isinstance(reason, str) or not reason.strip():
        return None, "reason must be a non-empty string"
    if "force" not in body:
        force = False
    else:
        raw_force = body["force"]
        if not isinstance(raw_force, bool):
            return None, "force must be a strict JSON boolean"
        force = raw_force
    out: dict[str, Any] = {"plan_dir": plan_dir.strip(), "reason": reason.strip(), "force": force}
    if require_replaced_by:
        replaced_by = body.get("replaced_by")
        if not isinstance(replaced_by, str) or not replaced_by.strip():
            return None, "replaced_by must be a non-empty string"
        out["replaced_by"] = replaced_by.strip()
    return out, None


class PlanBoardServer(ThreadingHTTPServer):
    """Loopback-only ThreadingHTTPServer with shared cache-lock serialization."""

    allow_reuse_address = True
    daemon_threads = True

    def __init__(
        self,
        server_address: tuple[str, int],
        *,
        roots: Sequence[str] | None = None,
        config_path: Path | None = None,
        cache_path: Path | None = None,
        static_html_path: Path | None = None,
    ) -> None:
        _validate_bind_host(server_address[0])
        self.roots: list[str] | None = list(roots) if roots is not None else None
        self.config_path = config_path
        self.cache_path = DEFAULT_CACHE_PATH if cache_path is None else Path(cache_path).expanduser()
        self.static_html_path = Path(static_html_path).expanduser() if static_html_path is not None else None
        self.csrf_token: str = secrets.token_urlsafe(32)
        self._link_secret: bytes = secrets.token_bytes(32)
        self._state: _BoardState | None = None
        super().__init__(server_address, _PlanBoardRequestHandler)
        self.rebuild_state(bypass_reconcile_cache=False)

    @property
    def port(self) -> int:
        return int(self.server_address[1])

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def opaque_id_for(self, plan_dir: str) -> str:
        canonical = os.path.realpath(plan_dir)
        return hmac.new(self._link_secret, canonical.encode("utf-8"), hashlib.sha256).hexdigest()[:24]

    def allowed_hosts(self) -> frozenset[str]:
        return frozenset({f"127.0.0.1:{self.port}", f"localhost:{self.port}"})

    def allowed_origins(self) -> frozenset[str]:
        return frozenset({f"http://127.0.0.1:{self.port}", f"http://localhost:{self.port}"})

    def _build_state_locked(self, held_lock: CacheLockToken, *, bypass_reconcile_cache: bool) -> _BoardState:
        snap = collect_board(
            roots=self.roots, config_path=self.config_path, cache_path=self.cache_path, held_lock=held_lock,
        )
        schedule = compute_schedule(snap, config_path=self.config_path)
        recs = reconcile_board(schedule.snapshot, cache_path=self.cache_path, bypass_cache=bypass_reconcile_cache)
        link_ids = {p.plan_dir: self.opaque_id_for(p.plan_dir) for p in schedule.snapshot.plans}
        state = _BoardState(snapshot=schedule.snapshot, schedule=schedule, reconciliations=recs, plan_link_ids=link_ids)
        self._state = state
        if self.static_html_path is not None:
            static_html = render_board_html(
                schedule, reconciliations=recs, mode="static", csrf_token=None, config_path=self.config_path, roots=self.roots,
            )
            write_board_html(self.static_html_path, static_html)
        return state

    def rebuild_state(self, *, bypass_reconcile_cache: bool = False) -> _BoardState:
        with cache_lock(self.cache_path) as held_lock:
            return self._build_state_locked(held_lock, bypass_reconcile_cache=bypass_reconcile_cache)

    def render_http_html(self) -> str:
        with cache_lock(self.cache_path) as held_lock:
            state = self._state
            if state is None:
                state = self._build_state_locked(held_lock, bypass_reconcile_cache=False)
            return render_board_html(
                state.schedule,
                reconciliations=state.reconciliations,
                mode="http",
                csrf_token=self.csrf_token,
                plan_link_ids=state.plan_link_ids,
                config_path=self.config_path,
                roots=self.roots,
            )

    def resolve_live_plan_dir(self, opaque_id: str) -> str | None:
        _, groups, _ = discover_workspace(roots=self.roots, config_path=self.config_path)
        for group in groups:
            for copy in group.copies:
                if hmac.compare_digest(self.opaque_id_for(copy.plan_dir), opaque_id):
                    return copy.plan_dir
        return None

    def is_live_discovered_plan_dir(self, raw_plan_dir: str) -> tuple[bool, str | None]:
        raw_path = Path(os.path.expanduser(raw_plan_dir))
        if ".." in raw_path.parts or not raw_path.is_dir():
            return False, None
        canonical = os.path.realpath(raw_path)
        _, groups, _ = discover_workspace(roots=self.roots, config_path=self.config_path)
        for group in groups:
            for copy in group.copies:
                if copy.plan_dir == canonical:
                    return True, canonical
        return False, None

    def run_mutation(self, action: str, parsed: Mapping[str, Any]) -> tuple[int, dict[str, Any]]:
        with cache_lock(self.cache_path) as held_lock:
            found, canonical = self.is_live_discovered_plan_dir(str(parsed["plan_dir"]))
            if not found or canonical is None:
                return 403, {"error": "plan_dir is not in the live discovered plan set"}
            try:
                if action == "close":
                    res = close_plan(
                        canonical,
                        str(parsed["reason"]),
                        force=bool(parsed["force"]),
                        roots=self.roots,
                        config_path=self.config_path,
                        cache_path=self.cache_path,
                    )
                else:
                    res = supersede_plan(
                        canonical,
                        str(parsed["replaced_by"]),
                        str(parsed["reason"]),
                        force=bool(parsed["force"]),
                        roots=self.roots,
                        config_path=self.config_path,
                        cache_path=self.cache_path,
                    )
            except SafetyRefusalError as exc:
                requires_force = exc.reconcile is not None and not exc.reconcile.integrated
                payload: dict[str, Any] = {
                    "error": str(exc),
                    "reasons": list(exc.reasons),
                    "requires_force": requires_force,
                }
                if exc.reconcile is not None:
                    payload["reconcile"] = exc.reconcile.to_dict()
                return 409, payload

            state = self._build_state_locked(held_lock, bypass_reconcile_cache=False)
            return 200, {
                "ok": True,
                "action": res.to_dict(),
                "generated_at": state.snapshot.generated_at,
                "plan_count": len(state.snapshot.plans),
            }


def _reject_json_constant(token: str) -> Any:
    raise ValueError(f"non-standard JSON constant: {token}")


class _PlanBoardRequestHandler(BaseHTTPRequestHandler):
    @property
    def _srv(self) -> PlanBoardServer:
        assert isinstance(self.server, PlanBoardServer)
        return self.server

    def log_message(self, format: str, *args: object) -> None:
        return

    def _send_bytes(
        self,
        status: int,
        body: bytes,
        content_type: str,
        *,
        extra_headers: Mapping[str, str] | None = None,
    ) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cache-Control", "no-store")
        for key, val in (extra_headers or {}).items():
            self.send_header(key, val)
        self.end_headers()
        self.wfile.write(body)

    def _send_json(self, status: int, payload: Mapping[str, Any]) -> None:
        raw = json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")
        self._send_bytes(status, raw, "application/json; charset=utf-8")

    def _check_host(self) -> bool:
        raw_host = (self.headers.get("Host") or "").strip().lower()
        if raw_host not in self._srv.allowed_hosts():
            self._send_json(403, {"error": "forbidden: invalid Host header"})
            return False
        return True

    def _check_post_security(self) -> bool:
        if not self._check_host():
            return False
        raw_origin = (self.headers.get("Origin") or "").strip().lower()
        if raw_origin not in self._srv.allowed_origins():
            self._send_json(403, {"error": "forbidden: missing or invalid Origin header"})
            return False
        raw_fetch_site = self.headers.get("Sec-Fetch-Site")
        if raw_fetch_site is not None and raw_fetch_site.strip().lower() not in _ALLOWED_FETCH_SITES:
            self._send_json(403, {"error": "forbidden: disallowed Sec-Fetch-Site"})
            return False
        token = self.headers.get("X-Plan-Board-Token") or ""
        if not token or not hmac.compare_digest(
            token.encode("utf-8", "surrogateescape"),
            self._srv.csrf_token.encode("utf-8"),
        ):
            self._send_json(403, {"error": "forbidden: missing or invalid CSRF token"})
            return False
        return True

    def _read_json_body(self, *, allow_empty: bool) -> tuple[Any, str | None]:
        raw_len = self.headers.get("Content-Length")
        try:
            length = int(raw_len) if raw_len is not None else 0
        except ValueError:
            return None, "invalid Content-Length header"
        if length < 0 or length > _MAX_BODY_BYTES:
            return None, "request body too large or invalid"
        if length == 0:
            return ({}, None) if allow_empty else (None, "request body must be a JSON object")
        raw = self.rfile.read(length)
        try:
            return json.loads(raw.decode("utf-8"), parse_constant=_reject_json_constant), None
        except (UnicodeDecodeError, ValueError):
            return None, "invalid JSON payload"

    def _serve_plan_html(self, opaque_id: str) -> None:
        plan_dir = self._srv.resolve_live_plan_dir(opaque_id)
        if plan_dir is None:
            self._send_json(404, {"error": "unknown plan id"})
            return
        plan_root = os.path.realpath(plan_dir)
        candidate = Path(plan_root) / "PLAN.html"
        if not candidate.exists() or not candidate.is_file():
            self._send_json(404, {"error": "PLAN.html not found"})
            return
        real_target = os.path.realpath(candidate)
        if os.path.commonpath([plan_root, real_target]) != plan_root or real_target == plan_root:
            self._send_json(403, {"error": "forbidden: PLAN.html resolves outside plan directory"})
            return
        data = Path(real_target).read_bytes()
        self._send_bytes(
            200,
            data,
            "text/html; charset=utf-8",
            extra_headers={"Content-Security-Policy": "sandbox allow-scripts"},
        )

    def do_GET(self) -> None:
        if not self._check_host():
            return
        path = urlsplit(self.path).path
        if path in ("/", "/index.html"):
            html_bytes = self._srv.render_http_html().encode("utf-8")
            self._send_bytes(
                200,
                html_bytes,
                "text/html; charset=utf-8",
                extra_headers={"Content-Security-Policy": "frame-ancestors 'none'"},
            )
            return
        match = _PLAN_HTML_ROUTE_RE.match(path)
        if match:
            self._serve_plan_html(match.group(1))
            return
        self._send_json(404, {"error": "not found"})

    def do_POST(self) -> None:
        if not self._check_post_security():
            return
        path = urlsplit(self.path).path
        if path == "/api/refresh":
            state = self._srv.rebuild_state(bypass_reconcile_cache=False)
            self._send_json(200, {"ok": True, "generated_at": state.snapshot.generated_at, "plan_count": len(state.snapshot.plans)})
            return
        if path == "/api/reconcile":
            state = self._srv.rebuild_state(bypass_reconcile_cache=True)
            self._send_json(
                200,
                {
                    "ok": True,
                    "generated_at": state.snapshot.generated_at,
                    "reconciliations": {k: v.to_dict() for k, v in state.reconciliations.items()},
                },
            )
            return
        if path in ("/api/close", "/api/supersede"):
            body, err = self._read_json_body(allow_empty=False)
            if err is not None:
                self._send_json(400, {"error": err})
                return
            action = "close" if path == "/api/close" else "supersede"
            parsed, p_err = _parse_closeout_payload(body, require_replaced_by=(action == "supersede"))
            if p_err is not None or parsed is None:
                self._send_json(400, {"error": p_err or "invalid request"})
                return
            status, payload = self._srv.run_mutation(action, parsed)
            self._send_json(status, payload)
            return
        self._send_json(404, {"error": "not found"})


def create_server(
    host: str = "127.0.0.1",
    port: int = 0,
    *,
    roots: Sequence[str] | None = None,
    config_path: Path | None = None,
    cache_path: Path | None = None,
    static_html_path: Path | None = None,
) -> PlanBoardServer:
    """Create a loopback-only PlanBoardServer (refuses any host other than 127.0.0.1)."""
    _validate_bind_host(host)
    return PlanBoardServer(
        (host, port),
        roots=roots,
        config_path=config_path,
        cache_path=cache_path,
        static_html_path=static_html_path,
    )
