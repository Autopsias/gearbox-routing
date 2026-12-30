"""Command-line entry point for Plan Board (SURF-03)."""

from __future__ import annotations

import os
import sys

TYPE_CHECKING = False
if TYPE_CHECKING:
    import argparse
    from collections.abc import Sequence
    from pathlib import Path
    from typing import Any

    from .actions import ActionResult, SafetyRefusalError
    from .discover import PlanGroup
    from .model import BoardSnapshot, PlanRecord
    from .reconcile import ReconcileResult
    from .waves import ScheduleResult

_DEFAULT_HTML_STR = os.path.expanduser("~/.gearbox-state/plan-board/index.html")
_DEFAULT_CACHE_STR = os.path.expanduser("~/.gearbox-state/plan-board/cache.json")
_DEFAULT_CONFIG_STR = os.path.expanduser("~/.gearbox-state/plan-board/config.json")


def _ensure_package() -> None:
    if not globals().get("__package__"):
        repo_root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        if repo_root not in sys.path:
            sys.path.insert(0, repo_root)
        globals()["__package__"] = "scripts.plan_board"


def __getattr__(name: str) -> Any:
    _ensure_package()
    if name == "DEFAULT_HTML_PATH":
        from pathlib import Path

        val = Path(_DEFAULT_HTML_STR)
        globals()[name] = val
        return val
    if name in ("DEFAULT_CACHE_PATH", "collect_board"):
        from . import collect as _collect

        val = getattr(_collect, name)
        globals()[name] = val
        return val
    if name in ("PlanRecord", "to_deterministic_json"):
        from . import model as _model

        val = getattr(_model, name)
        globals()[name] = val
        return val
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def _load_fast_status_module() -> Any:
    if "scripts.plan_board" in sys.modules:
        _ensure_package()
        from . import _fast_status

        return _fast_status
    pkg_dir = os.path.dirname(os.path.abspath(__file__))
    if pkg_dir not in sys.path:
        sys.path.insert(0, pkg_dir)
    return __import__("_fast_status")


def _try_cli_fast_status(argv: Sequence[str] | None) -> bool:
    tokens = sys.argv[1:] if argv is None else argv
    if "status" not in tokens or "--json" not in tokens:
        return False
    return bool(_load_fast_status_module().try_cli_fast_status(tokens, _DEFAULT_CACHE_STR, _DEFAULT_CONFIG_STR))


class _EffectiveCachePath:
    def __init__(self, cache_path: str | None, no_cache: bool) -> None:
        self._cache_path = cache_path
        self._no_cache = no_cache
        self._tmp: Any = None

    def __enter__(self) -> Path:
        from pathlib import Path

        if self._no_cache:
            import tempfile

            self._tmp = tempfile.TemporaryDirectory(prefix="plan-board-nocache-")
            return Path(self._tmp.__enter__()) / "cache.json"
        if self._cache_path is not None:
            return Path(self._cache_path).expanduser()
        _ensure_package()
        from .collect import DEFAULT_CACHE_PATH

        return DEFAULT_CACHE_PATH

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        if self._tmp is not None:
            self._tmp.__exit__(exc_type, exc, tb)


def _add_global_flags(parser: argparse.ArgumentParser) -> None:
    import argparse

    parser.add_argument(
        "--roots", action="append", default=argparse.SUPPRESS, metavar="DIR",
        help="Workspace root to scan (repeatable; defaults to configured roots)",
    )
    parser.add_argument(
        "--cache-path", default=argparse.SUPPRESS, metavar="PATH",
        help="Override cache JSON path (default: ~/.gearbox-state/plan-board/cache.json)",
    )
    parser.add_argument(
        "--no-cache", action="store_true", default=argparse.SUPPRESS,
        help="Bypass persistent cache and collect/reconcile fresh",
    )


