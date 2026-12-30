"""Deterministic light/dark HTML wave-card dashboard renderer for Plan Board."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
import html
import os
from pathlib import Path
import re
import shlex
import tempfile
from typing import Literal

from ._render_css import BOARD_CSS, DIALOGS_HTML
from ._render_js import BOARD_JS
from .model import BoardSnapshot, LifecycleState, PlanRecord, WaveGroup
from .reconcile import ReconcileResult
from .waves import ScheduleResult, compute_schedule, plan_key

_OPAQUE_ID_RE = re.compile(r"^[0-9a-zA-Z_-]{8,128}$")
_PLAN_BOARD_LAUNCHER = str((Path(__file__).resolve().parents[1] / "plan-board").resolve())
_CLOSEOUT_GROUPS: tuple[tuple[str, str, str], ...] = (
    ("merged_zombie", "Merged zombies — integrated into base", "tone-ready"),
    ("unmerged_parked", "Unmerged / parked — active or dirty work", "tone-blocked"),
    ("stale_abandoned", "Stale / abandoned — no active branch", "tone-closeout"),
    ("unreconciled", "Pending Git reconciliation", "tone-closeout"),
)


def _esc(value: object) -> str:
    return html.escape(str(value), quote=True)


def build_plan_html_href(
    plan: PlanRecord,
    *,
    mode: str,
    plan_link_ids: Mapping[str, str] | None = None,
) -> str | None:
    """Build an approved-scheme link to a plan's ``PLAN.html``."""
    if mode == "http":
        raw_id = (plan_link_ids or {}).get(plan.plan_dir, "")
        if raw_id and _OPAQUE_ID_RE.match(raw_id):
            return f"/plans/{raw_id}/PLAN.html"
        return None
    try:
        return Path(plan.plan_dir).resolve().joinpath("PLAN.html").as_uri()
    except ValueError:
        return None


def _plan_display_title(plan: PlanRecord) -> str:
    return plan.title.strip() or plan.slug


def _repo_chip_text(plan: PlanRecord) -> str:
    if plan.target_repos and len(plan.target_repos) > 1:
        return " + ".join(plan.target_repos)
    return plan.repo_id


def _render_cmd_row(cmd: str, label: str = "Copy", *, extra_cls: str = "") -> str:
    cls_attr = f"cmd-row {extra_cls}".strip()
    esc_cmd = _esc(cmd)
    return (
        f'<div class="{cls_attr}">'
        f'<code class="cmd-box">{esc_cmd}</code>'
        f'<button type="button" class="btn copy-btn" data-copy-cmd="{esc_cmd}">{_esc(label)}</button>'
        "</div>"
    )


def _render_open_link(href: str | None, *, primary: bool = False) -> str:
    if not href:
        return ""
    cls = "btn primary" if primary else "btn"
    return f'<a class="{cls}" href="{_esc(href)}" target="_blank" rel="noopener noreferrer">Open PLAN.html</a>'


def _render_title_block(plan: PlanRecord, href: str | None) -> str:
    title = _esc(_plan_display_title(plan))
    if href:
        return f'<div class="plan-title"><a href="{_esc(href)}" target="_blank" rel="noopener noreferrer">{title}</a></div>'
    return f'<div class="plan-title">{title}</div>'


def _render_meta_chips(plan: PlanRecord, extra_chips: list[tuple[str, str]] | None = None) -> str:
    parts = [
        f'<span class="chip">{_esc(_repo_chip_text(plan))}</span>',
        f'<span class="chip">{_esc(plan.priority or "P2")}</span>',
    ]
    if plan.total_sessions > 0:
        parts.append(f'<span class="chip">{plan.done_sessions}/{plan.total_sessions} sessions</span>')
    if plan.worktree_name:
        parts.append(f'<span class="chip">wt: {_esc(plan.worktree_name)}</span>')
    for text, cls in extra_chips or ():
        chip_cls = f"chip {cls}".strip()
        parts.append(f'<span class="{chip_cls}">{_esc(text)}</span>')
    return "".join(parts)


