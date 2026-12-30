"""LND-01 — the LAND RE-GATE (contract §4.4, §5.1b, §10.1).

Its own module for two reasons. The first is this repo's 500-LOC ratchet, which
``land_steps.py`` was one line under. The second is that the re-gate is the one
step with a CACHE, and a cache is exactly where a gate quietly stops gating:

**ONLY A PASS IS EVER CACHED.** Two measured defects, one root cause — a
verdict written to the cache before anyone asked what the verdict WAS:

* a whole-run cache keyed on ``(expected, plan_head, merge_sha)`` returned
  "continue" whenever a digest existed, so a land parked on a RED gate sailed
  through its own cache on the next invocation and reached the human-approval
  step;
* the same cache stored an INDETERMINATE result, so a gate that could not decide
  never ran again. Three ``run.py land`` invocations, one gate execution — and
  once the undecided condition cleared the land STILL parked, because nothing an
  operator controls invalidates that key. The park's own brief says "re-run
  ``run.py land``", and re-running could not clear it.

So the cache is PER GATE, it holds ARGV gates only, and it admits
``outcome == "pass"`` and nothing else. A failed or undecided argv gate re-runs
on every entry, which is the only behaviour under which the brief's own advice
("re-run `run.py land`") is true. A SKILL gate is not in it at all: its outcome
is recorded by ``land_record``, not run here, so replaying a stamped fail is
reporting the orchestrator's answer rather than replaying a stale run — and
another ``land-record`` overwrites it.

The pass cache is also what makes the skill-gate round trip affordable: an argv
gate resolved before the directive is not re-run after ``land-record``
(measured: one gate, two executions, one candidate — with the shipped 900 s
review gates that is a whole extra review of a tree that did not change).

§4.4 is why there is no skip at all: a clean textual merge does not imply a
working tree. One session renames a symbol, another adds a caller of the old
name, and git merges both without complaint.
"""

import hashlib
import json
import os
import time
from contextlib import nullcontext
from pathlib import Path

import auto_land as al
import gate_expect as gx
import gate_files
import gate_timing as gt
import land_at_land as lal
import land_carry as lc
import land_flaky as lfk
import land_gate_aux as lga
import land_gate_parallel as lgp
import land_record_only as lrc
import land_regate as lrg
import lease_guard as lg
import land_load as lld
import land_repair as lrp
import land_round as lrd
import land_short as lsh
import land_start as lsg
import land_state as lst
import remote_gate as rg
import manifest_io as mio
import queue_clock as qc
import review_context as rvs
import run_state_io as rsi
import ship_state_io as ssio
import shipping as shp
import verifier_park as vpk
import verify_pass as vp
from land_state import park, save

#: A gate that REFUSED on policy: under the Codex harness with no Claude-verifier
#: opt-in, no model may read this tree at all (`verifier_park.refusal`). It is an
#: indeterminate exit like any other, but it is not a TIMEOUT: it is deterministic
#: and identical on every retry, so none of `gate-indeterminate`'s documented
#: remedies (raise the timeout, narrow the scope, run it by hand) can move it.
#: Told apart here so it gets a park with a resolution path instead of one whose
#: own brief ("re-run `run.py land`") reproduces it.
ON_BOX = "on-box"
#: The two dispositions a human may record, taken from the SESSION-scope park
#: rather than re-spelled: `ack-checkpoint --session sNN --decision <x>` and
#: `land-verify --decision <x>` are the same two words at two scopes, and a second
#: copy of that vocabulary is a contract that drifts.
BLOCKED, VERIFIED_ON_BOX = sorted(vpk.DECISIONS)
DECISIONS = (BLOCKED, VERIFIED_ON_BOX)
#: Green-or-green-enough: what `_verdict` lets through. `verified-on-box` is NOT
#: `pass` anywhere else — it is its own outcome in §5.1c's digest, so the ack a
#: human later gives is bound to a digest that says a HUMAN cleared that gate.
_SETTLED = ("pass", VERIFIED_ON_BOX)
ON_BOX_PARK = "gate-on-box-verification"
BLOCKED_PARK = "gate-on-box-blocked"


