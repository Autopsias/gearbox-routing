"""LND-01 — the land stage's RUNTIME state, its context, and §5.1c's digest.

Split out of ``land.py`` because this repo's ``pre-commit`` runs
``check_file_sizes.py --staged`` with a 500-LOC default and BLOCKS a commit that
grows a file past its baseline — the same measured constraint that split
``plan_hooks.py`` out of ``plan_worktree.py``. The split is also the import
spine: ``land_steps`` and ``land`` both depend on this, and this depends on
neither, so there is no cycle to unpick later.

**Land state is RUNTIME, not RECORD (§8.d/§8.e).** It lives in
``$GIT_COMMON_DIR/plan-state/<slug>/land.json``, outside every working tree.
Under ``_plans/`` a neighbouring schema-6 plan's repo-wide ``git add -A`` would
sweep a half-written approval record into a commit mid-land, and a merge
resolving ``--theirs`` could delete it. The approval is a decision input, and
§8.e's invariant is that every decision input is RUNTIME.
"""

import hashlib
import json
import os
import re
import subprocess
import threading
import time
from contextlib import contextmanager
from pathlib import Path

import land_round as lrd
import plan_scope as ps
import plan_worktree as pwt
import run_state_io as rsi
import ship_state_io as ssio
import worktree as wt
from worktree import git

LAND_TIMEOUT = 1800
MAX_RESYNC = 3                      # §4.5 — bounded, then a human
STATE_FILE = "land.json"
PLAN_LANDS_REF = "refs/plan-lands"  # §4.8 — a ref that is NOT a branch


def now():
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def load1():
    try:
        return round(os.getloadavg()[0], 2)
    except OSError:
        return None


# R7 §18.4 — the ONE phase-2 clock (time.monotonic). Set by `land_phase2.enter` only in
# `on`, cleared by `leave`. It lives here because every module that runs a phase-2
# operation already imports this one (land_gate gets no new line, s04).
_PHASE2_DEADLINE = {}


def remaining():
    """Seconds left before the phase-2 deadline, never below 0; None outside phase 2."""
    end = _PHASE2_DEADLINE.get("at")
    return None if end is None else max(0.0, end - time.monotonic())


# QUEUE-01 — the ci-check path deadline: remote attempt, local fallback and targeted re-run share it.
# Thread-local so parallel land gates never overwrite or clear each other's path bound.
_PATH_DEADLINE = threading.local()


def _path_at():
    return getattr(_PATH_DEADLINE, "at", None)


@contextmanager
def path_deadline(seconds):
    """Bound everything inside to ``seconds`` from now; no bound when ``seconds`` is falsy."""
    prev = _path_at()
    if seconds:
        _PATH_DEADLINE.at = time.monotonic() + seconds
    try:
        yield
    finally:
        _PATH_DEADLINE.at = prev


def cut():
    """``(monotonic deadline, cause)`` of the nearest open deadline, or ``(None, None)``."""
    ends = [(at, c) for at, c in ((_PHASE2_DEADLINE.get("at"), "phase2-deadline"),
                                  (_path_at(), "ci-check-path-bound")) if at is not None]
    return min(ends) if ends else (None, None)


def timeout_for(t):
    """``t`` cut to the time left in a phase-2 window and before the path deadline, else unchanged."""
    path = _path_at()
    left = [x for x in (remaining(), None if path is None else max(0.0, path - time.monotonic())) if x is not None]
    return min(t, *left) if left else t


def rev(cwd, expr):
    rc, out, _ = git(["rev-parse", "--verify", "--quiet", expr], cwd)
    return out if rc == 0 and out else None


def range_files(cwd, base, head="HEAD"):
    """``<base>..<head>`` as a path list, or **None when git could not answer**.

    ``-z`` is normative (§10.2): it is the only form that survives paths
    containing spaces, quotes or newlines without git's own quoting. None (not
    ``[]``) on failure for the same reason ``gate_files.range_files`` returns it:
    the §5.1a stray-pathspec refusal reads this, and an empty list on a git error
    fails OPEN — "git errored" and "no stray paths" must never be the same
    answer. Callers park on None. ``--no-renames`` lists both sides of a move:
    a renamed file is a changed file (a moved flaky test clears its hold), and the
    §5.1a check only gets stricter.
    """
    rc, out, _ = git(["diff", "--name-only", "--no-renames", "-z", f"{base}..{head}"], cwd,
                     strip=False)
    return None if rc != 0 else [p for p in out.split("\0") if p]


def conflicted(cwd):
    rc, out, _ = git(["diff", "--name-only", "--diff-filter=U", "-z"], cwd, strip=False)
    return [] if rc != 0 else [p for p in out.split("\0") if p]


