#!/usr/bin/env python3
"""Render a self-contained offline CONTROL.html for an endeavour (U45 v1)."""
from __future__ import annotations

import argparse
import html
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from control_parse import parse_endeavour  # noqa: E402
from scrub_views import LOCAL_PATH_RE  # noqa: E402

BRAND_CHOICES = ("auto", "northwind", "neutral")

JS_RUNTIME = """(function () {
  document.addEventListener("click", function (ev) {
    if (!(ev.target instanceof Element)) { return; }
    var link = ev.target.closest("a[href^='#']");
    if (!link) { return; }
    var raw = link.getAttribute("href") || "";
    var id = "";
    try { id = decodeURIComponent(raw.slice(1)); } catch (_) { id = raw.slice(1); }
    var target = id ? document.getElementById(id) : null;
    if (!target) { return; }
    ev.preventDefault();
    var cur = target;
    while (cur) {
      if (cur.tagName === "DETAILS") { cur.open = true; }
      cur = cur.parentElement;
    }
    var nav = document.querySelector(".ctl-nav");
    var offset = nav ? nav.getBoundingClientRect().height + 12 : 12;
    var top = target.getBoundingClientRect().top + window.scrollY - offset;
    window.scrollTo(0, Math.max(0, Math.round(top)));
    target.classList.add("ctl-flash");
    setTimeout(function () { target.classList.remove("ctl-flash"); }, 900);
  });
})();"""


URL_SCHEME_RE = re.compile(
    r"[A-Za-z][A-Za-z0-9+.-]*://|//+(?=[A-Za-z0-9][A-Za-z0-9.-]*(?:\.[A-Za-z0-9-]+|:\d+|/))"
)


def _esc(val: Any) -> str:
    text = str(val or "")
    while True:
        cleaned = URL_SCHEME_RE.sub("", LOCAL_PATH_RE.sub("[local-path]", text))
        if cleaned == text:
            break
        text = cleaned
    return html.escape(text, quote=True)


def _safe_id(raw: str) -> str:
    return re.sub(r"[^A-Za-z0-9_-]+", "-", raw).strip("-") or "item"


def _assign_anchors(items: list[dict[str, Any]], prefix: str, fallback_key: str) -> None:
    used: set[str] = set()
    for item in items:
        base = f'{prefix}-{_safe_id(item["id"])}'
        cand = base
        if cand in used and item.get(fallback_key):
            raw_fb = Path(item[fallback_key]).name if fallback_key == "folder" else item[fallback_key]
            suffix = _safe_id(raw_fb)
            cand = f"{base}-{suffix}" if suffix else base
        n = 2
        while cand in used:
            cand, n = f"{base}-{n}", n + 1
        used.add(cand)
        item["anchor"] = cand


def _now_str(tz_name: str) -> str:
    try:
        tz, label = ZoneInfo(tz_name), tz_name
    except ZoneInfoNotFoundError:
        tz, label = timezone.utc, "UTC"
    return datetime.now(tz).strftime(f"%Y-%m-%d %H:%M {label}")


def _pill(label: str, tone: str = "info") -> str:
    return f'<span class="pill pill-{_esc(tone)}">{_esc(label)}</span>'