def gate_cwd(declared, plan_tree, land_path):
    """Re-root a resolved gate cwd from the PLAN worktree into the LAND worktree,
    preserving its relative position (``<tree>/backend`` -> ``<land>/backend``).

    Returns None when it CANNOT — and the caller parks. Returning the declared
    path unmapped (the shape `plan_scope.gate_cwd` uses, where degrading is
    right) would run an arbitrary gate argv **in the operator's checkout**: the
    exact collision this isolation exists to prevent, and at the one moment the
    tree under test is supposed to be the merged candidate. Fail closed.
    """
    if not declared:
        return land_path
    # LEXICAL on the plan side: resolving `declared` would follow a plan-side
    # symlink and check a different land dir than the one the gate runs in.
    p = os.path.normpath(os.path.join(plan_tree, declared))
    roots = (os.path.normpath(plan_tree), os.path.realpath(plan_tree))
    rel = next((os.path.relpath(p, r) for r in roots if p == r or p.startswith(r + os.sep)), None)
    if rel is None:
        return None
    try:
        # Resolve the MAPPED dir too: a candidate `sub` that is a symlink out of
        # the land worktree passes the plan-side check and would run the gate there.
        mapped = (Path(land_path) / rel).resolve(strict=True)
        mapped.relative_to(Path(land_path).resolve(strict=True))
    except (ValueError, OSError):
        return None
    return str(mapped)


def _run_argv_gate(plan_dir, ctx, st, gid, g, cwd, log="", hold=True, timeout=None, lock=None):
    env = rvs.declared_env(g, plan_dir, "land", cwd)
    if rvs.BASE_ENV in (g.get("env_allowlist") or []):
        # §10.1's POST-COMMIT input. The land's surface is the RANGE
        # `<expected>..HEAD` — everything this land would add to the default
        # branch. `git diff HEAD` is forbidden in both phases: it excludes
        # untracked files entirely, so an all-new-files session produces an EMPTY
        # diff and passes every gate that reads it, exit 0, zero findings.
        env[rvs.BASE_ENV] = st["expected"]
    if rvs.EXCLUDE_ENV in (g.get("env_allowlist") or []):
        # §5.1b — "with `_plans/<plan-slug>/` excluded from the gate's file set".
        # The range above necessarily contains the record commit `step_record`
        # made one step earlier; on this repo's own plan that is PLAN.html
        # (222 KB), spec.json (107 KB), run.ndjson and every closeout —
        # machine-generated content nobody wrote and nobody can act on, and the
        # single likeliest way to push a reviewer into its indeterminate exit.
        # Keyed on the gate DECLARING the EXCLUDE var itself, so it reaches the
        # review gates and nothing else: an env var handed to every argv gate is
        # how PLAN_EXECUTE_REVIEW_BASE once leaked into code-review-gate's pytest
        # children. Keyed on SCOPE it was a silent no-op waiting to
        # happen — `review_context.declared_env` derives a scope from the SESSION
        # spec and there is no session called "land", so the land never sets
        # SCOPE at all. A gate that declared EXCLUDE but dropped the unused SCOPE
        # would have lost §5.1b entirely and handed the reviewer the whole record.
        env[rvs.EXCLUDE_ENV] = ",".join([f"{lst.ps.PLANS_DIR}/{ctx['slug']}", *lga.base_excludes(cwd, st["expected"])])
    t0 = time.monotonic()
    limit = lst.timeout_for(timeout or g.get("timeout", 1200))
    res = rg.execute(g, cwd, limit, env, plan_dir, "land", "land:" + ctx["slug"])
    wall_s = round(time.monotonic() - t0, 1)     # the brief's per-gate cost (Long gates)
    rc = res.get("returncode")
    # `indeterminate_exit` is DECLARED by all three shipped llm-review gates and
    # means "I could not decide", not "I found something". Collapsing it into
    # `fail` was measured in this repo as charging a TIMED-OUT review as a real
    # failure — and here it would also bake a false verdict into §5.1c's
    # gate_digest, so re-running to a genuine answer would change the digest and
    # invalidate the human's ack (§5.2). §5.1c's vocabulary has a third value for
    # exactly this, and `_verdict` treats it as NOT-green. The classification
    # itself is `ssio.argv_outcome`, shared with `verify`, because a TIMEOUT or
    # exec error (`returncode` None) is the MOTIVATING indeterminate case — and
    # scoring it `fail` here meant no timeout could ever reach the
    # `gate-indeterminate` park its own brief describes.
    verdict = ssio.argv_outcome(res, g.get("indeterminate_exit"))
    miss = None if verdict == "indeterminate" else gx.gate_miss(g, res)  # EXPECT, as verify
    outcome = "skipped" if verdict == "indeterminate" else "fail" if miss else verdict
    # A POLICY REFUSAL IS NOT A TIMEOUT. Both leave by `indeterminate_exit`, and
    # collapsing them sent a Codex-built plan into `gate-indeterminate`, whose
    # brief says "re-run `run.py land`" — which reproduces the identical exit 2,
    # because `verifier_park.refusal` is a decision about the SSOT and the harness,
    # not about how long anything took. `cause_in` reads the gate's OWN first
    # `VERIFIER:` line (None when there is no marker), so this cannot be faked by
    # a reviewer echoing the marker back in its findings.
    cause = vpk.cause_in(res.get("stdout") or "") if outcome == "skipped" else None
    out = (res.get("stderr") or "") + (res.get("stdout") or "")
    queue = lga.queue_line(out) if outcome == "skipped" else None   # names the slot holder
    rec = {"gate_id": gid, "queue_line": queue, "outcome": ON_BOX if cause else outcome, "cwd": cwd,
            "returncode": rc, "cause": cause, "wall_s": wall_s, "timed_out": bool(res.get("timed_out")),
            "limit_s": limit, **rg.meta(res),
            "short_review": lsh.short_review(out) if outcome == "skipped" and not cause else None,
            "log": lrp.write_log(ctx, gid + log, res),       # LND-03: the full output
            "findings_count": al.gate_findings_count(gid, g, outcome, out),
            "review": rvs.EXCLUDE_ENV in (g.get("env_allowlist") or []),
            "excerpt": gx.expect_excerpt(gid, miss, out[-4000:])}
    with (lock or nullcontext()):
        gt.log_run(plan_dir, "land" + log.replace(".", "-"), None, gid, wall_s, rec["outcome"], out, res)
        if hold and log != ".base":        # LND-12: every land-tree failure is recorded, and saved, now
            lfk.record(plan_dir, ctx, st, rec)
    return rec


