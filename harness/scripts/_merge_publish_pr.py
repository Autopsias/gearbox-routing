"""PR-lane publish-window state machine for scripts/merge_when_green.py (stdlib only)."""
from __future__ import annotations

import contextlib
import json
import subprocess
import sys
import uuid
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import _merge_publish_queue as mpq
import _merge_publish_window as mpw


class _ModProxy:
    def __init__(self, ns: dict[str, Any]) -> None:
        object.__setattr__(self, "_ns", ns)
    def __getattr__(self, key: str) -> Any:
        return self._ns[key]
    def __setattr__(self, key: str, val: Any) -> None:
        self._ns[key] = val
def _stop(mwg: Any, a: Any, repo: str, url: str, sha: str, why: str, code: int, waited: float, meta: dict[str, Any], dec: str = "NO MERGE") -> int:
    print(f"merge-when-green: {dec} {url}: {why}")
    mwg.log(repo, a.pr, sha, dec, why, waited, **meta)
    return code
def _uncertain(mwg: Any, a: Any, repo: str, url: str, sha: str, waited: float, why: str, meta: dict[str, Any]) -> int:
    print(f"merge-when-green: MERGE UNCERTAIN {url} at {sha}; {why}")
    mwg.log(repo, a.pr, sha, "MERGE UNCERTAIN", why, waited, **meta)
    return 5
def _queued_code(mwg: Any, a: Any, repo: str, url: str, sha: str, state: str, waited: float, meta: dict[str, Any]) -> int:
    if a.expect_base_sha:
        why = f"merge not confirmed, needs a person: GitHub reports {state} after the merge call, and a merge queue picks its own base, not {a.expect_base_sha[:12]}"
        return _stop(mwg, a, repo, url, sha, why, 1, waited, meta)
    print(f"merge-when-green: MERGE REQUESTED {url} at {sha}; GitHub reports {state}, not merged yet")
    mwg.log(repo, a.pr, sha, "MERGE REQUESTED", f"state {state} after the merge call", waited, **meta)
    return 4


def _check_pr(mwg: Any, a: Any, repo: str, sha: str, method: str, default: str, base_b: str, wdl: float, full: bool) -> tuple[str, Any]:
    try:
        with mpw._one_shot_gh(mwg, wdl):
            if full:
                expected = mwg.expected_workflows(repo, sha, a.pr)
                s2 = mwg.snapshot(repo, a.pr, expected)
                if not mwg.settled(s2):
                    return "loop", None
                strict = bool(getattr(a, "strict_required_checks", False))
                req_ctx = mwg.required_status_checks(repo, a.expect_base or s2["pr"].get("baseRefName") or default) if strict else []
                if refs := mwg.refusals(s2, default, method, sha, a.expect_base, req_ctx, strict):
                    return "refuse", refs
    except (TimeoutError, subprocess.TimeoutExpired, OSError):
        return "loop", None
    except (mwg.GhError, ValueError, KeyError) as exc:
        return "error", str(exc)
    return _check_base(mwg, a, repo, base_b, wdl)


def _check_base(mwg: Any, a: Any, repo: str, base_b: str, wdl: float) -> tuple[str, Any]:
    if not a.expect_base_sha:
        return "ok", None
    try:
        with mpw._one_shot_gh(mwg, wdl):
            moved = mwg.base_refusals(repo, {"pr": {"baseRefName": base_b}}, a.expect_base_sha)
    except (TimeoutError, subprocess.TimeoutExpired, OSError):
        return "loop", None
    except (mwg.GhError, ValueError, KeyError) as exc:
        return "error", str(exc)
    return ("refuse", ["base commit moved"]) if moved else ("ok", None)