def _blocker_actions(data: dict[str, Any], file_anchors: dict[str, str]) -> list[dict[str, str]]:
    actions: list[dict[str, str]] = []
    for rev in data["reviews"]:
        if rev["held"]:
            anchor = file_anchors.get(rev["path"], f'file-{_safe_id(rev["path"])}')
            actions.append({"priority": "P1", "tone": "bad", "label": "Held review decision", "title": f'{rev["title"]}: {rev["summary"]}', "href": f"#{anchor}", "action": "resolve-review", "item_id": rev["id"]})
    for oq in data["open_questions"]:
        if oq["status"] == "blocking":
            actions.append({"priority": "P2", "tone": "bad", "label": f'Blocking {oq["id"]}', "title": oq["text"], "href": f'#{oq["anchor"]}', "action": "resolve-oq", "item_id": oq["id"]})
    for plan in data["plans"]:
        if plan["status"] == "blocked":
            actions.append({"priority": "P3", "tone": "bad", "label": f'Blocked plan {plan["id"]}', "title": f'{plan["title"]} ({", ".join(plan["blocked_sessions"]) or "blocked"})', "href": f'#{plan["anchor"]}', "action": "unblock-plan", "item_id": plan["id"]})
        elif plan["status"] == "running":
            actions.append({"priority": "P3", "tone": "warn", "label": f'Running plan {plan["id"]}', "title": f'{plan["title"]} ({plan["done_sessions"]}/{plan["total_sessions"]} sessions done)', "href": f'#{plan["anchor"]}', "action": "monitor-plan", "item_id": plan["id"]})
    return actions


def _followup_actions(data: dict[str, Any], file_anchors: dict[str, str]) -> list[dict[str, str]]:
    actions: list[dict[str, str]] = []
    if not data["has_spec"]:
        actions.append({"priority": "P4", "tone": "warn", "label": "Pre-PRD", "title": "Create docs/spec/prd.md and SPEC.md to lock requirements and plans.", "href": "#sec-files", "action": "create-spec", "item_id": "SPEC.md"})
    for doc in data["docs"]:
        if doc["status"].lower() == "draft":
            anchor = file_anchors.get(doc["path"], f'file-{_safe_id(doc["path"])}')
            actions.append({"priority": "P4", "tone": "warn", "label": "Draft document", "title": f'Finalize {doc["path"]}', "href": f"#{anchor}", "action": "finalize-doc", "item_id": doc["path"]})
    for plan in data["plans"]:
        if plan["status"] == "planned" and plan["folder"]:
            actions.append({"priority": "P5", "tone": "info", "label": f'Ready to run {plan["id"]}', "title": f'Start execution for {plan["title"]} ({plan["folder"]})', "href": f'#{plan["anchor"]}', "action": "start-plan", "item_id": plan["id"]})
    if data["views_status"] == "stale":
        actions.append({"priority": "P5", "tone": "warn", "label": "Stale views", "title": "Recompile docs/spec/views/ after Layer 1 document changes.", "href": "#sec-files", "action": "recompile-views", "item_id": "views"})
    return actions


def _derive_actions(data: dict[str, Any], file_anchors: dict[str, str]) -> tuple[dict[str, str], list[dict[str, str]]]:
    actions = _blocker_actions(data, file_anchors) + _followup_actions(data, file_anchors)
    if actions:
        top = actions[0]
        return {"kicker": f'Next action · {top["label"]}', "title": top["title"], "href": top["href"], "cta": "Jump to item", "item_id": top["item_id"]}, actions
    return {"kicker": "All clear", "title": "No blocking reviews, open questions, or active drafts remain.", "href": "#sec-plans", "cta": "Review plans and results", "item_id": "all-clear"}, actions


