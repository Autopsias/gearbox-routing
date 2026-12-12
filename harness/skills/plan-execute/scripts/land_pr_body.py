#!/usr/bin/env python3
"""Build bounded, egress-cleared pull request bodies for plan-execute and ship-tail.

Both PR creation routes (`land_pr.py` and `commands/pr.md`) share the same
private-repo `isPrivate` audience check, fail-closed `egress._text_hit` scan,
fixed fallback constant, and structured fallback logging.
CLI: --publish-intent-file, --repo, --head, --base, --title, --cwd, --route;
or --parse-pr-args (recognizes leading --fast and optional --intent-file).
"""
from __future__ import annotations

import argparse
import json
import re
import shlex
import subprocess
import sys
from pathlib import Path
from typing import Any, TextIO

import article_block as ab
import egress
import findings_digest as fd
import run_state_io as rsi
import safe_json as sj

MAX_BODY_CHARS, MAX_INTENT_CHARS, MAX_DECISIONS_CHARS, MAX_CONFLICTS_CHARS = 6000, 1500, 2500, 1900
MAX_DECISION_FILES, MAX_CHECKPOINT_BULLETS, MAX_CONFLICT_ITEMS, MIN_CLOSEOUT_SLOTS, MAX_ITEM_CHARS = 8, 8, 10, 4, 240
REPO_VIEW_TIMEOUT_S, GH_CREATE_TIMEOUT_S = 30, 120
TRUNCATION_NOTE = "\n\n_(Truncated to stay within 6,000-character PR body limit.)_"
FALLBACK_BODY = "Automated pull request created by gearbox (body withheld by publication safety gate)."

_ARCHIVED_CLOSEOUT_RE = re.compile(r"\.r\d+\.json$")
_ACTIVE_CLOSEOUT_STATES = frozenset({"BLOCKED", "AWAITS_REVIEW"})
_OPEN_FINDING_STATES = frozenset({"open", "unverifiable"})
_DIRECT_ACTIONS = frozenset({"update", "status", "sync"})


def _collapse(text: str, limit: int = MAX_ITEM_CHARS) -> str:
    cleaned = " ".join(text.split()).strip()
    return cleaned if len(cleaned) <= limit else cleaned[: max(1, limit - 3)].rstrip() + "..."


def _sentence(text: str) -> str:
    cleaned = " ".join(text.split()).strip()
    return "" if not cleaned else (cleaned if cleaned[-1] in ".!?" else cleaned + ".")