def _attempt_write(mwg: Any, a: Any, repo: str, sha: str, method: str, wdl: float, *, guard: float = mpw.WINDOW_GUARD_S) -> tuple[str, Any]:
    if (tl := wdl - float(mwg._now()) - guard) <= 0:
        return "timeout", None
    try:
        r = mpw._gh_once(["pr", "merge", str(a.pr), "--repo", repo, "--match-head-commit", sha, method], min(120.0, tl))
    except (subprocess.TimeoutExpired, OSError):
        return "reconcile", False
    already_merged = r.returncode != 0 and "already merged" in (r.stderr or "").lower()
    if r.returncode != 0 and not already_merged:
        if "Base branch was modified" in r.stderr and not a.expect_base_sha and a.races < 2:
            return "retry", None
        if mwg.TRANSIENT.search(r.stderr):
            return "reconcile", False
        return "refused", f"gh pr merge {a.pr} failed: {r.stderr.strip()[:200]}"
    if (tl2 := wdl - float(mwg._now()) - guard) <= 0:
        return ("merged", "unknown") if already_merged else ("reconcile", True)
    try:
        v = mpw._gh_once(["pr", "view", str(a.pr), "--repo", repo, "--json", "state,mergeCommit"], min(120.0, tl2))
        if v.returncode != 0:
            return ("merged", "unknown") if already_merged else ("reconcile", True)
        d = json.loads(v.stdout)
        if d["state"] == "MERGED":
            return "merged", (d.get("mergeCommit") or {}).get("oid") or "unknown"
        return ("merged", "unknown") if already_merged else ("queued", d["state"])
    except (subprocess.TimeoutExpired, OSError, ValueError, KeyError):
        return ("merged", "unknown") if already_merged else ("reconcile", True)


def _read_amr(mwg: Any, a: Any, repo: str, d: dict[str, Any], deadline: float, before: Any) -> tuple[str, str]:
    if "autoMergeRequest" in d:
        amr_data: Any = d
    else:
        if float(mwg._now()) >= deadline:
            return "uncertain", "state unknown (deadline expired reading autoMergeRequest)"
        try:
            amr_data = json.loads(mwg.gh("pr", "view", str(a.pr), "--repo", repo, "--json", "autoMergeRequest", before=before))
        except (mwg.GhError, ValueError, KeyError, TimeoutError, subprocess.TimeoutExpired) as exc:
            return "uncertain", f"state unknown (autoMergeRequest unreadable: {exc})"
    if not isinstance(amr_data, dict) or "autoMergeRequest" not in amr_data:
        return "uncertain", "state unknown (autoMergeRequest missing or malformed)"
    auto_req = amr_data["autoMergeRequest"]
    if auto_req is None:
        return "loop", ""
    return ("queued", "") if (isinstance(auto_req, dict) and auto_req) else ("uncertain", "state unknown (autoMergeRequest malformed)")
def _reconcile_pr(mwg: Any, a: Any, repo: str, url: str, sha: str, waited: float, deadline: float, meta: dict[str, Any], accepted: bool) -> tuple[str, Any]:
    def _before() -> list[str]:
        return ["deadline expired"] if float(mwg._now()) >= deadline else []
    try:
        if float(mwg._now()) >= deadline:
            raise TimeoutError("deadline expired")
        d = json.loads(mwg.gh("pr", "view", str(a.pr), "--repo", repo, "--json", "state,mergeCommit", before=_before))
        state, msha = d["state"], (d.get("mergeCommit") or {}).get("oid") or "unknown"
    except (mwg.GhError, ValueError, KeyError, TimeoutError, subprocess.TimeoutExpired) as exc:
        if accepted:
            return "done", _queued_code(mwg, a, repo, url, sha, f"unknown ({exc})", waited, meta)
        return "done", _uncertain(mwg, a, repo, url, sha, waited, f"state unknown ({exc})", meta)
    if state == "MERGED":
        return "merged", msha
    if state == "OPEN" and not accepted:
        kind, why = _read_amr(mwg, a, repo, d, deadline, _before)
        if kind == "loop":
            return "loop", None
        if kind == "uncertain":
            return "done", _uncertain(mwg, a, repo, url, sha, waited, why, meta)
    if state != "OPEN":
        return "done", _stop(mwg, a, repo, url, sha, f"pull request is {state}", 1, waited, meta)
    return "done", _queued_code(mwg, a, repo, url, sha, state, waited, meta)


def _renew_and_write(mwg: Any, a: Any, repo: str, sha: str, method: str, base_b: str, slot: Any, wdl: float) -> tuple[str, Any]:
    if (rem := wdl - float(mwg._now()) - mpw.WINDOW_GUARD_S) <= 0:
        return "renew_fail", None
    try:
        ok = mpq.renew_slot(slot, now_fn=mwg._now, sleep_fn=mwg._sleep, deadline=min(wdl, float(mwg._now()) + rem))
    except (ImportError, OSError, ValueError) as exc:
        return "renew_error", str(exc)
    if not ok:
        return "renew_fail", None
    act, val = _check_base(mwg, a, repo, base_b, wdl)
    return _attempt_write(mwg, a, repo, sha, method, wdl) if act == "ok" else (act, val)