def _render_tiles(data: dict[str, Any]) -> str:
    docs = data["docs"]
    final_docs = sum(1 for d in docs if d["status"].lower() == "final")
    active_reqs = [r for r in data["requirements"] if not r["withdrawn"]]
    achieved = sum(1 for r in active_reqs if data["results"].get(r["id"], {}).get("status") == "ACHIEVED")
    oqs, plans = data["open_questions"], data["plans"]
    blk_oqs = sum(1 for o in oqs if o["status"] == "blocking")
    open_oqs = sum(1 for o in oqs if o["status"] == "open")
    done_p = sum(1 for p in plans if p["status"] == "done")
    run_p = sum(1 for p in plans if p["status"] == "running")
    tiles = [
        ("Documents", f"{final_docs}/{len(docs)}", "final / total", "#sec-files", "tile-docs"),
        ("Requirements", f"{achieved}/{len(active_reqs)}", "achieved / active", "#sec-history", "tile-reqs"),
        ("Open Questions", f"{blk_oqs} blk · {open_oqs} open", f"{len(oqs)} total", "#sec-oqs", "tile-oqs"),
        ("Plans", f"{done_p}/{len(plans)} done", f"{run_p} running", "#sec-plans", "tile-plans"),
        ("Views", data["views_status"], f'{len(data["views"])} files', "#sec-files", "tile-views"),
    ]
    return '<div class="ctl-tiles">' + "".join(
        f'<a class="ctl-tile" href="{h}" data-control-action="jump" data-item-id="{iid}">'
        f'<span class="ctl-tile-lbl">{_esc(lbl)}</span><span class="ctl-tile-val">{_esc(val)}</span>'
        f'<span class="ctl-tile-sub">{_esc(sub)}</span></a>'
        for lbl, val, sub, h, iid in tiles
    ) + "</div>"


def _render_do_now(actions: list[dict[str, str]]) -> str:
    if not actions:
        return '<p class="prose">Nothing blocking right now. All tracked items are settled or idle.</p>'
    return '<ul class="ctl-list">' + "".join(
        f'<li class="ctl-item" data-control-action="{_esc(a["action"])}" data-item-id="{_esc(a["item_id"])}">'
        f'<div class="ctl-item-head">{_pill(a["priority"], a["tone"])}{_pill(a["label"], a["tone"])}'
        f'<a href="{_esc(a["href"])}">Open</a></div><p class="prose">{_esc(a["title"])}</p></li>'
        for a in actions
    ) + "</ul>"


def _render_plans(plans: list[dict[str, Any]]) -> str:
    if not plans:
        return '<p class="prose">No plans registered yet. Add plans in SPEC.md or create a plan folder under _plans/.</p>'
    tones = {"done": "ok", "running": "warn", "blocked": "bad", "planned": "info", "thin": "info"}
    cards: list[str] = []
    for p in plans:
        if p["has_run_state"]:
            sess = f'{p["done_sessions"]}/{p["total_sessions"]} sessions done'
        elif p["folder"]:
            lbl = {"blocked": "Blocked", "done": "Done"}.get(p["status"], "Planned")
            sess = f'{lbl} (not yet executed · {p["total_sessions"]} sessions)'
        else:
            sess = "Thin plan (not yet built)"
        extras = "".join(f' <span class="ctl-chip">{_esc(k)}</span>' for k in sorted(p["extras"]))
        covers = f'<p class="ctl-card-meta">Covers: {_esc(", ".join(p["covers"]))}</p>' if p["covers"] else ""
        folder = f'<p class="ctl-card-meta">Folder: <code>{_esc(p["folder"])}</code></p>' if p["folder"] else ""
        note = p["notes"].get("note") or p["notes"].get("summary") or ""
        cards.append(
            f'<article class="ctl-card" id="{_esc(p["anchor"])}" data-control-action="inspect-plan" data-item-id="{_esc(p["id"])}">'
            f'<div class="ctl-item-head">{_pill(p["id"], "info")}{_pill(p["status"], tones.get(p["status"], "info"))}{extras}</div>'
            f'<h3>{_esc(p["title"])}</h3><p class="ctl-card-meta">{_esc(sess)} · {len(p["closeouts"])} closeouts</p>'
            f'{covers}{folder}{f"<p class=prose>{_esc(note)}</p>" if note else ""}</article>'
        )
    return f'<div class="ctl-grid">{"".join(cards)}</div>'