def _render_in_flight_card(plan: PlanRecord, *, mode: str, link_ids: Mapping[str, str] | None) -> str:
    href = build_plan_html_href(plan, mode=mode, plan_link_ids=link_ids)
    extra: list[tuple[str, str]] = [
        *((("lock active", "conflict"),) if plan.lock_active else ()),
        *((("halted", "danger"),) if plan.halt_set else ()),
        *((("spec changed since harden", "conflict"),) if plan.harden_stale_warning else ()),
    ]
    pct = int(round((plan.done_sessions / plan.total_sessions) * 100)) if plan.total_sessions > 0 else 0
    progress_html = f'<div class="progress-track" aria-label="Session progress {pct}%"><div class="progress-fill" style="width: {pct}%"></div></div>'
    return (
        f'<article class="card tone-flight" data-repo="{_esc(plan.repo_id)}" data-lane="in_flight" data-plan-dir="{_esc(plan.plan_dir)}">'
        f'<div class="card-body"><div class="meta-row"><span class="badge tone-flight">In-Flight</span>{_render_meta_chips(plan, extra)}</div>'
        f'{_render_title_block(plan, href)}{progress_html}{_render_cmd_row(f"/plan-execute {plan.plan_dir}")}</div>'
        f'<div class="card-actions">{_render_open_link(href, primary=True)}</div></article>'
    )


def _render_wave_card(
    plan: PlanRecord, step_num: int, blockers: list[str], *, mode: str, link_ids: Mapping[str, str] | None,
) -> str:
    href = build_plan_html_href(plan, mode=mode, plan_link_ids=link_ids)
    extra = [(b, "conflict") for b in blockers]
    return (
        f'<article class="card tone-ready" data-repo="{_esc(plan.repo_id)}" data-lane="ready" data-plan-dir="{_esc(plan.plan_dir)}">'
        f'<div class="card-body"><div class="meta-row"><span class="step-num">#{step_num}</span>'
        f'<span class="badge tone-ready">Ready</span>{_render_meta_chips(plan, extra)}</div>'
        f'{_render_title_block(plan, href)}{_render_cmd_row(f"/plan-execute {plan.plan_dir}")}</div>'
        f'<div class="card-actions">{_render_open_link(href, primary=True)}</div></article>'
    )


def _render_blocked_card(
    plan: PlanRecord, reasons: list[str], *, mode: str, link_ids: Mapping[str, str] | None,
) -> str:
    href = build_plan_html_href(plan, mode=mode, plan_link_ids=link_ids)
    extra = [(r, "danger") for r in reasons]
    return (
        f'<article class="card tone-blocked" data-repo="{_esc(plan.repo_id)}" data-lane="ready" data-plan-dir="{_esc(plan.plan_dir)}">'
        f'<div class="card-body"><div class="meta-row"><span class="badge tone-blocked">Blocked</span>{_render_meta_chips(plan, extra)}</div>'
        f'{_render_title_block(plan, href)}</div><div class="card-actions">{_render_open_link(href)}</div></article>'
    )


def _harden_badge(plan: PlanRecord) -> tuple[str, str, list[tuple[str, str]]]:
    extra: list[tuple[str, str]] = []
    if plan.lifecycle_state == LifecycleState.HARDEN_BLOCKED:
        if plan.hardening and plan.hardening.blockers_remaining > 0:
            extra.append((f"{plan.hardening.blockers_remaining} blockers", "danger"))
        return "Harden blocked", "tone-blocked", extra
    if plan.lifecycle_state == LifecycleState.HARDEN_STALE:
        return "Harden stale", "tone-harden", [("spec changed after harden", "conflict")]
    return "Not hardened", "tone-harden", extra


def _render_harden_card(plan: PlanRecord, *, mode: str, link_ids: Mapping[str, str] | None) -> str:
    href = build_plan_html_href(plan, mode=mode, plan_link_ids=link_ids)
    label, tone, extra = _harden_badge(plan)
    return (
        f'<article class="card {tone}" data-repo="{_esc(plan.repo_id)}" data-lane="harden" data-plan-dir="{_esc(plan.plan_dir)}">'
        f'<div class="card-body"><div class="meta-row"><span class="badge {tone}">{_esc(label)}</span>{_render_meta_chips(plan, extra)}</div>'
        f'{_render_title_block(plan, href)}{_render_cmd_row(f"/plan-harden {plan.plan_dir}")}</div>'
        f'<div class="card-actions">{_render_open_link(href)}</div></article>'
    )