def _in_window(mwg: Any, a: Any, repo: str, sha: str, method: str, default: str, base_b: str, slot: Any, mrepo: str, wdl: float, full_prev: bool, t_dec: float) -> tuple[str, Any]:
    try:
        with mpw.hold_mutex(mrepo, wdl, slot=slot, now_fn=mwg._now, sleep_fn=mwg._sleep):
            if not a.no_land_wait and mwg.land_hold(repo):
                return "loop_b", None
            full = full_prev or float(mwg._now()) > t_dec
            act, val = _check_pr(mwg, a, repo, sha, method, default, base_b, wdl, full)
            if act != "ok":
                return act, val
            if getattr(a, "deadline_epoch", None) is not None and float(mwg._now()) >= a.deadline_epoch:
                return "refuse", ["deadline expired"]
            return _renew_and_write(mwg, a, repo, sha, method, base_b, slot, wdl)
    except mpw.QueueUnavailable as exc:
        return "unavailable", str(exc)
    except mpw.RenewError as exc:
        return "renew_error", str(exc)
    except mpw.MutexTimeout:
        return ("loop_c" if a.no_land_wait else "loop_b"), "mutex_timeout"
    except mpw.RenewFailed:
        return "renew_fail", None


def _re_decide(mwg: Any, a: Any, repo: str, sha: str, s: dict[str, Any], method: str, default: str, waited: float, deadline: float, step: str) -> tuple[str, str, dict[str, Any], str, str, float, list[str], bool]:
    if step == "a":
        rest = SimpleNamespace(**{**vars(a), "timeout": max(1, int(deadline - float(mwg._now())))})
        repo, sha, s, method, reasons, timed_out, default = mwg.decide(repo, rest)
        if not (reasons or timed_out or a.no_land_wait):
            w2, reasons, timed_out = mwg.land_gate(repo, a.pr, sha, method, default, a, deadline)
            waited += w2
        return repo, sha, s, method, default, waited, reasons, timed_out
    w2, reasons, timed_out = mwg.land_gate(repo, a.pr, sha, method, default, a, deadline) if (step == "b" and not a.no_land_wait) else (0.0, [], False)
    return repo, sha, s, method, default, waited + w2, reasons, timed_out
def _finish(mwg: Any, a: Any, repo: str, url: str, sha: str, default: str, waited: float, act: str, val: Any, meta: dict[str, Any]) -> int | None:
    if act == "merged":
        mwg.log(repo, a.pr, sha, "MERGE", "every check green", waited, **meta)
        print(f"merge-when-green: MERGED {url} as {val} (PR head {sha})")
        mwg.after_merge(repo, default)
        return 0
    if act == "retry":
        mwg.log(repo, a.pr, sha, "RETRY", "base branch was modified", waited, **{**meta, "publish_outcome": "retry"})
        print(f"merge-when-green: another merge changed {default} first; reading the pull request again", flush=True)
        return mwg.main(a.argv, a.races + 1)
    if act == "done":
        return int(val)
    if act == "queued":
        return _queued_code(mwg, a, repo, url, sha, str(val), waited, meta)
    if act == "refuse":
        return _stop(mwg, a, repo, url, sha, "; ".join(val), 1, waited, meta)
    if act in ("error", "refused"):
        why = f"merge call refused: {val}" if act == "refused" else f"error: {val}"
        return _stop(mwg, a, repo, url, sha, why, 3, waited, meta)
    if act == "timeout":
        return _stop(mwg, a, repo, url, sha, "timeout", 2, waited, {**meta, "publish_outcome": "timeout"})
    return None
def _step_ab(mwg: Any, a: Any, state: dict[str, Any], step: str, deadline: float, last_out: str, meta: Any) -> int | None:
    if step not in ("a", "b"):
        return None
    try:
        r, sh, s, m, d, w, reasons, to = _re_decide(mwg, a, state["repo"], state["sha"], state["s"], state["method"], state["default"], state["waited"], deadline, step)
    except (mwg.GhError, ValueError, KeyError, subprocess.TimeoutExpired) as exc:
        return _stop(mwg, a, state["repo"], state["url"], state["sha"], f"error: {exc}", 3, state["waited"], meta(last_out))
    state.update(repo=r, sha=sh, s=s, method=m, default=d, waited=w)
    if reasons or to:
        why = f"{'timeout: ' if to else ''}{'; '.join(reasons) or 'timeout'}"
        return _stop(mwg, a, r, state["url"], sh, why, 2 if to else 1, w, meta("timeout" if to else "acquired"))
    state["t_dec"], state["base_b"] = float(mwg._now()), (s.get("pr") or {}).get("baseRefName") or d
    return _stop(mwg, a, r, state["url"], sh, "timeout", 2, w, meta(last_out)) if float(mwg._now()) >= deadline else None