def build_parser() -> argparse.ArgumentParser:
    """Build the Plan Board argparse CLI parser."""
    import argparse

    shared = argparse.ArgumentParser(add_help=False)
    _add_global_flags(shared)

    parser = argparse.ArgumentParser(
        prog="plan-board",
        description="Cross-repo meta-planner CLI and local dashboard.",
        parents=[shared],
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_status = sub.add_parser("status", parents=[shared], help="Print terminal wave summary or JSON snapshot")
    p_status.add_argument("--json", action="store_true", help="Emit deterministic BoardSnapshot JSON")

    p_render = sub.add_parser("render", parents=[shared], help="Render static HTML dashboard")
    p_render.add_argument("--output", default=_DEFAULT_HTML_STR, metavar="PATH", help="Output HTML file path (default: ~/.gearbox-state/plan-board/index.html)")

    p_open = sub.add_parser("open", parents=[shared], help="Render static HTML dashboard and open it")
    p_open.add_argument("--output", default=_DEFAULT_HTML_STR, metavar="PATH", help="Output HTML file path (default: ~/.gearbox-state/plan-board/index.html)")

    p_serve = sub.add_parser("serve", parents=[shared], help="Serve local 127.0.0.1 interactive dashboard")
    p_serve.add_argument("--port", type=int, default=0, help="Loopback port (default: 0 = ephemeral free port)")
    p_serve.add_argument("--open", action="store_true", help="Open bound URL in default browser")
    p_serve.add_argument("--output", default=_DEFAULT_HTML_STR, metavar="PATH", help="Static HTML mirror updated on refresh/actions")

    p_rec = sub.add_parser("reconcile", parents=[shared], help="Fresh Git ancestry audit of NEEDS_CLOSEOUT plans")
    p_rec.add_argument("--json", action="store_true", help="Emit deterministic JSON reconciliation results")

    p_close = sub.add_parser("close", parents=[shared], help="Publish CLOSEOUT.md after fresh Git verification")
    p_close.add_argument("target", metavar="SLUG_OR_PATH", help="Unique plan slug or explicit plan directory path")
    p_close.add_argument("--note", default=None, help="Closeout note written into CLOSEOUT.md")
    p_close.add_argument("--force", action="store_true", help="Override unintegrated/dirty Git safety refusal")

    p_sup = sub.add_parser("supersede", parents=[shared], help="Publish SUPERSEDED.md after fresh Git verification")
    p_sup.add_argument("target", metavar="SLUG_OR_PATH", help="Unique plan slug or explicit plan directory path")
    p_sup.add_argument("--by", required=True, metavar="REF", help="Replacement plan slug, path, or commit/PR ref")
    p_sup.add_argument("--reason", default=None, help="Reason written into SUPERSEDED.md")
    p_sup.add_argument("--force", action="store_true", help="Override unintegrated/dirty Git safety refusal")

    return parser


def _extract_globals(args: argparse.Namespace) -> tuple[list[str] | None, str | None, bool]:
    raw_roots: list[str] | None = getattr(args, "roots", None)
    cache_path: str | None = getattr(args, "cache_path", None)
    no_cache: bool = bool(getattr(args, "no_cache", False))
    return raw_roots, cache_path, no_cache


def _call_collect_board(roots: Sequence[str] | None, cache_path: Path) -> BoardSnapshot:
    fn = globals().get("collect_board")
    if fn is None:
        _ensure_package()
        from .collect import collect_board as fn
    return fn(roots=roots, cache_path=cache_path)


def _format_plan_line(plan: PlanRecord, extra: str = "") -> str:
    sess = f"{plan.done_sessions}/{plan.total_sessions}" if plan.total_sessions > 0 else "0/0"
    suffix = f"  [{extra}]" if extra else ""
    return f"  - {plan.repo_id}/{plan.slug} ({plan.priority or 'P2'}, {sess}){suffix}"


def _append_lane(lines: list[str], title: str, items: list[str]) -> None:
    if not items:
        return
    lines.append(f"\n{title}:")
    lines.extend(items)


def _format_status_text(schedule: ScheduleResult) -> str:
    from .waves import plan_key

    snap = schedule.snapshot
    plans_by_key = {plan_key(p): p for p in snap.plans}
    ready_count = sum(len(w.plan_keys) for w in schedule.waves) + len(schedule.blocked)
    lines = [
        f"Plan Board ({snap.generated_at}) — {len(snap.repos)} repos · {len(snap.plans)} plans",
        (
            f"In-Flight: {len(schedule.in_flight)} · Ready: {ready_count} · "
            f"Harden: {len(schedule.harden_unblock)} · Closeout: {len(schedule.closeout)} · "
            f"Closed: {len(schedule.closed)}"
        ),
    ]
    if schedule.scheduling_unsafe:
        lines.append("WARNING: scheduling_unsafe — no execution waves emitted")
    in_flight_lines = [
        _format_plan_line(
            plans_by_key[k],
            ", ".join(f for f, on in (("lock", plans_by_key[k].lock_active), ("halted", plans_by_key[k].halt_set)) if on),
        )
        for k in schedule.in_flight
    ]
    _append_lane(lines, "In-Flight", in_flight_lines)
    for wave in schedule.waves:
        w_lines = [_format_plan_line(plans_by_key[k], "; ".join(wave.blockers.get(k, ()))) for k in wave.plan_keys]
        _append_lane(lines, f"{wave.label} ({len(wave.plan_keys)})", w_lines)
    _append_lane(
        lines,
        f"Blocked Ready ({len(schedule.blocked)})",
        [_format_plan_line(plans_by_key[k], "; ".join(schedule.blocked_reasons.get(k, ()))) for k in schedule.blocked],
    )
    _append_lane(
        lines,
        f"Harden / Unblock ({len(schedule.harden_unblock)})",
        [_format_plan_line(plans_by_key[k], plans_by_key[k].lifecycle_state.value) for k in schedule.harden_unblock],
    )
    _append_lane(lines, f"Needs Closeout ({len(schedule.closeout)})", [_format_plan_line(plans_by_key[k]) for k in schedule.closeout])
    _append_lane(lines, "Diagnostics", [f"  ! {d}" for d in schedule.diagnostics])
    return "\n".join(lines) + "\n"


def _cmd_status(roots: Sequence[str] | None, cache_path: Path, as_json: bool) -> int:
    from .model import to_deterministic_json
    from .waves import compute_schedule

    snap = _call_collect_board(roots, cache_path)
    schedule = compute_schedule(snap)
    if as_json:
        sys.stdout.write(to_deterministic_json(schedule.snapshot))
    else:
        sys.stdout.write(_format_status_text(schedule))
    return 0


def _render_to_file(roots: Sequence[str] | None, cache_path: Path, output: str, *, no_cache: bool) -> Path:
    from pathlib import Path

    from .reconcile import reconcile_board
    from .render import render_board_html, write_board_html
    from .waves import compute_schedule

    snap = _call_collect_board(roots, cache_path)
    schedule = compute_schedule(snap)
    recs = reconcile_board(schedule.snapshot, cache_path=cache_path, bypass_cache=no_cache)
    html_text = render_board_html(schedule, reconciliations=recs, mode="static", roots=roots)
    dest = Path(output).expanduser()
    write_board_html(dest, html_text)
    return dest


def _cmd_render(roots: Sequence[str] | None, cache_path: Path, output: str, *, no_cache: bool) -> int:
    dest = _render_to_file(roots, cache_path, output, no_cache=no_cache)
    print(str(dest))
    return 0


def _cmd_open(roots: Sequence[str] | None, cache_path: Path, output: str, *, no_cache: bool) -> int:
    import subprocess

    dest = _render_to_file(roots, cache_path, output, no_cache=no_cache)
    proc = subprocess.run(["open", str(dest)], capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        err = proc.stderr.strip() or f"exit {proc.returncode}"
        print(f"plan-board open: failed to open {dest}: {err}", file=sys.stderr)
        return 1
    print(str(dest))
    return 0


def _cmd_serve(roots: Sequence[str] | None, cache_path: Path, *, port: int, open_browser: bool, output: str) -> int:
    from pathlib import Path
    import webbrowser

    from .serve import create_server

    srv = create_server("127.0.0.1", port, roots=roots, cache_path=cache_path, static_html_path=Path(output).expanduser())
    url = f"{srv.base_url}/"
    print(f"plan-board serve: {url}", flush=True)
    if open_browser:
        webbrowser.open(url)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
    return 0


def _format_reconcile_text(recs: dict[str, ReconcileResult]) -> str:
    if not recs:
        return "No NEEDS_CLOSEOUT plans to reconcile.\n"
    lines: list[str] = []
    for plan_dir in sorted(recs):
        r = recs[plan_dir]
        base = r.base_ref or "unresolved"
        lines.append(f"{r.classification:16s}  integrated={'yes' if r.integrated else 'no ':3s}  base={base}  {plan_dir}")
        for dw in r.dirty_worktrees:
            lines.append(f"  dirty: {dw}")
        for reason in r.reasons:
            lines.append(f"  reason: {reason}")
    return "\n".join(lines) + "\n"


def _cmd_reconcile(roots: Sequence[str] | None, cache_path: Path, as_json: bool) -> int:
    from .model import to_deterministic_json
    from .reconcile import reconcile_board

    snap = _call_collect_board(roots, cache_path)
    recs = reconcile_board(snap, cache_path=cache_path, bypass_cache=True)
    if as_json:
        payload: dict[str, Any] = {k: recs[k].to_dict() for k in sorted(recs)}
        sys.stdout.write(to_deterministic_json(payload))
    else:
        sys.stdout.write(_format_reconcile_text(recs))
    return 0


def _canonical_group_path(group: PlanGroup) -> str:
    return group.primary_plan_dir or group.copies[0].plan_dir


def _is_explicit_path(target: str) -> bool:
    if "/" in target or "\\" in target or target.startswith(("~", ".")):
        return True
    return os.path.isdir(target)


def _resolve_mutation_target(target: str, *, roots: Sequence[str] | None) -> tuple[str | None, str | None]:
    from .discover import discover_workspace

    raw = target.strip()
    if not raw:
        return None, "plan slug or path must be non-empty"
    if _is_explicit_path(raw):
        return raw, None
    _, groups, _ = discover_workspace(roots=roots)
    matches = [g for g in groups if g.slug == raw]
    if not matches:
        return None, f"no discovered plan matches slug '{raw}'; pass an explicit plan path"
    if len(matches) > 1:
        candidates = sorted(_canonical_group_path(g) for g in matches)
        lines = [
            f"ambiguous slug '{raw}' matches {len(candidates)} discovered plans; pass an explicit path:",
            *(f"  - {c}" for c in candidates),
        ]
        return None, "\n".join(lines)
    return _canonical_group_path(matches[0]), None


def _print_action_result(res: ActionResult) -> None:
    status = "already recorded (idempotent)" if res.idempotent else "written"
    print(f"{res.action}: {res.marker_path} ({status})")
    if res.replaced_by:
        print(f"replaced_by: {res.replaced_by}")
    if res.marker_untracked_note:
        print(res.marker_untracked_note)
    for cmd in res.cleanup_commands:
        print(f"cleanup: {cmd}")


def _print_refusal(action: str, exc: SafetyRefusalError) -> None:
    print(f"plan-board {action} refused: {exc}", file=sys.stderr)
    for reason in exc.reasons:
        print(f"  - {reason}", file=sys.stderr)
    if exc.reconcile is not None and not exc.reconcile.integrated:
        print("  hint: pass --force only if you intentionally want to override unintegrated/dirty Git state", file=sys.stderr)


def _cmd_mutate(
    action: str, target: str, *, note: str, replaced_by: str | None, force: bool,
    roots: Sequence[str] | None, cache_path: Path,
) -> int:
    from .actions import SafetyRefusalError, close_plan, supersede_plan

    plan_path, err = _resolve_mutation_target(target, roots=roots)
    if err is not None or plan_path is None:
        print(f"plan-board {action}: {err}", file=sys.stderr)
        return 1
    try:
        if action == "close":
            res = close_plan(plan_path, note, force=force, roots=roots, cache_path=cache_path)
        else:
            assert replaced_by is not None
            res = supersede_plan(plan_path, replaced_by, note, force=force, roots=roots, cache_path=cache_path)
    except SafetyRefusalError as exc:
        _print_refusal(action, exc)
        return 1
    _print_action_result(res)
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entry point returning process exit code."""
    if _try_cli_fast_status(argv):
        return 0
    _ensure_package()
    parser = build_parser()
    args = parser.parse_args(argv)
    roots, raw_cache, no_cache = _extract_globals(args)
    cmd = args.command
    with _EffectiveCachePath(raw_cache, no_cache) as eff_cache:
        if cmd == "status":
            return _cmd_status(roots, eff_cache, bool(args.json))
        if cmd == "render":
            return _cmd_render(roots, eff_cache, str(args.output), no_cache=no_cache)
        if cmd == "open":
            return _cmd_open(roots, eff_cache, str(args.output), no_cache=no_cache)
        if cmd == "serve":
            return _cmd_serve(roots, eff_cache, port=int(args.port), open_browser=bool(args.open), output=str(args.output))
        if cmd == "reconcile":
            return _cmd_reconcile(roots, eff_cache, bool(args.json))
        if cmd == "close":
            note = "Closed via plan-board CLI" if args.note is None else str(args.note)
            return _cmd_mutate("close", str(args.target), note=note, replaced_by=None, force=bool(args.force), roots=roots, cache_path=eff_cache)
        if cmd == "supersede":
            reason = f"Superseded by {args.by}" if args.reason is None else str(args.reason)
            return _cmd_mutate("supersede", str(args.target), note=reason, replaced_by=str(args.by), force=bool(args.force), roots=roots, cache_path=eff_cache)
    parser.error(f"unknown command: {cmd}")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
