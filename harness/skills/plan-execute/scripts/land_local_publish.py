"""Post-CI FIFO publish-window orchestration for the Local Lane (land_local.py)."""
from __future__ import annotations

import contextlib
import importlib.util
import subprocess
import sys
import uuid
from pathlib import Path

import auto_land as al
import land_pr_telemetry as lpt
import run_state_io as rsi

WINDOW_GUARD_S = 5.0


def _lpq():
    import land_publish_queue as lpq  # noqa: PLC0415
    return lpq
def _mpw():
    if (m := sys.modules.get("_merge_publish_window")) is not None:
        return m
    p = Path(__file__).resolve().parents[3] / "scripts" / "_merge_publish_window.py"
    spec = importlib.util.spec_from_file_location("_merge_publish_window", p)
    if spec is None or spec.loader is None:
        raise ImportError(f"land_local_publish: cannot load {p}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules["_merge_publish_window"] = mod
    spec.loader.exec_module(mod)
    return mod
def _safe_log(fn):
    try:
        fn()
    except Exception as exc:  # noqa: BLE001 — telemetry errors must never abort or drop a publish slot
        print(f"land-local: publish telemetry error (non-fatal): {exc}", file=sys.stderr)
def _rem(ll_mod, wdl, guard=WINDOW_GUARD_S):
    return min(ll_mod.LOCAL_PUSH_TIMEOUT_S, wdl - float(ll_mod._now()) - guard)
def _expired_or_retry(ll_mod, dl, msg):
    if dl - float(ll_mod._now()) - WINDOW_GUARD_S <= 0:
        raise ll_mod.Stop("publish-timeout", msg)
    return "renew_fail", None
def _read_land_hold(mpw, mrepo):
    try:
        return mpw._hh().mwg.land_hold(mrepo)
    except (ImportError, OSError, ValueError) as exc:
        raise mpw.QueueUnavailable(str(exc)) from exc
def _wait_land_hold(ll_mod, mpw, mrepo, dl, poll_s=2.0):
    if not mrepo:
        return
    while _read_land_hold(mpw, mrepo):
        now = float(ll_mod._now())
        if now >= dl:
            raise ll_mod.Stop("publish-timeout", f"land hold for {mrepo} stayed live past publish deadline.")
        ll_mod._sleep(min(poll_s, max(0.0, dl - now)))
def _can_retry_transient(ll_mod, plan_dir, kind, msg, retries, dl, *, auto):
    if not (auto and retries < al.MAX_TRANSIENT_RETRIES and al.is_transient_failure(kind, {}, msg)):
        return False
    if not al._charge_transient_retry(plan_dir, "land", retries + 1, kind, msg):
        return False
    delay = (1.0, 2.0)[min(retries, 1)]
    if dl is not None and float(ll_mod._now()) + delay >= dl:
        return False
    ll_mod._sleep(delay)
    return True
def _reconcile_push(ll_mod, plan_dir, ctx, base, merged, out, err, *, auto=False, push_retries=0, dl=None):
    """Reconcile a failed or timed-out push OUTSIDE the publish window (V5, V7, W7, X3)."""
    if ll_mod._published(ctx, merged):
        return "done"
    try:
        now = ll_mod._tip(ctx)
    except subprocess.TimeoutExpired as exc:
        raise ll_mod.Stop("fetch-failed", f"git fetch {ctx['remote']} {ctx['default']}: timed out") from exc
    if now != base:
        raise ll_mod._moved(ctx, base, now)
    msg = f"pushing {ctx['default']} to {ctx['remote']} failed: {(err or out)[:1000]}"
    if _can_retry_transient(ll_mod, plan_dir, "push-failed", msg, push_retries, dl, auto=auto):
        return "retry_push"
    raise ll_mod.Stop("push-failed", msg)
def _run_push_once(ll_mod, ctx, base, merged, timeout):
    try:
        return ll_mod.git(ll_mod._push_argv(ctx, base, merged), ctx["root"], timeout=timeout)
    except subprocess.TimeoutExpired:
        return 124, "", "git push timed out"
def _publish_local_ref_bounded(ll_mod, ctx, base, merged, rem, dl, *, guard=WINDOW_GUARD_S):
    try:
        ll_mod._publish_local_ref(ctx, base, merged, timeout=rem, deadline=dl, guard=guard)
    except TimeoutError as exc:
        raise ll_mod.Stop("publish-timeout", f"publish window expired before local ref update: {exc}") from exc
    except subprocess.TimeoutExpired as exc:
        raise ll_mod.Stop("publish-uncertain", f"local ref update of {ctx['default']} timed out; outcome uncertain: {exc}") from exc


def _tip_with_transient_retry(ll_mod, plan_dir, ctx, dl, *, auto=False):
    for fetch_retries in range(al.MAX_TRANSIENT_RETRIES + 1):
        if (rem := _rem(ll_mod, dl, guard=0.0)) <= 0:
            raise ll_mod.Stop("publish-timeout", "publish deadline reached before fetch.")
        try:
            return ll_mod._tip(ctx, timeout=rem, deadline=dl, guard=0.0)
        except TimeoutError as exc:
            raise ll_mod.Stop("publish-timeout", f"publish deadline reached during fetch: {exc}") from exc
        except subprocess.TimeoutExpired as exc:
            if float(ll_mod._now()) >= dl:
                raise ll_mod.Stop("publish-timeout", "publish deadline reached during fetch.") from exc
            msg = f"git fetch {ctx['remote']} {ctx['default']}: timed out"
            if not _can_retry_transient(ll_mod, plan_dir, "fetch-failed", msg, fetch_retries, dl, auto=auto):
                raise ll_mod.Stop("fetch-failed", msg) from exc
        except ll_mod.Stop as stop:
            if stop.kind != "fetch-failed" or not _can_retry_transient(ll_mod, plan_dir, "fetch-failed", stop.brief, fetch_retries, dl, auto=auto):
                raise
    raise ll_mod.Stop("fetch-failed", f"git fetch {ctx['remote']} {ctx['default']}: failed after retries")


def _publish_without_queue(ll_mod, plan_dir, ctx, base, merged, dl, *, auto=False):
    """Fallback single-shot publish when the queue is disabled or queue infra fails open (AR16, V8)."""
    for push_retries in range(al.MAX_TRANSIENT_RETRIES + 1):
        if (rem := _rem(ll_mod, dl, guard=0.0)) <= 0:
            raise ll_mod.Stop("publish-timeout", "publish deadline reached before local publish.")
        try:
            ll_mod._unchanged(plan_dir, ctx, deadline=dl, guard=0.0)
        except (TimeoutError, subprocess.TimeoutExpired) as exc:
            raise ll_mod.Stop("publish-timeout", f"publish deadline reached during local publish: {exc}") from exc
        if (now := _tip_with_transient_retry(ll_mod, plan_dir, ctx, dl, auto=auto)) != base:
            raise ll_mod._moved(ctx, base, now)
        if not ctx["remote"]:
            if (rem := _rem(ll_mod, dl, guard=0.0)) <= 0:
                raise ll_mod.Stop("publish-timeout", "publish deadline reached before local ref update.")
            _publish_local_ref_bounded(ll_mod, ctx, base, merged, rem, dl, guard=0.0)
            return
        try:
            ll_mod._unchanged(plan_dir, ctx, deadline=dl, guard=0.0)
        except (TimeoutError, subprocess.TimeoutExpired) as exc:
            raise ll_mod.Stop("publish-timeout", f"publish deadline reached during local publish: {exc}") from exc
        if (rem := _rem(ll_mod, dl, guard=0.0)) <= 0:
            raise ll_mod.Stop("publish-timeout", "publish deadline reached before git push.")
        rc, out, err = _run_push_once(ll_mod, ctx, base, merged, rem)
        if not rc or _reconcile_push(ll_mod, plan_dir, ctx, base, merged, out, err, auto=auto, push_retries=push_retries, dl=dl) == "done":
            return


def _preflight_in_window(ll_mod, plan_dir, ctx, base, wdl, dl, *, auto=False, fetch_retries=0):
    if _rem(ll_mod, wdl) <= 0:
        return _expired_or_retry(ll_mod, dl, "publish window expired before local publish.")
    try:
        ll_mod._unchanged(plan_dir, ctx, deadline=wdl)
    except (TimeoutError, subprocess.TimeoutExpired):
        return _expired_or_retry(ll_mod, dl, "publish window expired during preflight.")
    if (rem := _rem(ll_mod, wdl)) <= 0:
        return _expired_or_retry(ll_mod, dl, "publish window expired before fetch.")
    try:
        now_tip = ll_mod._tip(ctx, timeout=rem, deadline=wdl)
    except TimeoutError:
        return _expired_or_retry(ll_mod, dl, "publish window expired during fetch.")
    except subprocess.TimeoutExpired as exc:
        if dl - float(ll_mod._now()) - WINDOW_GUARD_S <= 0:
            raise ll_mod.Stop("publish-timeout", "publish window expired during fetch.") from exc
        msg = f"git fetch {ctx['remote']} {ctx['default']}: timed out"
        if auto and fetch_retries < al.MAX_TRANSIENT_RETRIES and al.is_transient_failure("fetch-failed", {}, msg):
            return "fetch_retry", msg
        raise ll_mod.Stop("fetch-failed", msg) from exc
    except ll_mod.Stop as stop:
        if stop.kind == "fetch-failed" and auto and fetch_retries < al.MAX_TRANSIENT_RETRIES and al.is_transient_failure("fetch-failed", {}, stop.brief):
            return "fetch_retry", stop.brief
        raise
    if now_tip != base:
        raise ll_mod._moved(ctx, base, now_tip)
    return "ok", None


def _renew_in_window(ll_mod, mpw, lpq, slot, wdl, dl):
    if (rem := _rem(ll_mod, wdl)) <= 0:
        return _expired_or_retry(ll_mod, dl, "publish window expired before renew.")
    renew_dl = min(wdl, float(ll_mod._now()) + rem)
    try:
        ok = lpq.renew_slot(slot, now_fn=ll_mod._now, sleep_fn=ll_mod._sleep, deadline=renew_dl)
    except (ImportError, OSError, ValueError) as exc:
        raise mpw.RenewError(str(exc)) from exc
    if not ok:
        return "renew_fail", None
    if (rem2 := _rem(ll_mod, wdl)) <= 0:
        return _expired_or_retry(ll_mod, dl, "publish window expired after renew.")
    return "ok", rem2


def _publish_in_window(ll_mod, mpw, lpq, plan_dir, ctx, base, merged, slot, wdl, dl, *, auto=False, fetch_retries=0):
    act, val = _preflight_in_window(ll_mod, plan_dir, ctx, base, wdl, dl, auto=auto, fetch_retries=fetch_retries)
    if act != "ok":
        return act, val
    if not ctx["remote"]:
        act, rem = _renew_in_window(ll_mod, mpw, lpq, slot, wdl, dl)
        if act != "ok":
            return act, rem
        _publish_local_ref_bounded(ll_mod, ctx, base, merged, rem, wdl, guard=WINDOW_GUARD_S)
        return "done", None
    if _rem(ll_mod, wdl) <= 0:
        return _expired_or_retry(ll_mod, dl, "publish window expired before second preflight.")
    try:
        ll_mod._unchanged(plan_dir, ctx, deadline=wdl)
    except (TimeoutError, subprocess.TimeoutExpired):
        return _expired_or_retry(ll_mod, dl, "publish window expired during second preflight.")
    act, rem = _renew_in_window(ll_mod, mpw, lpq, slot, wdl, dl)
    if act != "ok":
        return act, rem
    return "pushed", _run_push_once(ll_mod, ctx, base, merged, rem)


def _setup_queue_or_fallback(ll_mod, ctx):
    """Return `(mpw, lpq, repo_key, mode)` where mode is 'ok', 'disabled', or 'unavailable'."""
    try:
        lpq = _lpq()
        mpw = ll_mod._mpw()
        if not lpq.publish_queue_enabled():
            return None, None, None, "disabled"
        repo_key, qdir_ovr = lpq.resolve_queue_target(ctx["root"], github_repo=ctx.get("github_repo"))
        mpw._setup_queue(repo_key, queue_dir=qdir_ovr)
        return mpw, lpq, repo_key, "ok"
    except (ImportError, OSError, ValueError) as exc:
        print(f"land-local: publish queue unavailable: {exc}; publishing without it", file=sys.stderr)
        return None, None, None, "unavailable"


def _publish_attempt(ll_mod, mpw, lpq, repo_key, plan_dir, ctx, base, merged, st, mrepo, dl, *, auto=False, fetch_retries=0):
    acquired, aid = False, uuid.uuid4().hex[:16]
    _safe_log(lambda: rsi.log_event(plan_dir, "publish_attempt_start", attempt_id=aid, repo_key=repo_key, plan_slug=ctx["slug"]))
    try:
        with lpq.publish_slot(None, ctx["root"], plan_slug=ctx["slug"], github_repo=ctx.get("github_repo"),
                              deadline=dl, now_fn=ll_mod._now, sleep_fn=ll_mod._sleep) as slot:
            acquired = True
            phase = "disabled" if slot.disabled else ("passthrough" if slot.passed_through else "acquired")
            _safe_log(lambda: lpq.log_queue_event(plan_dir, phase, repo_key=slot.repo_key, ticket_id=slot.ticket_id,
                                                  plan_slug=ctx["slug"], attempt_id=aid, waited_s=round(slot.waited_s, 3)))
            if st is not None:
                _safe_log(lambda: lpt.add_publish_wait(st, slot.waited_s))
            wdl = min(dl, slot.expires_at) if slot.expires_at is not None else dl
            guard = (mpw.hold_mutex(mrepo, wdl, slot=slot, now_fn=ll_mod._now, sleep_fn=ll_mod._sleep)
                     if mrepo else contextlib.nullcontext())
            try:
                with guard:
                    if mrepo and _read_land_hold(mpw, mrepo):
                        return "retry", None
                    return _publish_in_window(ll_mod, mpw, lpq, plan_dir, ctx, base, merged, slot, wdl, dl, auto=auto, fetch_retries=fetch_retries)
            finally:
                if slot.owns_ticket:
                    held_s = round(max(0.0, float(ll_mod._now()) - slot.acquired_at), 3)
                    _safe_log(lambda: lpq.log_queue_event(plan_dir, "released", repo_key=slot.repo_key, ticket_id=slot.ticket_id,
                                                          plan_slug=ctx["slug"], attempt_id=aid, publish_outcome="acquired", held_s=held_s))
    except (mpw.MutexTimeout, mpw.RenewFailed):
        return "retry", None
    except mpw.RenewError as exc:
        raise ll_mod.Stop("publish-slot-expired", f"publish slot renewal failed: {exc}; nothing was published.") from exc
    except lpq.PublishQueueTimeout as exc:
        err_msg = str(exc)
        _safe_log(lambda: lpq.log_queue_event(plan_dir, "timeout", repo_key=repo_key, plan_slug=ctx["slug"], attempt_id=aid, publish_outcome="timeout", error=err_msg))
        raise ll_mod.Stop("publish-timeout", f"publish queue deadline reached: {err_msg}") from exc
    except mpw.QueueUnavailable as exc:
        print(f"land-local: publish queue unavailable: {exc}; publishing without it", file=sys.stderr)
        return "fallback", None
    except (ImportError, OSError, ValueError) as exc:
        if acquired:
            raise
        print(f"land-local: publish queue unavailable: {exc}; publishing without it", file=sys.stderr)
        return "fallback", None


def publish(ll_mod, plan_dir, ctx, base, merged, st=None, deadline=None, *, auto=False):
    """Move the default branch from `base` to `merged` inside the post-CI publish window, or park."""
    dl = deadline if deadline is not None else float(ll_mod._now()) + ll_mod.NET_TIMEOUT_S
    mpw, lpq, repo_key, mode = _setup_queue_or_fallback(ll_mod, ctx)
    if mode != "ok":
        return _publish_without_queue(ll_mod, plan_dir, ctx, base, merged, dl, auto=auto)
    mrepo = mpw.resolve_mutex_repo(ctx["mutex_repo"], ctx["root"]) if ctx.get("mutex_repo") else None
    push_retries = fetch_retries = loops = 0
    while loops <= mpw.MAX_LOOP_BACKS:
        if float(ll_mod._now()) >= dl:
            raise ll_mod.Stop("publish-timeout", "publish deadline reached before local publish.")
        try:
            _wait_land_hold(ll_mod, mpw, mrepo, dl)
        except mpw.QueueUnavailable as exc:
            print(f"land-local: publish queue unavailable: {exc}; publishing without it", file=sys.stderr)
            return _publish_without_queue(ll_mod, plan_dir, ctx, base, merged, dl, auto=auto)
        act, res = _publish_attempt(ll_mod, mpw, lpq, repo_key, plan_dir, ctx, base, merged, st, mrepo, dl, auto=auto, fetch_retries=fetch_retries)
        if act == "fallback":
            return _publish_without_queue(ll_mod, plan_dir, ctx, base, merged, dl, auto=auto)
        if act == "done":
            return None
        if act == "fetch_retry":
            if not _can_retry_transient(ll_mod, plan_dir, "fetch-failed", str(res), fetch_retries, dl, auto=auto):
                raise ll_mod.Stop("fetch-failed", str(res))
            fetch_retries += 1
            continue
        if act == "pushed" and res is not None:
            if not res[0]:
                return None
            if _reconcile_push(ll_mod, plan_dir, ctx, base, merged, res[1], res[2], auto=auto, push_retries=push_retries, dl=dl) == "done":
                return None
            push_retries += 1
        loops += 1
    raise ll_mod.Stop("publish-slot-expired", "publish slot or hold mutex could not be held; nothing was published.")