def _render_closeout_card(
    plan: PlanRecord, rec: ReconcileResult | None, tone: str, *, mode: str,
    link_ids: Mapping[str, str] | None, roots: Sequence[str] | None = None,
) -> str:
    href = build_plan_html_href(plan, mode=mode, plan_link_ids=link_ids)
    cls_label = rec.classification.replace("_", " ") if rec else "needs closeout"
    extra: list[tuple[str, str]] = []
    if rec:
        if rec.base_ref:
            extra.append((f"base: {rec.base_ref}", ""))
        extra.extend((f"dirty: {dw}", "danger") for dw in rec.dirty_worktrees[:2])
        extra.extend((r, "conflict") for r in rec.reasons[:2])
    cmd_parts = [_PLAN_BOARD_LAUNCHER, "close", plan.plan_dir, "--note", "Closing completed plan"]
    for raw_root in roots or ():
        cmd_parts.extend(["--roots", os.path.realpath(os.path.expanduser(raw_root))])
    cli_close = shlex.join(cmd_parts)
    esc_dir, esc_title, esc_repo = _esc(plan.plan_dir), _esc(_plan_display_title(plan)), _esc(plan.repo_id)
    actions = (
        f"{_render_open_link(href)}"
        f'<button type="button" class="btn primary server-only action-close-btn" data-plan-dir="{esc_dir}" data-plan-title="{esc_title}" data-plan-repo="{esc_repo}">Close</button>'
        f'<button type="button" class="btn danger server-only action-supersede-btn" data-plan-dir="{esc_dir}" data-plan-title="{esc_title}" data-plan-repo="{esc_repo}">Supersede</button>'
    )
    return (
        f'<article class="card {tone}" data-repo="{esc_repo}" data-lane="closeout" data-plan-dir="{esc_dir}">'
        f'<div class="card-body"><div class="meta-row"><span class="badge {tone}">{_esc(cls_label)}</span>{_render_meta_chips(plan, extra)}</div>'
        f'{_render_title_block(plan, href)}{_render_cmd_row(cli_close, "Copy CLI close", extra_cls="static-only")}</div>'
        f'<div class="card-actions">{actions}</div></article>'
    )


def _render_closeout_lane(
    keys: list[str],
    plans_by_key: Mapping[str, PlanRecord],
    reconciliations: Mapping[str, ReconcileResult],
    *,
    mode: str,
    link_ids: Mapping[str, str] | None,
    roots: Sequence[str] | None = None,
) -> str:
    if not keys:
        return ""
    buckets: dict[str, list[tuple[PlanRecord, ReconcileResult | None]]] = {k: [] for k, _, _ in _CLOSEOUT_GROUPS}
    for key in keys:
        plan = plans_by_key[key]
        rec = reconciliations.get(plan.plan_dir)
        bucket = rec.classification if (rec and rec.classification in buckets) else "unreconciled"
        buckets[bucket].append((plan, rec))
    groups_html: list[str] = []
    for bucket_id, heading, tone in _CLOSEOUT_GROUPS:
        items = buckets[bucket_id]
        if not items:
            continue
        cards = "".join(_render_closeout_card(p, r, tone, mode=mode, link_ids=link_ids, roots=roots) for p, r in items)
        groups_html.append(
            f'<div class="sublane-group" data-sublane="{_esc(bucket_id)}">'
            f'<h3 class="sublane-title">{_esc(heading)} ({len(items)})</h3>'
            f'<div class="card-list">{cards}</div>'
            "</div>"
        )
    return (
        '<section class="lane" data-lane-section="closeout">'
        '<div class="lane-head">'
        '<h2 class="lane-title">Closeout &amp; Zombies</h2>'
        '<span class="lane-note">Reconciled against Git branches and worktrees</span>'
        "</div>"
        f'{"".join(groups_html)}'
        "</section>"
    )


def _render_waves_lanes(
    waves: list[WaveGroup],
    blocked: list[str],
    blocked_reasons: Mapping[str, list[str]],
    plans_by_key: Mapping[str, PlanRecord],
    *,
    mode: str,
    link_ids: Mapping[str, str] | None,
) -> str:
    sections: list[str] = []
    step = 0
    for wave in waves:
        cards: list[str] = []
        for key in wave.plan_keys:
            step += 1
            cards.append(_render_wave_card(plans_by_key[key], step, wave.blockers.get(key, []), mode=mode, link_ids=link_ids))
        note = "Conflict-free parallel wave" if wave.wave_number == 1 else f"Runs after Wave {wave.wave_number - 1}"
        sections.append(
            '<section class="lane wave" data-lane-section="ready">'
            '<div class="lane-head">'
            f'<h2 class="lane-title">{_esc(wave.label)}</h2>'
            f'<span class="lane-note">{_esc(note)} ({len(wave.plan_keys)} plans)</span>'
            "</div>"
            f'<div class="card-list">{"".join(cards)}</div>'
            "</section>"
        )
    if blocked:
        b_cards = "".join(_render_blocked_card(plans_by_key[k], blocked_reasons.get(k, []), mode=mode, link_ids=link_ids) for k in blocked)
        sections.append(
            '<section class="lane" data-lane-section="ready">'
            '<div class="lane-head">'
            '<h2 class="lane-title">Blocked Ready Plans</h2>'
            '<span class="lane-note">Waiting on unresolved dependencies or cycles</span>'
            "</div>"
            f'<div class="card-list">{b_cards}</div>'
            "</section>"
        )
    return "".join(sections)