def _verdict(plan_dir, ctx, st, results):
    """None when every gate SETTLED green; a park otherwise. Called on EVERY entry
    — including the cached one — so a red result can never age into a green.

    FOUR park kinds, because four different things need four different next
    actions from the operator, and one of them is not a defect at all:

      fail          -> `gate-failed`.
      blocked       -> `gate-on-box-blocked`: a human read the merged tree and
                       said no. Terminal until the candidate changes.
      on-box        -> `gate-on-box-verification`: no MODEL may read this tree,
                       so a human must. Has a recorded resolution (`land-verify`)
                       precisely because re-running cannot clear it.
      skipped       -> `gate-indeterminate`: the gate could not DECIDE (a timeout,
                       a reviewer that never answered). Re-running can clear it,
                       which is why its brief says so -- EXCEPT a short read
                       (`land_short`): the same surface reads short again.

    Ordered by severity of the answer, not by how it left: a real finding outranks
    a refusal, and a human's BLOCKED outranks a park still waiting on one.
    """
    by = {k: [r["gate_id"] for r in results if r["outcome"] == k]
          for k in ("fail", BLOCKED, ON_BOX, "skipped")}
    if not any(by.values()):
        return None
    excerpt = "\n\n".join(f"--- {r['gate_id']} ({r['outcome']}, rc={r.get('returncode')}) ---\n"
                           f"{r.get('excerpt', '')}" for r in results
                           if r["outcome"] not in _SETTLED)
    if by["fail"]:
        return park(plan_dir, ctx, st, "gate-failed",
                    f"LAND PARKED — the re-gate FAILED on the merged tree: {by['fail']}. Nothing "
                    "was pushed.\n\nA clean textual merge does not imply a working tree — one "
                    "session renames a symbol, another adds a caller of the old name, and the "
                    f"merge is silent. That is what this catches (§4.4).\n\n{excerpt}",
                    failed=by["fail"], undecided=by["skipped"])
    if by[BLOCKED]:
        return park(plan_dir, ctx, st, BLOCKED_PARK,
                    f"LAND PARKED — you recorded BLOCKED for {by[BLOCKED]} after reviewing the "
                    "merged tree on this box. Nothing was pushed and nothing is claimed about "
                    "the tree.\n\nThe plan branch, its worktree and this land worktree are all "
                    "untouched — no work is ever deleted by a park. Fix what you found on the "
                    f"plan branch and run `run.py land {plan_dir}` again: a new plan head is a "
                    "new candidate, and a disposition is bound to the candidate it judged, so "
                    "you will be asked again rather than held to this answer.",
                    blocked=by[BLOCKED])
    if by[ON_BOX]:
        return lga.park_on_box(plan_dir, ctx, st, by[ON_BOX], results, excerpt,
                               on_box_park=ON_BOX_PARK, verified_on_box=VERIFIED_ON_BOX, blocked=BLOCKED)
    short = {r["gate_id"]: r["short_review"] for r in results if r.get("short_review")}
    if short:
        return park(plan_dir, ctx, st, "gate-indeterminate",
                    lsh.brief(short, st["expected"], plan_dir) + excerpt,
                    undecided=by["skipped"], short_review=short)
    if stopped := qc.park_brief(results, plan_dir):
        return park(plan_dir, ctx, st, "gate-indeterminate", stopped[1] + excerpt, undecided=by["skipped"], cause=stopped[0])
    return park(plan_dir, ctx, st, "gate-indeterminate",
                f"LAND PARKED — the re-gate COULD NOT DECIDE: {by['skipped']} exited with its "
                "declared indeterminate code (a timeout, or a reviewer that never "
                "answered). Nothing was pushed and nothing is claimed about the merged "
                f"tree.\n\n{lga.queue_note(results)}Re-run `run.py land {plan_dir}` — an indeterminate gate is not a "
                "finding, and it is never counted as green.\n\n" + excerpt,
                undecided=by["skipped"])