def _render_oqs(oqs: list[dict[str, str]]) -> str:
    if not oqs:
        return '<p class="prose">No open questions recorded.</p>'
    blocks: list[str] = []
    for label, tone, is_open, items in (
        ("Blocking", "bad", True, [o for o in oqs if o["status"] == "blocking"]),
        ("Open", "warn", True, [o for o in oqs if o["status"] == "open"]),
        ("Closed", "ok", False, [o for o in oqs if o["status"] == "closed"]),
    ):
        if not items:
            continue
        rows = []
        for o in items:
            meta = " · ".join(b for b in (f'Owner: {o["owner"]}' if o["owner"] else "", f'Blocks: {o["blocks"]}' if o["blocks"] else "", f'Source: {o["source"]}') if b)
            rows.append(
                f'<li class="ctl-item" id="{_esc(o["anchor"])}" data-control-action="resolve-oq" data-item-id="{_esc(o["id"])}">'
                f'<div class="ctl-item-head">{_pill(o["id"], tone)}<span class="ctl-chip">{_esc(meta)}</span></div>'
                f'<p class="oq-text">{_esc(o["text"])}</p></li>'
            )
        blocks.append(f'<details class="ctl-disclosure"{" open" if is_open else ""}><summary>{_esc(label)} ({len(items)})</summary><div class="ctl-disclosure-body"><ul class="ctl-list">{"".join(rows)}</ul></div></details>')
    return "".join(blocks)


def _file_groups(data: dict[str, Any]) -> list[tuple[str, bool, list[tuple[str, str, str]]]]:
    eng: list[tuple[str, str, str]] = [("SPEC.md", "Endeavour specification", "canonical")] if data["has_spec"] else []
    biz: list[tuple[str, str, str]] = []
    gov: list[tuple[str, str, str]] = []
    for d in data["docs"]:
        row = (d["path"], d["title"], d["status"])
        (biz if d["template"] in ("business-case", "brief", "prfaq") else (gov if d["path"] in ("VISION.md", "STRATEGY.md") else eng)).append(row)
    for v in data["views"]:
        (eng if "blueprint" in v["name"].lower() else biz).append((v["path"], v["name"], data["views_status"]))
    for r in data["reviews"]:
        gov.append((r["path"], f'{r["title"]} — {r["summary"]}', "held" if r["held"] else "reviewed"))
    if data["log_entries"]:
        gov.append(("docs/spec/log.md", f'{len(data["log_entries"])} log entries', "append-only"))
    return [("Spec & Engineering", True, eng), ("Stakeholders & Leadership", bool(biz), biz), ("Review & Governance", False, gov)]


def _assign_file_anchors(data: dict[str, Any]) -> tuple[list[tuple[str, bool, list[tuple[str, str, str, str]]]], dict[str, str]]:
    used: set[str] = set()
    by_path: dict[str, str] = {}
    groups: list[tuple[str, bool, list[tuple[str, str, str, str]]]] = []
    for title, is_open, rows in _file_groups(data):
        anchored: list[tuple[str, str, str, str]] = []
        for p, role, status in rows:
            base = f"file-{_safe_id(p)}"
            cand, n = base, 2
            while cand in used:
                cand, n = f"{base}-{n}", n + 1
            used.add(cand)
            by_path.setdefault(p, cand)
            anchored.append((cand, p, role, status))
        groups.append((title, is_open, anchored))
    return groups, by_path


def _render_files(file_groups: list[tuple[str, bool, list[tuple[str, str, str, str]]]]) -> str:
    out: list[str] = []
    for title, is_open, rows in file_groups:
        if not rows:
            continue
        trs = "".join(
            f'<tr id="{_esc(aid)}" data-control-action="open-file" data-item-id="{_esc(p)}">'
            f'<td><code>{_esc(p)}</code></td><td>{_esc(d)}</td><td>{_pill(s, "bad" if s == "held" else "info")}</td></tr>'
            for aid, p, d, s in rows
        )
        out.append(f'<details class="ctl-disclosure"{" open" if is_open else ""}><summary>{_esc(title)} ({len(rows)})</summary><div class="ctl-disclosure-body"><table class="ctl-table"><thead><tr><th>Path</th><th>Role</th><th>Status</th></tr></thead><tbody>{trs}</tbody></table></div></details>')
    return "".join(out) or '<p class="prose">No endeavour files discovered yet.</p>'