def _cap_body(body: str, limit: int = MAX_BODY_CHARS) -> str:
    if len(body) <= limit:
        return body
    budget = max(0, limit - len(TRUNCATION_NOTE))
    cut = body[:budget]
    nl = cut.rfind("\n")
    return (cut[:nl] if nl > budget // 2 else cut).rstrip() + TRUNCATION_NOTE


def _read_json_dict(path: Path) -> dict[str, Any] | None:
    try:
        return sj.load_dict(path.read_bytes())
    except OSError:
        return None


def _read_ndjson_rows(path: Path) -> list[dict[str, Any]]:
    try:
        rows, _ = sj.load_rows(path.read_bytes())
        return rows
    except OSError:
        return []


def _take_within(bullets: list[str], budget: int) -> list[str]:
    out: list[str] = []
    used = 0
    for b in bullets:
        need = len(b) + (1 if out else 0)
        if used + need > budget:
            break
        out.append(b)
        used += need
    return out or ([_collapse(bullets[0], budget)] if bullets and budget >= 20 else [])


def _pack_two_groups(first: list[str], second: list[str], budget: int) -> list[str]:
    if not first or not second:
        return _take_within(first or second, budget)
    cap = max(budget - sum(len(b) + 1 for b in second), budget // 2)
    chosen = _take_within(first, cap)
    return chosen + _take_within(second, budget - sum(len(b) + 1 for b in chosen))


def _intent_section(plan_dir: Path, ctx: dict[str, Any] | None) -> str:
    spec = _read_json_dict(plan_dir / "spec.json")
    sentences: list[str] = []
    if spec is not None:
        info = sj.get_dict(spec, "infographic") or {}
        for part in (sj.get_str(spec, "title", "") or "", sj.get_str(spec, "subtitle", "") or "",
                     sj.get_str(info, "narrative", "") or ""):
            if (s := _sentence(part)) and s not in sentences:
                sentences.append(s)
    if not sentences:
        m = _read_json_dict(plan_dir / "manifest.json")
        if (mt := sj.get_str(m, "title", "") if m is not None else "") and mt.strip():
            sentences.append(_sentence(mt))
    if not sentences:
        sentences.append(f"Lands plan `{sj.get_str(ctx, 'slug', '') or plan_dir.name or 'plan'}`.")
    header = "## Intent\n\n"
    return header + _collapse(" ".join(sentences[:3]), MAX_INTENT_CHARS - len(header))


def _parse_decision_file(path: Path) -> str:
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    heading = summary = ""
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line in ("---", "***", "___"):
            continue
        if line.startswith("#"):
            if not heading:
                heading = line.lstrip("#").strip()
            continue
        summary = _collapse(line.lstrip("-* ").strip())
        if summary:
            break
    label = _collapse(heading or path.stem, 120)
    if summary:
        return f"- **{label}**: {summary}"
    return f"- **{label}**" if label else ""


def _decision_file_bullets(plan_dir: Path) -> list[str]:
    dec_dir = plan_dir / "_decisions"
    if not dec_dir.is_dir():
        return []
    paths = sorted(dec_dir.glob("*.md"), key=lambda p: p.name)[:MAX_DECISION_FILES]
    return [b for b in (_parse_decision_file(p) for p in paths) if b]


def _candidate_sessions(plan_dir: Path, answer_rows: list[dict[str, Any]], halt_map: dict[str, Any]) -> list[str]:
    manifest = _read_json_dict(plan_dir / "manifest.json")
    raw_ids: list[str | None] = [
        sj.get_str(i, "id") for i in (sj.get_list(manifest, "sessions", []) or []) if isinstance(i, dict)
    ] + [sj.get_str(r, "session") for r in answer_rows] + [k for k in sorted(halt_map) if isinstance(k, str)]
    return list(dict.fromkeys(sid for sid in raw_ids if sid))


def _active_pre_dispatch_bullet(plan_dir: Path, sid: str, rows: list[dict[str, Any]]) -> str:
    cur = fd.current_checkpoint(plan_dir, sid)
    if cur is None or sj.get_str(cur, "kind") != "pre_dispatch":
        return ""
    cur_ts = sj.get_str(cur, "ts")
    matches = [r for r in rows if sj.get_str(r, "session") == sid and sj.get_str(r, "answers_checkpoint") == cur_ts]
    if not matches or fd._retired(plan_dir, sid, sj.get_str(matches[-1], "at")):
        return ""
    best = matches[-1]
    answer = sj.get_str(best, "answer")
    if sj.get_bool(best, "given") is True and answer and answer.strip():
        return f"- **Checkpoint ({sid})**: {_collapse(answer)}"
    return f"- **Checkpoint ({sid})**: resumed without an answer"


def _active_halt_bullet(plan_dir: Path, sid: str, rows: list[dict[str, Any]], rid: str | None) -> str:
    rec = next((r for r in rows if rid and sj.get_str(r, "id") == rid and sj.get_str(r, "session") == sid), None)
    if rec is None:
        return ""
    at_str = sj.get_str(rec, "at")
    at = sj.parse_iso_aware(at_str)
    if at is None or fd._closeout_after(plan_dir, sid, at) or fd._retired(plan_dir, sid, at_str, fd.HALT_RETIRING_OPS):
        return ""
    ans = sj.get_str(rec, "answer", "") or ""
    return f"- **Halt answer ({sid})**: {_collapse(ans)}" if ans.strip() else ""


def _checkpoint_answer_bullets(plan_dir: Path) -> list[str]:
    rows = _read_ndjson_rows(plan_dir / fd.ANSWERS_FILE)
    if not rows:
        return []
    halt_map = sj.get_dict(_read_json_dict(plan_dir / "run_state.json") or {}, "halt_answer") or {}
    bullets: list[str] = []
    for sid in _candidate_sessions(plan_dir, rows, halt_map):
        for b in (_active_pre_dispatch_bullet(plan_dir, sid, rows),
                  _active_halt_bullet(plan_dir, sid, rows, sj.get_str(halt_map, sid))):
            if b:
                bullets.append(b)
    return bullets


def _decisions_section(plan_dir: Path) -> str:
    dec = _decision_file_bullets(plan_dir)
    chk = _checkpoint_answer_bullets(plan_dir)[:MAX_CHECKPOINT_BULLETS]
    if not dec and not chk:
        return ""
    header = "## Decisions\n\n"
    chosen = _pack_two_groups(dec, chk, MAX_DECISIONS_CHARS - len(header))
    return header + "\n".join(chosen) if chosen else ""


def _reduce_findings_file(path: Path) -> list[str]:
    latest: dict[str, tuple[tuple[int, int], dict[str, Any]]] = {}
    for idx, row in enumerate(_read_ndjson_rows(path)):
        if "kind" in row and sj.get_str(row, "kind") != "finding":
            continue
        fid, attempt = sj.get_str(row, "fid"), sj.get_int(row, "attempt")
        if not fid or not fid.strip() or attempt is None:
            continue
        if fid not in latest or (attempt, idx) >= latest[fid][0]:
            latest[fid] = ((attempt, idx), row)
    bullets: list[str] = []
    for fid, (_, row) in latest.items():
        status = sj.get_str(row, "status", "open") or "open"
        if status not in _OPEN_FINDING_STATES:
            continue
        sev, loc = sj.get_str(row, "severity", "") or "", sj.get_str(row, "file", "") or ""
        summary = (sj.get_str(row, "summary") or sj.get_str(row, "title")
                   or sj.get_str(row, "message") or sj.get_str(row, "description") or fid)
        bullets.append(
            f"- **[{status}]** {fid}{f' ({sev})' if sev else ''}{f' `{loc}`' if loc else ''}: {_collapse(summary)}"
        )
    return bullets


def _open_findings_bullets(plan_dir: Path) -> list[str]:
    vs_dir = plan_dir / "_verify_state"
    if not vs_dir.is_dir():
        return []
    return [b for p in sorted(vs_dir.glob("*findings.ndjson"), key=lambda p: p.name) for b in _reduce_findings_file(p)]


def _overlay_html_statuses(plan_dir: Path, statuses: dict[str, str]) -> None:
    html_path = plan_dir / "PLAN.html"
    try:
        html_states = ab.read_all_statuses(html_path.read_bytes().decode("utf-8")) if html_path.is_file() else {}
    except (OSError, UnicodeDecodeError, ValueError):
        return
    statuses.update({k: v for k, v in html_states.items() if isinstance(k, str) and isinstance(v, str)})


def _overlay_run_state_statuses(plan_dir: Path, statuses: dict[str, str]) -> None:
    state = _read_json_dict(plan_dir / "run_state.json")
    if state is None:
        return
    for key in ("sessions", "session_states", "statuses"):
        smap = sj.get_dict(state, key) or {}
        for sid, val in smap.items():
            if not isinstance(sid, str):
                continue
            st_str = val if isinstance(val, str) else (
                sj.get_str(val, "status") or sj.get_str(val, "state") if isinstance(val, dict) else None
            )
            if st_str:
                statuses[sid] = st_str
    halt = sj.get_dict(state, "halt")
    by = sj.get_str(halt, "by_session") if (halt and sj.get_bool(halt, "set") is True) else None
    if by and statuses.get(by) not in ("DONE", "WONTFIX"):
        statuses.setdefault(by, "BLOCKED")


def _current_session_statuses(plan_dir: Path) -> dict[str, str]:
    statuses: dict[str, str] = {}
    for row in _read_ndjson_rows(plan_dir / "run.ndjson"):
        if sj.get_str(row, "event") == "status_changed":
            aid, to_st = sj.get_str(row, "article"), sj.get_str(row, "to")
            if aid and to_st:
                statuses[aid] = to_st
    _overlay_html_statuses(plan_dir, statuses)
    _overlay_run_state_statuses(plan_dir, statuses)
    return statuses


def _format_call_value(value: Any) -> str:
    if isinstance(value, str):
        return _collapse(value)
    if isinstance(value, dict):
        parts = [v.strip() for k in ("decision", "summary", "question", "recommendation", "reason")
                 if (v := sj.get_str(value, k)) and v.strip()]
        if parts:
            return _collapse(" — ".join(parts))
    return ""


def _closeout_call_bullets(plan_dir: Path) -> list[str]:
    co_dir = plan_dir / "_closeouts"
    if not co_dir.is_dir():
        return []
    statuses = _current_session_statuses(plan_dir)
    bullets: list[str] = []
    for path in sorted(co_dir.glob("*.json"), key=lambda p: p.name):
        if _ARCHIVED_CLOSEOUT_RE.search(path.name):
            continue
        cur_state = statuses.get(path.stem)
        if cur_state not in _ACTIVE_CLOSEOUT_STATES:
            continue
        data = _read_json_dict(path)
        if data is None:
            continue
        for field, label in (("decision_brief", "decision brief"), ("owner_call", "owner call")):
            rendered = _format_call_value(data.get(field))
            if rendered:
                bullets.append(f"- **[{cur_state}]** {path.stem} {label}: {rendered}")
    return bullets


def _conflicts_section(plan_dir: Path) -> str:
    findings, calls = _open_findings_bullets(plan_dir), _closeout_call_bullets(plan_dir)
    if not findings and not calls:
        return ""
    header = "## Review Conflicts / Open Calls (pre-land-gate snapshot at PR creation)\n\n"
    sec_take = min(len(calls), max(MIN_CLOSEOUT_SLOTS, MAX_CONFLICT_ITEMS - len(findings)))
    pri_take = min(len(findings), MAX_CONFLICT_ITEMS - sec_take)
    chosen = _pack_two_groups(findings[:pri_take], calls[:sec_take], MAX_CONFLICTS_CHARS - len(header))
    return header + "\n".join(chosen) if chosen else ""


def render_plan_pr_body(plan_dir: str | Path, ctx: dict[str, Any] | None = None) -> str:
    """Render the uncensored plan PR body from on-disk artifacts (capped at 6,000 chars)."""
    pdir = Path(plan_dir)
    sections = [_intent_section(pdir, ctx), _decisions_section(pdir), _conflicts_section(pdir)]
    return _cap_body("\n\n".join(s for s in sections if s))


def check_repo_private(repo: str | None, cwd: str | Path) -> tuple[bool, str | None]:
    """Fail-closed repository visibility check via `gh repo view <repo> --json isPrivate`."""
    if not repo or not repo.strip():
        return False, "visibility_unverified"
    try:
        proc = subprocess.run(["gh", "repo", "view", repo, "--json", "isPrivate"], cwd=str(cwd),
                              capture_output=True, text=True, timeout=REPO_VIEW_TIMEOUT_S, check=False)
    except (OSError, subprocess.TimeoutExpired, UnicodeDecodeError):
        return False, "visibility_unverified"
    data = sj.load_dict(proc.stdout or "") if proc.returncode == 0 else None
    is_private = sj.get_bool(data, "isPrivate") if data is not None else None
    return (True, None) if is_private is True else (False, "public_repo" if is_private is False else "visibility_unverified")


def scan_body_egress(text: str, name: str = "pr-body.md") -> str | None:
    """Run egress.py's fail-closed text scanner; return None if cleared else reason_code."""
    try:
        hit = egress._text_hit(text, name)
    except Exception:  # noqa: BLE001 — fail closed on any scanner exception
        return "egress_error"
    return None if hit is None else ("egress_blocked" if "(gitleaks rule " in hit else "egress_error")


def clear_pr_body(body: str, repo: str | None, cwd: str | Path, *, scan_name: str = "pr-body.md") -> tuple[str, str | None]:
    """Enforce confirmed-private audience + fail-closed egress scan on the exact PR body."""
    is_private, vis_reason = check_repo_private(repo, cwd)
    if not is_private:
        return FALLBACK_BODY, vis_reason or "visibility_unverified"
    egress_reason = scan_body_egress(body, scan_name)
    return (FALLBACK_BODY, egress_reason) if egress_reason is not None else (body, None)


def log_fallback(
    route: str, reason_code: str, *, pr_url: str | None = None,
    pr_number: int | None = None, plan_dir: str | Path | None = None, stream: TextIO | None = None,
) -> dict[str, Any]:
    """Emit a structured fallback log entry carrying route, reason_code, and PR identifier."""
    record: dict[str, Any] = {
        "event": "pr_body_fallback", "route": route, "reason_code": reason_code,
        "pr_url": pr_url, "pr_number": pr_number,
    }
    if plan_dir is not None:
        try:
            rsi.log_event(plan_dir, "pr_body_fallback", route=route, reason_code=reason_code,
                          pr_url=pr_url, pr_number=pr_number)
        except OSError:
            pass
    if stream is not None:
        stream.write(json.dumps(record) + "\n")
    return record


def build_pr_body_with_status(
    plan_dir: str | Path, ctx: dict[str, Any] | None, repo: str | None = None,
) -> tuple[str, str | None]:
    """Build and egress-clear a plan PR body. Returns `(final_body, fallback_reason_or_none)`."""
    rendered = render_plan_pr_body(plan_dir, ctx)
    target_repo = repo or sj.get_str(ctx, "github_repo")
    cwd = sj.get_str(ctx, "plan_tree") or str(plan_dir)
    return clear_pr_body(rendered, target_repo, cwd, scan_name="pr-body.md")


def build_pr_body(plan_dir: str | Path, ctx: dict[str, Any] | None) -> str:
    """Return the cleared PR body (or fixed constant fallback) for `land_pr.py`."""
    return build_pr_body_with_status(plan_dir, ctx)[0]


def parse_pr_args(args: str) -> dict[str, Any]:
    """Exact token-parsing contract for `commands/pr.md` (`--fast` only when `tokens[0]`)."""
    text = (args or "").strip()
    try:
        tokens = shlex.split(text) if text else []
    except ValueError:
        tokens = text.split()
    if not tokens:
        action, mode, fast = "update", "direct", False
    elif tokens[0] == "--fast":
        action, mode, fast = "fast", "fast", True
    else:
        action, mode, fast = tokens[0], ("direct" if tokens[0] in _DIRECT_ACTIONS else "delegate"), False
    intent_file: str | None = None
    idx = 1
    while idx < len(tokens):
        tok = tokens[idx]
        if tok == "--intent-file" and idx + 1 < len(tokens):
            intent_file, idx = tokens[idx + 1], idx + 2
        elif tok.startswith("--intent-file="):
            intent_file, idx = tok.split("=", 1)[1] or None, idx + 1
        else:
            idx += 1
    return {
        "action": action, "mode": mode, "fast": fast, "intent_file": intent_file,
        "task_description": " ".join(f"Handle PR: {action}".splitlines()).strip(), "raw_tokens": tokens,
    }


def _extract_pr_url(output: str, repo: str | None) -> str | None:
    pattern = (rf"https://github\.com/(?i:{re.escape(repo)})/pull/\d+" if repo
               else r"https://github\.com/[^/\s]+/[^/\s]+/pull/\d+")
    matches = re.findall(pattern, output or "")
    return matches[-1] if matches else None


def _extract_pr_number(pr_url: str | None) -> int | None:
    m = re.search(r"/pull/(\d+)$", pr_url or "")
    return int(m.group(1)) if m else None


def publish_intent_pr(
    intent_file: str | Path, *, repo: str, title: str, head: str | None = None,
    base: str | None = None, cwd: str | Path = ".", route: str = "ship-tail-pr",
    log_stream: TextIO | None = None,
) -> dict[str, Any]:
    """Clear an intent-file PR body through the shared safety gate, run `gh pr create`,
    log any fallback with PR id, and ALWAYS remove the intent file in `finally:`."""
    intent_path = Path(intent_file)
    try:
        try:
            raw_text = intent_path.read_text(encoding="utf-8", errors="replace").strip()
        except OSError:
            raw_text = ""
        if raw_text:
            final_body, reason_code = clear_pr_body(_cap_body(raw_text), repo, cwd, scan_name="pr-intent-body.md")
        else:
            final_body, reason_code = FALLBACK_BODY, "intent_unreadable"
        cmd = ["gh", "pr", "create", "--repo", repo, "--title", title, "--body", final_body]
        cmd.extend(["--head", head] if head else [])
        cmd.extend(["--base", base] if base else [])
        try:
            proc = subprocess.run(cmd, cwd=str(cwd), capture_output=True, text=True, timeout=GH_CREATE_TIMEOUT_S, check=False)
            rc, out, err = proc.returncode, proc.stdout or "", proc.stderr or ""
        except (OSError, subprocess.TimeoutExpired, UnicodeDecodeError) as exc:
            rc, out, err = 1, "", str(exc)
        pr_url = _extract_pr_url(out, repo)
        pr_number = _extract_pr_number(pr_url)
        if reason_code is not None:
            log_fallback(route, reason_code, pr_url=pr_url, pr_number=pr_number, stream=log_stream)
        if rc != 0 or not pr_url:
            return {"ok": False, "returncode": rc, "pr_url": pr_url, "pr_number": pr_number,
                    "fallback_reason": reason_code, "stderr": err[:500], "stdout": out[:500]}
        return {"ok": True, "pr_url": pr_url, "pr_number": pr_number, "fallback_reason": reason_code, "body": final_body}
    finally:
        try:
            intent_path.unlink(missing_ok=True)
        except OSError:
            pass


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Shared PR body publication gate and arg parser.")
    ap.add_argument("--publish-intent-file")
    ap.add_argument("--repo")
    ap.add_argument("--head")
    ap.add_argument("--base")
    ap.add_argument("--title")
    ap.add_argument("--parse-pr-args")
    ap.add_argument("--cwd", default=".")
    ap.add_argument("--route", default="ship-tail-pr")
    ns = ap.parse_args(argv)
    if ns.parse_pr_args is not None:
        print(json.dumps(parse_pr_args(ns.parse_pr_args)))
        return 0
    if ns.publish_intent_file:
        if not ns.repo or not ns.title:
            ap.error("--publish-intent-file requires --repo and --title")
        res = publish_intent_pr(ns.publish_intent_file, repo=ns.repo, title=ns.title,
                                head=ns.head, base=ns.base, cwd=ns.cwd, route=ns.route, log_stream=sys.stderr)
        print(json.dumps(res))
        return 0 if res.get("ok") else 1
    ap.error("provide either --publish-intent-file or --parse-pr-args")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