def _gate_set_digest(gates):
    """A digest over the RESOLVED gate set — ids, kinds, argv, cwd, timeouts.
    In the cache key because keying only on the candidate meant a changed
    manifest gate list, or a changed registry entry, silently reused the previous
    verdict: the gates that produced the green were not the gates now declared.
    """
    # `env_allowlist` decides WHAT THE GATE REVIEWS (`_run_argv_gate` injects the review
    # BASE and EXCLUDE only when it declares them) and `timeout` whether the gate can reach
    # a verdict at all. `args`, a declared-null `expect` (it fails the gate; an omitted one does not), `queue_wait_max` and `path_bound` count only when declared,
    # so other gates keep their old key and a land in flight at a deploy re-runs nothing.
    blob = json.dumps([[gid, g.get("kind"), g.get("argv"), g.get("cwd"), g.get("skill"),
                        g.get("indeterminate_exit"), g.get("timeout"), sorted(g.get("env_allowlist") or []),
                        g.get("expect"), g.get("rerun_tests"), *([g["args"]] if "args" in g else []), *(["expect-null"] if "expect" in g and g["expect"] is None else []), *([k, v] if k in rg.CHECKED else v for k, v in rg.declared(g).items()),
                        *([k, g[k]] for k in ("queue_wait_max", "path_bound", "key_inputs") if g.get(k))]
                       for gid, g in gates], sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:16]