def _render_history(data: dict[str, Any]) -> str:
    blocks: list[str] = []
    if data["okrs"]:
        trs = "".join(f'<tr><td><code>{_esc(o["id"])}</code></td><td>{_esc(o["metric"])}</td><td>{_esc(o["unit"])}</td><td>{_esc(o["today"])}</td><td>{_esc(o["passable"])}</td><td>{_esc(o["good"])}</td><td>{_esc(o["excellent"])}</td></tr>' for o in data["okrs"])
        blocks.append(f'<details class="ctl-disclosure"><summary>OKR Targets ({len(data["okrs"])})</summary><div class="ctl-disclosure-body"><table class="ctl-table"><thead><tr><th>ID</th><th>Metric</th><th>Unit</th><th>Today</th><th>Passable</th><th>Good</th><th>Excellent</th></tr></thead><tbody>{trs}</tbody></table></div></details>')
    if data["results"]:
        trs = "".join(f'<tr><td><code>{_esc(r["id"])}</code></td><td>{_pill(r["status"], "ok" if r["status"] == "ACHIEVED" else "warn")}</td><td>{_esc(r["date"])}</td><td><code>{_esc(r["folder"])}</code></td><td>{_esc(r["evidence"])}</td></tr>' for r in data["results"].values())
        blocks.append(f'<details class="ctl-disclosure"><summary>Requirement Results ({len(data["results"])})</summary><div class="ctl-disclosure-body"><table class="ctl-table"><thead><tr><th>ID</th><th>Result</th><th>Date</th><th>Plan</th><th>Evidence</th></tr></thead><tbody>{trs}</tbody></table></div></details>')
    if data["log_entries"]:
        trs = "".join(f'<tr><td><code>{_esc(e["id"])}</code></td><td>{_esc(e["date"])}</td><td>{_esc(e["doc"])}</td><td>{_esc(e["kind"])}</td><td>{_esc(e["summary"])}</td></tr>' for e in reversed(data["log_entries"][-20:]))
        blocks.append(f'<details class="ctl-disclosure"><summary>Decision Log ({len(data["log_entries"])})</summary><div class="ctl-disclosure-body"><table class="ctl-table"><thead><tr><th>ID</th><th>Date</th><th>Doc</th><th>Kind</th><th>Summary</th></tr></thead><tbody>{trs}</tbody></table></div></details>')
    return "".join(blocks) or '<p class="prose">No history entries yet.</p>'