def _render_closed_section(keys: list[str], plans_by_key: Mapping[str, PlanRecord]) -> str:
    if not keys:
        return ""
    items: list[str] = []
    for key in keys:
        p = plans_by_key[key]
        reason = f" · {p.close_reason}" if p.close_reason else ""
        sess = f" ({p.done_sessions}/{p.total_sessions})" if p.total_sessions > 0 else ""
        items.append(f'<li data-repo="{_esc(p.repo_id)}">{_esc(p.repo_id)}/{_esc(p.slug)}{_esc(sess)}{_esc(reason)}</li>')
    return (
        '<details id="closed-section" class="closed-box">'
        f"<summary>Closed plans ({len(keys)})</summary>"
        f'<ul class="closed-list">{"".join(items)}</ul>'
        "</details>"
    )


def _render_filter_panel(repo_ids: list[str]) -> str:
    repo_btns = ['<button type="button" class="filter-chip" data-filter-repo="all" aria-pressed="true">All repos</button>']
    repo_btns.extend(
        f'<button type="button" class="filter-chip" data-filter-repo="{_esc(rid)}" aria-pressed="false">{_esc(rid)}</button>'
        for rid in repo_ids
    )
    lane_defs = (
        ("all", "All states"),
        ("in_flight", "In-Flight"),
        ("ready", "Ready"),
        ("harden", "Harden"),
        ("closeout", "Closeout"),
        ("closed", "Closed"),
    )
    lane_btns = [
        f'<button type="button" class="filter-chip" data-filter-lane="{lid}" aria-pressed="{"true" if lid == "all" else "false"}">{label}</button>'
        for lid, label in lane_defs
    ]
    return (
        '<section class="filter-panel" aria-label="Filters">'
        f'<div class="filter-row"><span class="filter-label">Repo</span>{"".join(repo_btns)}</div>'
        f'<div class="filter-row"><span class="filter-label">State</span>{"".join(lane_btns)}</div>'
        "</section>"
    )


def _render_diagnostics(schedule: ScheduleResult) -> str:
    if not schedule.scheduling_unsafe and not schedule.diagnostics:
        return ""
    cls = "banner danger" if schedule.scheduling_unsafe else "banner warn"
    title = "Scheduling paused (unsafe snapshot)" if schedule.scheduling_unsafe else "Board diagnostics"
    items = "".join(f"<li>{_esc(d)}</li>" for d in schedule.diagnostics)
    return f'<div class="{cls}" role="status"><strong>{title}</strong><ul>{items}</ul></div>'