def _resolve_all(plan_dir, ctx, st, cover=True):
    """[(gate_id, descriptor)] for the plan's union PLUS every gate the candidate
    tree flags ``at_land`` (R2), sorted by id. A plan-declared gate keeps its own
    resolution UNLESS the candidate flags it ``at_land``: then the candidate's
    entry wins, because that is the definition CI will run on this tree, and the
    plan's copy may be stale. Raises StepResolveError or ``lal.Unreadable``."""
    flagged = dict(lal.at_land_gates(st["land_path"], ctx["plan_tree"]))
    gates = {gid: shp.resolve_gate(plan_dir, gid, None)      # only when no candidate entry
             for gid in lst.union_gates(mio.load_manifest(plan_dir)) if gid not in flagged}
    st["at_land"] = sorted(flagged)
    st["at_land_warning"] = lal.brief_note(st["land_path"], st["expected"], st["at_land"])
    gates.update(flagged)
    # A plan gate whose registry entry says `land_covered_by: <id>` does not run at
    # land when <id> is an at_land gate of this same land: that gate (the full
    # suite) already runs the same tests on the same merged tree. Only an at_land
    # gate can cover, and an at_land gate is never dropped, so a cover cannot
    # remove the check that does the covering. Both lanes (§19.3); `cover=False` lists
    # every gate, for `land_record_guard`. The tree is the plan's own code, so the cover's entry must be IDENTICAL
    # in a trusted registry (outer checkout OR origin at `expected`, so a stale outer
    # checkout behind origin/main does not void a cover the plan never touched).
    # Operator decision.
    outer, cand = shp.eval_gates(plan_dir), lal.registry(st["land_path"])
    orig = lal.origin_registry(st["land_path"], st["expected"])
    st["covered"] = {gid: c for gid, g in gates.items()
                     if cover and gid not in flagged and (c := g.get("land_covered_by")) in flagged
                     and cand.get(c) in (outer.get(c), orig.get(c))}
    # Both lanes: `-high` reviews the same merged tree, so its lower levels add only time. A
    # `-high` the plan itself rewrote covers nothing.
    st["covered"].update({gid: c for gid, c in lst.level_covered(gates, flagged).items()
                          if c not in flagged or cand.get(c) in (outer.get(c), orig.get(c))})
    return sorted((gid, _with_inputs(plan_dir, gid, g)) for gid, g in gates.items() if gid not in st["covered"])


def _with_inputs(plan_dir, gid, g):
    """The gate plus what decides its answer from OUTSIDE its registry entry and the tree, so
    `_gate_set_digest` keys on it (and `land_carry`, which compares that digest): the plan's
    land rule and a Codex harness, when the gate declares that variable, and the routing
    file (which names the model) for a review gate. A gate that uses none of them is returned
    as it was, so its saved key does not change."""
    allow, used = set(g.get("env_allowlist") or []), {}
    if rvs.RULE_ENV in allow and isinstance(rule := rvs.land_rule(plan_dir), str) and rule.strip():
        used["rule"] = rule.strip()
    if rvs.HARNESS_ENV in allow and rvs.land_harness(plan_dir) == rvs.CODEX:
        used["harness"] = rvs.CODEX
    if vp.is_review_gate(g):
        try:
            used["routing"] = hashlib.sha256(Path(vpk._ssot_path()).read_bytes()).hexdigest()
        except OSError:
            pass                                # no routing file: the gate itself says so
    return {**g, "key_inputs": used} if used else g


def _surface(st, ctx):
    """§10.1/§10.3 — what the re-gate is actually looking at, recorded.

    ``None`` means the file set could not be derived at all, which fails CLOSED:
    a gate that cannot read its own inputs and reports green is the silent pass
    `gate_files` exists to refuse. An honestly EMPTY set is not a pass either —
    it means this land adds nothing outside the plan's own record.
    """
    files = gate_files.changed_files(st["land_path"], st["expected"])
    if files is None:
        return None
    pathspec = f"{lst.ps.PLANS_DIR}/{ctx['slug']}"
    return [f for f in files
            if f != pathspec and not f.startswith(pathspec + "/")]


def _bare(rec):
    """A result WITHOUT its cache stamp: `gate_key` is bookkeeping, not a verdict."""
    return {k: v for k, v in rec.items() if k != "gate_key"}