def merge_in_progress(cwd):
    """Is a merge half-finished in ``cwd``? (``MERGE_HEAD`` exists.)

    This is the state a process KILLED mid-merge leaves behind, and it is not the
    same thing as a conflict: git can be interrupted between writing the index and
    writing the commit with nothing conflicted at all. Told apart, because the
    recovery differs — a conflict is resolved, an interrupted clean merge is
    concluded or aborted — and because a park that reports "0 conflicted paths"
    reads like a bug.
    """
    rc, out, _ = git(["rev-parse", "--git-path", "MERGE_HEAD"], cwd)
    return rc == 0 and (Path(cwd) / out).exists()


def git_alive(pid):
    """Is ``pid`` a running git process? (``ps`` exits non-zero for a dead pid.)

    The ``git`` name check stops a recycled pid from reading as our merge. A
    false "alive" only parks; it never lets a land walk on."""
    p = subprocess.run(["ps", "-o", "comm=", "-p", str(pid)], capture_output=True, text=True)
    return p.returncode == 0 and "git" in p.stdout


def porcelain(cwd):
    return git(["status", "--porcelain"], cwd, strip=False)[1]


def hidden(cwd):
    """Tracked paths that `git status` never reports: skip-worktree (`S`) or assume-unchanged (lower case).
    A gate reads the file on disk, and the push takes the committed one. A failed listing counts as hidden."""
    rc, out, err = git(["ls-files", "-v", "-z"], cwd, strip=False)
    if rc:
        return [f"(git ls-files failed: {err.strip()[:200]})"]
    return [e[2:] for e in out.split("\0") if e and (e[0] == "S" or e[0].islower())]


# --------------------------------------------------------------------------
# State + context
# --------------------------------------------------------------------------
def state_path(root, slug):
    return pwt.plan_state_dir(root, slug) / STATE_FILE


def load(plan_dir, ctx=None):
    ctx = ctx or context(plan_dir)
    return None if ctx is None else ssio.read_json_with_bak(state_path(ctx["root"], ctx["slug"]))


def save(plan_dir, ctx, st):
    """DURABLE (fsync + ``.bak``), and called after EVERY step — that is what makes
    a crash mid-land resume rather than restart."""
    st["updated_at"] = now()
    ssio.durable_write_json(state_path(ctx["root"], ctx["slug"]), st)
    return st


def writable_remotes(root, *, run_git=git):
    """Exclude fetch-only remotes explicitly disabled for all pushes."""
    remotes = []
    for name in run_git(["remote"], root)[1].split():
        rc, out, *_ = run_git(["remote", "get-url", "--push", "--all", name], root)
        urls = out.splitlines()
        if rc or not urls or any(not url.startswith("DISABLED://") for url in urls):
            remotes.append(name)
    return remotes


def context(plan_dir):
    """Everything the protocol needs about this plan, or None when it is not an
    isolated plan in a git checkout (§6's version gate, or §7.2's non-git target).

    ``default`` is READ from the claim, never re-derived: §4.0 resolves the
    default branch ONCE at ``begin`` and records it, so a repo whose default is
    ``trunk`` or ``master`` needs no change anywhere in this protocol.

    ``resource`` is built from ``wt.repo_root`` — i.e. ``git rev-parse
    --show-toplevel`` — and NOTHING ELSE, because the repo lease is keyed on that
    string. Two spellings of one repo (``/var/...`` and its resolved
    ``/private/var/...`` on macOS) slug to two DIFFERENT lock files and both
    "acquire" it, which is precisely the `same file? False` defect s03b measured
    and s02's repo-scoped lease exists to close. Measured again 2026-08-22 in
    this session's own fixture, which held the lease under the unresolved
    spelling and did not exclude a land at all.
    """
    plan_dir = Path(plan_dir).resolve()
    root = wt.repo_root(plan_dir)
    if root is None:
        return None
    claim = ps.claim(plan_dir)
    branch = claim.get("branch")
    if not branch:
        return None
    default = claim.get("default_branch") or claim.get("base_branch")
    # `origin` when it exists; otherwise the SOLE remote. An upstream-only repo
    # treated as "no remote" was measured landing nothing: no fetch, no push, a
    # durable local ref only — and a brief reporting a shipped land that never
    # left the machine. Multiple remotes with no `origin` stay None and carry
    # `remote_ambiguous`, which `land._preflight` parks: guessing a push target
    # is worse than refusing one.
    remotes = writable_remotes(root)
    remote = "origin" if "origin" in remotes else (remotes[0] if len(remotes) == 1 else None)
    return {"plan_dir": str(plan_dir), "root": root, "slug": pwt.plan_slug(plan_dir),
            "branch": branch, "plan_tree": claim.get("path"), "default": default,
            "remote": remote, "resource": f"git:{root}",
            "remote_ambiguous": remotes if remote is None and len(remotes) > 1 else None,
            "upstream": f"{remote}/{default}" if remote else default}