def _fallback_merge(mwg: Any, a: Any, state: dict[str, Any], deadline: float, meta_dict: dict[str, Any], step: str = "c") -> int:
    loops = 0
    while True:
        if float(mwg._now()) >= deadline or loops >= mpw.MAX_LOOP_BACKS:
            return _stop(mwg, a, state["repo"], state["url"], state["sha"], "timeout", 2, state["waited"], meta_dict)
        if (rc := _step_ab(mwg, a, state, step, deadline, meta_dict["publish_outcome"], lambda _o: meta_dict)) is not None:
            return rc
        if getattr(a, "deadline_epoch", None) is not None and float(mwg._now()) >= a.deadline_epoch:
            return _stop(mwg, a, state["repo"], state["url"], state["sha"], "deadline expired", 1, state["waited"], meta_dict)
        try:
            if a.expect_base_sha and mwg.base_refusals(state["repo"], state["s"], a.expect_base_sha):
                return _stop(mwg, a, state["repo"], state["url"], state["sha"], "base commit moved", 1, state["waited"], meta_dict)
        except (mwg.GhError, ValueError, KeyError, subprocess.TimeoutExpired) as exc:
            return _stop(mwg, a, state["repo"], state["url"], state["sha"], f"error: {exc}", 3, state["waited"], meta_dict)
        act, val = _attempt_write(mwg, a, state["repo"], state["sha"], state["method"], deadline, guard=0.0)
        if act == "reconcile":
            act, val = _reconcile_pr(mwg, a, state["repo"], state["url"], state["sha"], state["waited"], deadline, meta_dict, bool(val))
        if (rc := _finish(mwg, a, state["repo"], state["url"], state["sha"], state["default"], state["waited"], act, val, meta_dict)) is not None:
            return rc
        loops, step = loops + 1, "a"


def _queue_unavailable(mwg: Any, a: Any, state: dict[str, Any], own: str | None, deadline: float, meta: Any, why: Any) -> int:
    if own:
        return _stop(mwg, a, state["repo"], state["url"], state["sha"], f"publish ticket unusable: {why}", 2, state["waited"], meta("renew_failed"))
    print(f"merge-when-green: publish queue unavailable: {why}; merging without it", file=sys.stderr)
    # CI or a land hold may have changed during the queue wait: step "a" re-reads settled CI and land-hold first.
    return _fallback_merge(mwg, a, state, deadline, meta("unavailable"), step="a")


def _acquire_slot_or_stop(mwg: Any, a: Any, state: dict[str, Any], plan: str, own: str | None, qdir: Path, deadline: float, meta: Any) -> tuple[Any, int | None]:
    try:
        slot = mpq.acquire_slot(state["repo"], plan_slug=plan, own_ticket=own, poll_s=min(float(a.poll), 10.0), deadline=deadline, now_fn=mwg._now, sleep_fn=mwg._sleep, cancel_fn=mpw._make_cancel(mwg, a, state["repo"], state["base_b"], qdir, own))
        return slot, None
    except mpq.PublishQueueCancelled:
        return None, _stop(mwg, a, state["repo"], state["url"], state["sha"], "base commit moved", 3, state["waited"], meta("doomed"))
    except mpq.PublishQueueTimeout:
        return None, _stop(mwg, a, state["repo"], state["url"], state["sha"], "timeout", 2, state["waited"], meta("timeout"))
    except (ImportError, OSError, ValueError) as exc:
        return None, _queue_unavailable(mwg, a, state, own, deadline, meta, exc)