def _cached_pass(st, gid, key):
    """An argv gate PASS this candidate already earned, or None.

    ``key`` is compared, never assumed: a record stamped with another candidate's
    key is a verdict about a different tree. And only ``pass`` is ever WRITTEN,
    so "cached" and "green" are the same word here by construction — which is the
    whole of findings 1 and 4.
    """
    rec = (st.get("argv_gates") or {}).get(gid)
    if rec and rec.get("gate_key") == key and rec.get("outcome") == "pass":
        return rec
    return None


def disposition(st, gid, key):
    """A HUMAN's recorded on-box disposition for this gate on THIS candidate, or None.

    ``key`` is compared exactly as ``_cached_pass`` compares it: a disposition is a
    statement about ONE merged tree, never a standing permission, so a record
    stamped with another candidate's key is not an answer about this one.

    Returned INSTEAD OF RUNNING THE GATE, and that is the point — the gate refused
    on policy, so running it again would only reproduce the refusal the human just
    resolved. It is also why this is checked before the pass cache: the two are
    mutually exclusive (only a `pass` is ever cached) and the refusal is the case
    that must not re-execute.
    """
    rec = (st.get("on_box_gates") or {}).get(gid)
    return rec if rec and rec.get("gate_key") == key else None


def rerun_alone(ctx, st, gid, g, rec):
    """LND-14 for the PR Lane: `land_load.retry` without a lease to renew (that lane holds none)."""
    return lld.retry(ctx, st, gid, g, rec, lease=False)


def _run_argv_step(plan_dir, ctx, st, gid, g, key, lock=None):
    """Run one argv gate that has no cached answer. Returns the gate's record, or
    a park directive (it has an ``action``): bad cwd, or the lease was lost."""
    guard = lock or nullcontext()
    cwd = gate_cwd(g.get("cwd"), ctx["plan_tree"], st["land_path"])
    if cwd is None:
        with guard:
            return park(plan_dir, ctx, st, "gate-cwd-outside-land",
                        f"LAND PARKED — gate {gid!r} declares cwd {g.get('cwd')!r}, which "
                        f"is missing from, or resolves outside, the land worktree {st['land_path']}. Running "
                        "it unmapped would execute the gate in the OPERATOR'S CHECKOUT — "
                        "the collision this isolation exists to prevent — and would gate "
                        "a tree that is not the candidate.")
    with guard:
        lost = lg.renew_or_park(plan_dir, ctx, st, f"before gate {gid}")
    if lost is not None:
        return lost
    with lst.path_deadline(g.get("path_bound")):        # QUEUE-01: one bound for the run and its re-run
        run_gate = lambda *a, **kw: _run_argv_gate(*a, lock=lock, **kw)  # noqa: E731
        rec = lld.retry(ctx, st, gid, g, lld.run_with_retry(plan_dir, ctx, st, gid, g, run_gate, cwd, lock=lock), lock=lock)
        rec = al.try_auto_on_box_claude(
            plan_dir, ctx, st, gid, cwd, rec,
            lambda: _run_argv_gate(plan_dir, ctx, st, gid, g, cwd, lock=lock), lock=lock)
    if gid == lgp.FIRST_GATE and "action" not in rec and rec["outcome"] == "fail":
        with guard:
            return park(plan_dir, ctx, st, "gate-failed",
                        "LAND PARKED — " + lgp.closeout_brief(plan_dir, rec), failed=[gid])
    if "action" not in rec and rec["outcome"] == "pass":
        # Only a green verdict is cached; saved at once so a crash or the skill round trip resumes free.
        with guard:
            al.clear_opted_in_on_box_hold(st, gid, cwd=cwd)
            st.setdefault("argv_gates", {})[gid] = {**rec, "gate_key": key, "full_at": lst.now()}
            st["gate_key"] = key
            save(plan_dir, ctx, st)
    return rec