def render_control_html(endeavour_dir: Path, brand_arg: str = "auto", tz_name: str = "UTC") -> str:
    data = parse_endeavour(endeavour_dir, brand_arg=brand_arg)
    _assign_anchors(data["plans"], "plan", "folder")
    _assign_anchors(data["open_questions"], "oq", "source")
    file_groups, file_anchors = _assign_file_anchors(data)
    css = (SCRIPT_DIR.parent / "assets" / "control.css").read_text(encoding="utf-8")
    next_step, actions = _derive_actions(data, file_anchors)
    brand = data["brand"]
    brand_label = "Northwind · Control" if brand == "northwind" else "Endeavour Control"
    built_at = _now_str(tz_name)
    sources_txt = ", ".join(f'{s["path"]} ({s["sha"]})' for s in data["sources"]) or "none"
    outcome_html = f'<p class="ctl-outcome">{_esc(data["outcome"])}</p>' if data["outcome"] else ""
    updated_chip = f'<span class="ctl-chip">Updated: {_esc(data["updated"])}</span>' if data["updated"] else ""
    return (
        f'<!DOCTYPE html>\n<html lang="en" data-brand="{_esc(brand)}">\n<head>\n'
        f'<meta charset="utf-8">\n<meta name="viewport" content="width=device-width, initial-scale=1">\n'
        f'<title>{_esc(data["title"])} — Control Page</title>\n<style>\n{css}\n</style>\n</head>\n<body>\n'
        f'<div class="ctl-shell">\n  <header class="ctl-header">\n'
        f'    <div class="ctl-header-top"><span class="ctl-brand-badge">{_esc(brand_label)}</span>\n'
        f'      <div class="ctl-meta"><span class="ctl-chip">Brand: {_esc(brand)}</span>{updated_chip}'
        f'<span class="ctl-chip">Built: {_esc(built_at)}</span></div></div>\n'
        f'    <h1>{_esc(data["title"])}</h1>\n    {outcome_html}\n  </header>\n'
        f'  <nav class="ctl-nav" aria-label="Control sections">\n'
        f'    <a href="#sec-next">Next step</a><a href="#sec-progress">Progress</a><a href="#sec-do-now">Do now</a>'
        f'<a href="#sec-plans">Plans</a><a href="#sec-oqs">Open Qs</a><a href="#sec-files">Files</a><a href="#sec-history">History</a>\n  </nav>\n'
        f'  <main>\n'
        f'    <section class="ctl-section ctl-next" id="sec-next" data-control-action="next-step" data-item-id="{_esc(next_step["item_id"])}">\n'
        f'      <p class="ctl-next-kicker">{_esc(next_step["kicker"])}</p>\n'
        f'      <h2 class="ctl-next-title">{_esc(next_step["title"])}</h2>\n'
        f'      <p class="next-body"><a href="{_esc(next_step["href"])}">{_esc(next_step["cta"])}</a></p>\n    </section>\n'
        f'    <section class="ctl-section" id="sec-progress"><h2>Progress</h2>{_render_tiles(data)}</section>\n'
        f'    <section class="ctl-section" id="sec-do-now"><h2>Do now</h2>{_render_do_now(actions)}</section>\n'
        f'    <section class="ctl-section" id="sec-plans"><h2>Plans</h2>{_render_plans(data["plans"])}</section>\n'
        f'    <section class="ctl-section" id="sec-oqs"><h2>Open questions</h2>{_render_oqs(data["open_questions"])}</section>\n'
        f'    <section class="ctl-section" id="sec-files"><h2>Files by reader</h2>{_render_files(file_groups)}</section>\n'
        f'    <section class="ctl-section" id="sec-history"><h2>History &amp; Metrics</h2>{_render_history(data)}</section>\n'
        f'  </main>\n'
        f'  <footer class="ctl-footer" id="sec-compiled" data-compiled-from="{_esc(sources_txt)}">\n'
        f'    Compiled from: {_esc(sources_txt)} · Brand mode: {_esc(brand_arg)} -&gt; {_esc(brand)} · Offline standalone HTML\n  </footer>\n'
        f'</div>\n<script>\n{JS_RUNTIME}\n</script>\n</body>\n</html>\n'
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Render an offline endeavour CONTROL.html page.")
    parser.add_argument("endeavour_dir", help="Path to endeavour root directory")
    parser.add_argument("--out", default="", help="Output HTML file path (default: <endeavour-dir>/CONTROL.html)")
    parser.add_argument("--brand", default="auto", choices=BRAND_CHOICES, help="Brand theme: auto, northwind, or neutral")
    parser.add_argument("--tz", default="UTC", help="Timezone for build timestamp (default: UTC)")
    args = parser.parse_args(argv)
    endeavour_dir = Path(args.endeavour_dir)
    if not endeavour_dir.is_dir():
        print(f"error: endeavour directory not found: {endeavour_dir}", file=sys.stderr)
        return 1
    out_path = Path(args.out) if args.out else (endeavour_dir / "CONTROL.html")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(render_control_html(endeavour_dir, brand_arg=args.brand, tz_name=args.tz), encoding="utf-8")  # single-writer: CLI renders a fresh output HTML file once per invocation
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