def _publish_loop(mwg: Any, a: Any, state: dict[str, Any], plan: str, own: str | None, qdir: Path, mrepo: str, deadline: float, meta: Any) -> int:
    loops, step, last_out = 0, "c", "timeout"
    while True:
        if float(mwg._now()) >= deadline or loops >= mpw.MAX_LOOP_BACKS:
            return _stop(mwg, a, state["repo"], state["url"], state["sha"], "timeout", 2, state["waited"], meta(last_out))
        if (rc := _step_ab(mwg, a, state, step, deadline, last_out, meta)) is not None:
            return rc
        slot, err_rc = _acquire_slot_or_stop(mwg, a, state, plan, own, qdir, deadline, meta)
        if err_rc is not None:
            return err_rc
        try:
            if own and not slot.passed_through:
                return _stop(mwg, a, state["repo"], state["url"], state["sha"], "publish ticket missing, replaced, or expired", 2, state["waited"], meta("renew_failed"))
            state["pub_wait"] += slot.waited_s
            wdl = min(deadline, slot.expires_at) if slot.expires_at is not None else deadline
            print(f"merge-when-green: publish-slot waited={round(slot.waited_s)}s ticket={slot.ticket_id}", flush=True)
            act, val = _in_window(mwg, a, state["repo"], state["sha"], state["method"], state["default"], state["base_b"], slot, mrepo, wdl, state["pub_wait"] > 0 or loops > 0, state["t_dec"])
        finally:
            with contextlib.suppress(OSError, ValueError):
                mpq.release_slot(slot)
        if act == "unavailable":
            return _queue_unavailable(mwg, a, state, own, deadline, meta, val)
        if act == "renew_error":
            return _stop(mwg, a, state["repo"], state["url"], state["sha"], f"publish slot renewal failed: {val}", 2, state["waited"], meta("renew_failed"))
        if act == "reconcile":
            act, val = _reconcile_pr(mwg, a, state["repo"], state["url"], state["sha"], state["waited"], deadline, meta("acquired"), bool(val))
        if act == "renew_fail" and own:
            return _stop(mwg, a, state["repo"], state["url"], state["sha"], "publish ticket missing, replaced, or expired", 2, state["waited"], meta("renew_failed"))
        if (rc := _finish(mwg, a, state["repo"], state["url"], state["sha"], state["default"], state["waited"], act, val, meta("acquired"))) is not None:
            return rc
        loops += 1
        last_out = "renew_failed" if act == "renew_fail" else (val or "timeout")
        step = "c" if act in ("renew_fail", "loop_c") else ("b" if act == "loop_b" else "a")


def publish_pr(mwg: Any, a: Any, repo: str, url: str, sha: str, s: dict[str, Any], method: str, default: str, waited: float, deadline: float) -> int:
    mwg = _ModProxy(mwg) if isinstance(mwg, dict) else mwg
    plan, own, aid = (getattr(a, "publish_plan", None) or "manual"), getattr(a, "publish_ticket", None), uuid.uuid4().hex[:12]
    state: dict[str, Any] = {"repo": repo, "url": url, "sha": sha, "s": s, "method": method, "default": default,
                             "waited": waited, "pub_wait": 0.0, "t_dec": float(mwg._now()),
                             "base_b": (s.get("pr") or {}).get("baseRefName") or default}
    mwg.log(repo, a.pr, sha, "PUBLISH_ATTEMPT_START", "entering publish queue", event="publish_attempt_start", attempt_id=aid, publish_plan=plan)

    def meta(out: str) -> dict[str, Any]:
        return {"attempt_id": aid, "publish_plan": plan, "publish_wait_seconds": round(state["pub_wait"], 3), "publish_outcome": out}

    if waited > 0 and float(mwg._now()) >= deadline:
        ext = float(mwg._now()) + 120.0
        deadline = min(ext, a.deadline_epoch) if getattr(a, "deadline_epoch", None) is not None else ext
    if not mpq.publish_queue_enabled():
        if own is not None:
            return _stop(mwg, a, repo, url, sha, f"publish ticket {own or '<empty>'} given but the publish queue is disabled (PLAN_EXECUTE_PUBLISH_QUEUE=0)", 2, waited, meta("renew_failed"))
        return _fallback_merge(mwg, a, state, deadline, meta("disabled"))
    try:
        _, qdir = mpw._setup_queue(repo)
    except (ImportError, OSError, RuntimeError, ValueError) as exc:
        return _queue_unavailable(mwg, a, state, own, deadline, meta, exc)
    return _publish_loop(mwg, a, state, plan, own, qdir, mpw.resolve_mutex_repo(repo), deadline, meta)