def step_gate(plan_dir, ctx, st):
    """Run the plan's UNION of verify gates in the land worktree, on the exact
    tree that will be pushed (§5.1b: AFTER ``record-plan``, never before).

    Every gate's PASS is cached under ``(expected, plan_head, merge_sha,
    gate-set-digest)`` — the four inputs that decide WHAT is being gated. Nothing
    else is cached: a fail and an indeterminate both re-run, every entry, so the
    only way out of a red land is a green gate.
    """
    try:
        gates = _resolve_all(plan_dir, ctx, st)
    except lal.Unreadable as e:
        return park(plan_dir, ctx, st, "at-land-registry-unreadable",
                    f"LAND PARKED — a gate registry could not be read: {e}. Nothing was "
                    "pushed. An unreadable registry could hide an `at_land` gate, so land "
                    f"refuses rather than drop it. Fix the file, then run `run.py land {plan_dir}`.",
                    registry_error=str(e))
    except shp.StepResolveError as e:
        return park(plan_dir, ctx, st, "gate-unresolvable",
                    f"LAND PARKED — a verify gate does not resolve ({e.reason}): {e}. A gate "
                    "that cannot run is never counted green — an unlaunchable gate and a "
                    "passing one are the same exit code.")
    set_key = _gate_set_digest(gates)
    key = f"{st['expected']}:{st.get('plan_head')}:{st.get('merge_sha')}:{set_key}"
    if (early := lrg.precheck(plan_dir, ctx, st, key, gates=gates)) is not None:
        return early                    # main's new tests, red: the long gates never start
    if st.get("gate_key") != key:
        # The key is written WITH the reset (or carry or reuse), and saved, before any park below:
        # left stale, `land_record` would stamp a verdict with the OLD key. R6 §17.1: a main move
        # keeps what `land_carry` or `land_regate` allows; anything else empties all three tables.
        lrg.apply_or_reuse(plan_dir, ctx, st, gates, key, set_key)
    lsg.settle(plan_dir, st)        # LND-13: start_pending ends with its session only
    surface = _surface(st, ctx)
    st["files_examined"] = None if surface is None else len(surface)
    if surface is None:
        return park(plan_dir, ctx, st, "gate-surface-unreadable",
                    f"LAND PARKED — the re-gate's file set could not be derived in "
                    f"{st['land_path']} (§10.1). A check that cannot read its inputs and "
                    "reports green is the silent pass this refuses.")
    if not surface:
        return park(plan_dir, ctx, st, "gate-empty-surface", lrc.brief(plan_dir, ctx))
    if lrd.note_round_start(plan_dir, ctx, st, key):
        save(plan_dir, ctx, st)
    results, ran, early_out, decisions = lga.run_with_decisions(
        lgp, gates,
        skill_handler=lambda gid, g: lgp.skill_directive(plan_dir, ctx, st, gid, g, key, len(surface)),
        cached_lookup=lambda gid: disposition(st, gid, key) or _cached_pass(st, gid, key),
        run_one=lambda gid, g, lock: _run_argv_step(plan_dir, ctx, st, gid, g, key, lock=lock),
        bare=_bare)
    if early_out is not None:
        return early_out
    lc.drop_unsettled(plan_dir, ctx, st, [r["gate_id"] for r in results
                                          if r["outcome"] not in _SETTLED], key)
    st.update({"gate_key": key, "gates_key": key, "gates": results, "gate_digest": lst.gate_digest(results)})
    save(plan_dir, ctx, st)
    import land_phase2 as lp2  # noqa: PLC0415
    rsi.log_event(plan_dir, "plan_land_regate", session_ids=[], slug=ctx["slug"],
                  gates=len(results), executed=ran, gate_digest=st["gate_digest"],
                  files_examined=st.get("files_examined"),
                  gate_decisions=decisions, switch_mode=lp2.mode(),
                  failed=[r["gate_id"] for r in results if r["outcome"] != "pass"])
    # LND-03: a red re-gate the plan can repair gets a repair session, not a park.
    # LND-12: a green one still parks while a check that failed on it is held.
    out = (lrp.repair(plan_dir, ctx, st, results, gates) or _verdict(plan_dir, ctx, st, results)
           or lfk.flake_hold(plan_dir, ctx, st))
    return out or lsg.green(plan_dir, ctx, st, lfk.unrepaired(ctx, st))