def new_state(ctx):
    return {"plan_slug": ctx["slug"], "branch": ctx["branch"],
            "default_branch": ctx["default"], "remote": ctx["remote"],
            "state": "syncing", "created_at": now()}


# --------------------------------------------------------------------------
# §5.1c — the canonical gate digest
# --------------------------------------------------------------------------
#: The leveled reviewer families. Within one family a higher level reviews the
#: SAME surface at greater depth, so at land the highest declared level subsumes
#: the lower ones. Deterministic gates are never collapsed — each tests
#: something different.
_LEVELED = ("llm-review", "cross-family-review")
_LEVELS = ("low", "medium", "high")


def union_gates(manifest):
    """Every gate id any session declares, deduplicated and sorted (§4.4's
    "the plan's union of verify gates") — keeping only the HIGHEST declared
    level per leveled reviewer family.

    Measured on the cross-family-review-gate plan's land: the union
    held `llm-review-low` AND `llm-review-medium`, both ran over the identical
    25–30-file merged surface on all four regate rounds, and the low ledger
    never recorded a finding. A lower level of the same reviewer over the same
    surface is duplicate spend, not extra coverage.
    """
    ids = set()
    for s in manifest.get("sessions", []):
        ids.update((s.get("verify") or {}).get("gates") or [])
    for fam in _LEVELED:
        declared = [lvl for lvl in _LEVELS if f"{fam}-{lvl}" in ids]
        for lvl in declared[:-1]:
            ids.discard(f"{fam}-{lvl}")
    return sorted(ids)


def level_covered(gates, flagged):
    """{gate_id: covering gate_id} at land: a lower review level whose command is the `-high`
    gate's but for level and time limit, over the same surface and rules. Never an at_land gate."""
    def same(g):
        argv = [re.sub(r"--(level|timeout)[ =]\S+", "", a) for a in g.get("argv") or []]
        return (g.get("kind"), argv, os.path.realpath(g.get("cwd") or "."), sorted(g.get("env_allowlist") or []),
                g.get("indeterminate_exit"), g.get("expect"), g.get("rerun_tests"))

    return {f"{fam}-{lvl}": f"{fam}-high" for fam in _LEVELED for lvl in _LEVELS[:-1]
            if f"{fam}-{lvl}" in gates and f"{fam}-{lvl}" not in flagged
            and f"{fam}-high" in gates and same(gates[f"{fam}-{lvl}"]) == same(gates[f"{fam}-high"])}