def render_board_html(
    snapshot_or_schedule: BoardSnapshot | ScheduleResult,
    *,
    reconciliations: Mapping[str, ReconcileResult] | None = None,
    mode: Literal["static", "http"] = "static",
    csrf_token: str | None = None,
    plan_link_ids: Mapping[str, str] | None = None,
    config_path: Path | None = None,
    roots: Sequence[str] | None = None,
) -> str:
    """Render a deterministic, self-contained light/dark Plan Board HTML page."""
    schedule = (
        snapshot_or_schedule
        if isinstance(snapshot_or_schedule, ScheduleResult)
        else compute_schedule(snapshot_or_schedule, config_path=config_path)
    )
    snap = schedule.snapshot
    plans_by_key = {plan_key(p): p for p in snap.plans}
    rec_map = dict(reconciliations or {})
    eff_mode = "http" if mode == "http" else "static"
    token_attr = f' data-csrf-token="{_esc(csrf_token)}"' if (eff_mode == "http" and csrf_token) else ""

    ready_count = sum(len(w.plan_keys) for w in schedule.waves) + len(schedule.blocked)
    repo_ids = sorted({p.repo_id for p in snap.plans} | {r.repo_id for r in snap.repos})
    in_flight_html = ""
    if schedule.in_flight:
        cards = "".join(_render_in_flight_card(plans_by_key[k], mode=eff_mode, link_ids=plan_link_ids) for k in schedule.in_flight)
        in_flight_html = (
            '<section class="lane" data-lane-section="in_flight">'
            '<div class="lane-head"><h2 class="lane-title">In-Flight</h2>'
            f'<span class="lane-note">Active execution ({len(schedule.in_flight)})</span></div>'
            f'<div class="card-list">{cards}</div></section>'
        )
    waves_html = _render_waves_lanes(
        schedule.waves, schedule.blocked, schedule.blocked_reasons, plans_by_key, mode=eff_mode, link_ids=plan_link_ids,
    )
    harden_html = ""
    if schedule.harden_unblock:
        h_cards = "".join(_render_harden_card(plans_by_key[k], mode=eff_mode, link_ids=plan_link_ids) for k in schedule.harden_unblock)
        harden_html = (
            '<section class="lane" data-lane-section="harden">'
            '<div class="lane-head"><h2 class="lane-title">Harden / Unblock</h2>'
            f'<span class="lane-note">Run /plan-harden before executing ({len(schedule.harden_unblock)})</span></div>'
            f'<div class="card-list">{h_cards}</div></section>'
        )
    closeout_html = _render_closeout_lane(schedule.closeout, plans_by_key, rec_map, mode=eff_mode, link_ids=plan_link_ids, roots=roots)
    closed_html = _render_closed_section(schedule.closed, plans_by_key)
    empty_board = '<div class="empty-state">No plans discovered in configured roots.</div>' if not snap.plans else ""

    return (
        "<!DOCTYPE html>\n"
        '<html lang="en">\n<head>\n<meta charset="UTF-8">\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1.0">\n'
        '<meta name="color-scheme" content="light dark">\n'
        "<title>Plan Board</title>\n"
        f"<style>\n{BOARD_CSS}\n</style>\n"
        "</head>\n"
        f'<body data-mode="{eff_mode}"{token_attr}>\n'
        '<div class="wrap">\n'
        '<header class="board-header">\n'
        '<div><h1 class="board-title">Plan Board</h1>'
        f'<p class="board-sub">Measured live {_esc(snap.generated_at or "now")} · {len(repo_ids)} repos · {len(snap.plans)} plans</p></div>\n'
        '<div class="header-controls">'
        '<button type="button" id="refresh-btn" class="btn primary server-only">Refresh</button>'
        '<button type="button" id="reconcile-btn" class="btn server-only">Reconcile Git</button>'
        '<button type="button" id="theme-toggle" class="btn">Dark mode</button>'
        "</div>\n</header>\n"
        '<div class="summary-bar" aria-label="Plan counts">'
        f'<span class="stat-pill"><span class="stat-dot in-flight"></span>{len(schedule.in_flight)} In-Flight</span>'
        f'<span class="stat-pill"><span class="stat-dot ready"></span>{ready_count} Ready</span>'
        f'<span class="stat-pill"><span class="stat-dot harden"></span>{len(schedule.harden_unblock)} Harden</span>'
        f'<span class="stat-pill"><span class="stat-dot closeout"></span>{len(schedule.closeout)} Closeout</span>'
        f'<span class="stat-pill"><span class="stat-dot closed"></span>{len(schedule.closed)} Closed</span>'
        "</div>\n"
        f"{_render_filter_panel(repo_ids)}\n"
        f"{_render_diagnostics(schedule)}\n"
        '<div id="board-toast" class="toast" role="status" aria-live="polite" hidden></div>\n'
        '<div id="filter-empty" class="empty-state" hidden>No plans match the selected filters.</div>\n'
        f"<main>{empty_board}{in_flight_html}{waves_html}{harden_html}{closeout_html}{closed_html}</main>\n"
        "</div>\n"
        f"{DIALOGS_HTML}\n"
        f"<script>\n{BOARD_JS}\n</script>\n"
        "</body>\n</html>\n"
    )


def write_board_html(path: Path, html_text: str) -> None:
    """Atomically write rendered HTML to ``path`` via unique temp file + ``os.replace``."""
    dest = Path(path).expanduser()
    dest.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(dir=str(dest.parent), prefix=f".{dest.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(html_text)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, dest)
    finally:
        if os.path.exists(tmp_path):
            os.unlink(tmp_path)