def gate_digest(results):
    """§5.1c, VERBATIM: the ``(gate_id, outcome, findings_count)`` triples, sorted
    by ``gate_id`` byte-wise ascending, JSON with sorted keys and no whitespace,
    SHA-256, lowercase hex.

    Timestamps, durations, machine names and free-text finding bodies are
    DELIBERATELY excluded — they change between two runs that reached the same
    verdict, and including them would make every re-gate look like a changed
    result, which would fire §5.2's invalidation on every unattended re-sync.

    This is pinned in ONE place because an undefined digest is not a binding: two
    implementations would compute different digests for the same land, and §5.2's
    invalidation would be unenforceable.
    """
    rows = sorted(({"gate_id": r["gate_id"], "outcome": r["outcome"],
                    "findings_count": int(r.get("findings_count") or 0)}
                   for r in results), key=lambda r: r["gate_id"].encode())
    blob = json.dumps(rows, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(blob).hexdigest()


# Every rejection shape that means "the default branch moved under you" and is
# therefore RE-SYNCABLE under §4.5's bound. The last two were MEASURED here on
# 2026-08-22 and are why this is a list rather than the two strings §4.5 quotes:
# when a competing lander advances the ref *inside* our push window, the CAS is
# refused by the RECEIVING end, which words it completely differently —
#   remote: error: cannot lock ref 'refs/heads/main': is at <sha> but expected <sha>
#   ! [remote rejected] HEAD -> main (failed to update ref)
# — and matching only `fetch first`/`stale info` classified that as a hard
# failure. The land parked on a rejection whose entire meaning is "re-sync".
_RESYNCABLE = ("fetch first", "stale info", "non-fast-forward",
               "cannot lock ref", "failed to update ref")


def is_stale(text):
    low = (text or "").lower()
    return any(sig in low for sig in _RESYNCABLE)


def candidate(st):
    """The revision the human is asked to approve, and the exact set §5.1d
    re-compares immediately before the merge and again before the push.

    ``merge_sha`` is IN the set, and its absence was a live defect (found
    2026-08-23): the brief showed the merge commit, ``land.land_ack`` recorded it
    into the ack, and nothing ever compared it. ``step_worktree`` rebuilds the
    merge whenever the land worktree is gone — an operator removing it by hand is
    a case ``land_push.already_landed`` treats as ordinary — and that path skips
    the teardown branch that pops ``merge_sha``, so the rebuild produced a NEW
    merge commit (same parents, new committer timestamp) while ``plan_head``,
    ``main_head`` and ``gate_digest`` all stayed put. The triple still matched and
    a merge no human had seen was pushed to the default branch under an ack
    granted for a different one. Approving a merge means approving THAT merge.

    The other rebuild trigger, ``merged_plan_head != plan_head``, was already
    safe: ``plan_head`` itself moved, so the ack no longer matched (under R6
    ``step_gate`` now re-binds it on carry or moves it to ``invalidated_from``).
    """
    return {"plan_head": st.get("plan_head"), "main_head": st.get("expected"),
            "gate_digest": st.get("gate_digest"), "merge_sha": st.get("merge_sha")}


def invalidate_stale_ack(st):
    """§5.1d's FIRST comparison point, which under R6 (§17.1, "The ack, in order")
    clears NOTHING: whether a moved candidate keeps the ack is decided once, by
    `land_carry.decide` inside `step_gate`, which re-binds it on a carry and moves
    it to ``invalidated_from`` on a reset. An ack `step_gate` did not re-bind never
    matches `step_ack`'s full comparison, so leaving it here cannot push on it.

    Returns False: it never clears an ack.
    """
    return False


# --------------------------------------------------------------------------
# Parking — every refusal in §4 ends here
# --------------------------------------------------------------------------
NOTICE_FILE = "LAND_NOTICE.txt"


def write_notice(plan_dir, brief):
    """Put the brief where a human can actually READ it.

    Every decision surface in this codebase already does this — `run.py` prints
    `HALT_NOTICE.txt` as raw text ABOVE the JSON, and replan briefs are rendered
    into it — for a reason: `_out` is `json.dumps`, so §4.6's "verbatim and
    copy-pasteable" recovery block reaches the operator as
    `"...\n  cd /path\n  git merge --abort\n..."` on one line. The land is the
    one place a human authorises an irreversible write to the shared default
    branch; it is the last place that should be unreadable.
    """
    try:
        (Path(plan_dir) / NOTICE_FILE).write_text((brief or "").rstrip() + "\n")
    except OSError:
        pass                      # best-effort: the state file still has the brief


def clear_notice(plan_dir):
    """Remove the notice. A notice a commit already tracks (several old plans carry one) is put back
    to its committed text instead: deleting it would leave a deletion in the checkout's status."""
    notice = Path(plan_dir) / NOTICE_FILE
    if notice.parent.is_dir() and git(["ls-files", "--error-unmatch", "--", NOTICE_FILE], notice.parent)[0] == 0:
        git(["checkout", "--", NOTICE_FILE], notice.parent)
    else:
        notice.unlink(missing_ok=True)


#: Parks that mean "a gate said red" (not `gate-indeterminate`: it could not decide).
RED_KINDS = ("gate-failed", "gate-flaky", "gate-inherited", "gate-base-differs")


def park(plan_dir, ctx, st, kind, brief, **extra):
    if kind in RED_KINDS:            # land_cost.check reads this: red twice on one head
        head = rev(plan_dir, ctx["branch"])
        st["red_parks"] = int(st.get("red_parks", 0)) + 1 if st.get("red_head") == head else 1
        st["red_head"] = head
    st["state"] = "parked"
    if extra.get("on_box"):          # outlives this park: a later one overwrites `park`
        import auto_land as al  # noqa: PLC0415
        al.record_on_box_hold(st, extra["on_box"], extra.get("on_box_causes"),
                              auto=al.is_auto_active(plan_dir, st), cwd=ctx.get("plan_tree"))
    st["park"] = {"kind": kind, "at": now(), **extra}
    out = {"action": "land-parked", "kind": kind, "brief": brief,
           "land_worktree": st.get("land_path"), **extra}
    lrd.stamp(st, out)
    import land_hand_merge as lhm  # noqa: PLC0415
    if red := lhm.red_reviews(st):
        out["accept_with"] = (f"run.py land-verify {plan_dir} --decision verified-on-box "
                              "--note '<the owner\'s words>'")
        out["brief"] += (f"\n\nIf the owner chooses to merge with the failed review {red[0]}, record "
                         f"their words, then run land again (a failed test cannot be accepted):\n  {out['accept_with']}")
    st["brief"] = out["brief"]
    save(plan_dir, ctx, st)
    write_notice(plan_dir, out["brief"])
    review_id = extra.get("review_id") or st.get("last_review_id")
    ev_extra = {k: v for k, v in extra.items() if isinstance(v, (str, int))}
    if review_id and "review_id" not in ev_extra:
        ev_extra["review_id"] = review_id
    rsi.log_event(plan_dir, "plan_land_parked", session_ids=[], slug=(ctx or {}).get("slug"),
                  kind=kind, load1=load1(), **ev_extra)
    return out
