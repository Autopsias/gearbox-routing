"""LND-02 (s09) — post-land cleanup and the abandon path.

Two things land here, both now in `plan_teardown.py` (moved from
`land_cleanup.py` / `plan_worktree.py` to clear the latter's 500-LOC bound —
see that module's docstring):

  1. `land`'s STEP 9 (`plan_teardown.step_cleanup`) — the plan worktree
     unlocked, removed and pruned, then its branch deleted local AND remote. A
     dirty plan worktree PRESERVES (§12.4) rather than losing content, reported
     on the `landed` result rather than turned into a park (the land already
     succeeded) — and retried simply by calling `land` again once it is clean.
  2. `retire-plan` (`plan_teardown.retire_plan`, §15's `abandon` row) — the
     branch is kept UNCONDITIONALLY, local and remote; only a clean worktree is
     removed.

Each has a KNOWN POSITIVE (clean -> torn down) beside its refusal (dirty ->
preserved and reported), per this repo's testing convention.

    pytest plan-execute/scripts/test_plan_teardown.py -q
"""

import fcntl
import json
import os
import sys
import time
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS))

import land_state as lst  # noqa: E402
import plan_scope as ps  # noqa: E402
import plan_teardown as pt  # noqa: E402
import run_state_io as rsi  # noqa: E402
import uv_envs as uve  # noqa: E402
import uv_prune as uvp  # noqa: E402
from _land_fixture import ack_only  # noqa: E402
from _land_fixture import build_repo, isolate, origin_main, run_cli, work  # noqa: E402
from worktree import git  # noqa: E402


@pytest.fixture
def fx(tmp_path):
    return build_repo(tmp_path)


def _land_with_ack(iso):
    run_cli("land", iso["plan_dir"])
    ack_only(iso["plan_dir"], "approved")
    return run_cli("land", iso["plan_dir"])


def _no_plan_branches(root):
    return git(["branch", "--list", "plan/*"], root)[1] == ""


# --------------------------------------------------------------------- LND-02.1
def test_a_landed_plan_loses_its_worktree_and_both_branches(fx):
    iso = isolate(fx, "plan-a")
    work(iso["tree"], "src/f.py", "F = 1\n")
    # Pushed once by hand here so the remote-delete path is actually exercised —
    # `land` itself never pushes `plan/<slug>` anywhere (only the merge commit
    # goes to the default branch), so a plan that never did this leaves nothing
    # remote to delete (see `_delete_remote_branch`'s "not-pushed" tolerance).
    git(["push", "-q", "origin", iso["branch"]], fx["root"], check=True)
    rc, out = _land_with_ack(iso)
    assert (rc, out["action"]) == (0, "landed"), out
    assert out["cleanup"]["worktree"] == "removed"
    assert out["cleanup"] == {**out["cleanup"], "branch_local": "deleted",
                              "branch_remote": "deleted"}
    assert not iso["tree"].is_dir()
    assert git(["rev-parse", "--verify", "--quiet", iso["branch"]], fx["root"])[0] != 0
    assert _no_plan_branches(fx["root"])

    rc, out = run_cli("plans-status", "--json", cwd=fx["root"])
    assert rc == 0
    assert not any(b["branch"] == iso["branch"] for b in out["branches"]), out["branches"]
    assert not any(Path(w["path"]).resolve() == iso["tree"].resolve()
                   for w in out["worktrees"]), out["worktrees"]

    # KNOWN POSITIVE — re-running an already-landed, already-clean plan is a
    # cheap no-op, not a re-walk of the protocol.
    rc, out = run_cli("land", iso["plan_dir"])
    assert (rc, out["action"], out["cleanup"]["worktree"]) == (0, "landed", "removed"), out


def test_cleanup_removes_a_plan_worktree_kept_under_a_second_checkout(fx):
    iso = isolate(fx, "plan-a")
    work(iso["tree"], "src/f.py", "F = 1\n")
    elsewhere = fx["root"].parent / "second" / ".plan-worktrees" / iso["tree"].name
    elsewhere.parent.mkdir(parents=True)
    git(["worktree", "move", "-f", "-f", str(iso["tree"]), str(elsewhere)], fx["root"], check=True)
    assert pt._tree_path(fx["root"], iso["tree"].name, iso["branch"]).resolve() == elsewhere.resolve()


def test_a_failed_state_save_after_the_branch_delete_is_finished_by_the_next_cleanup(fx, monkeypatch):
    """C-04 row 9: the local branch is deleted, then the state save raises. The next
    cleanup finds the branch absent and records the answer; it never reports a half state."""
    import ship_state_io as ssio
    iso = isolate(fx, "plan-a")
    work(iso["tree"], "src/f.py", "F = 1\n")
    base = origin_main(fx)
    git(["push", "-q", "origin", f"{iso['branch']}:main"], fx["root"], check=True)
    ctx = lst.context(fx["plan_dir"] if "plan_dir" in fx else iso["plan_dir"])
    st = {"state": "landed", "landed_on": "origin/main", "landed_sha": origin_main(fx),
          "landed_base": base}
    lst.save(iso["plan_dir"], ctx, st)
    real, fired = ssio.durable_write_json, []

    def second_write(path, obj):
        if "cleanup" in obj:
            fired.append(1)
            raise OSError("injected crash before the cleanup record is saved")
        return real(path, obj)

    with monkeypatch.context() as mp:
        mp.setattr(ssio, "durable_write_json", second_write)
        with pytest.raises(OSError):
            pt.teardown_plan_tree(iso["plan_dir"], ctx, st)
    assert fired
    assert git(["rev-parse", "--verify", "--quiet", iso["branch"]], fx["root"])[0] != 0   # step 1 happened
    assert "cleanup" not in lst.load(iso["plan_dir"])                                      # step 2 did not
    out = pt.teardown_plan_tree(iso["plan_dir"], ctx, lst.load(iso["plan_dir"]))
    assert out["worktree"] != "preserved" and out["branch_local"] == "absent", out
    assert lst.load(iso["plan_dir"])["cleanup"] == out and not iso["tree"].is_dir()


# --------------------------------------------------------------------- LND-02.2
def test_step_cleanup_preserves_a_dirty_plan_worktree_and_the_branch_until_retried(fx):
    """Direct unit coverage of `step_cleanup` itself. Through the real `land`
    flow the plan worktree is ALWAYS clean by the time this runs — `step_sync`
    refuses UPFRONT on any dirt (§4.6) and re-checks on EVERY call, so there is
    no way to reach `step_cleanup` with a dirty one through the CLI. This
    proves the refusal `step_cleanup` carries anyway, for whatever future
    caller (or race between the push and this step) needs it.
    """
    iso = isolate(fx, "plan-a")
    landed_sha = work(iso["tree"], "src/f.py", "F = 1\n")
    ctx = lst.context(iso["plan_dir"])
    st = {"landed_sha": landed_sha}
    stray = iso["tree"] / "stray.txt"
    stray.write_text("uncommitted\n")

    cleanup = pt.step_cleanup(iso["plan_dir"], ctx, st)
    assert cleanup["worktree"] == "preserved"
    assert cleanup["branch_local"] == cleanup["branch_remote"] == "worktree-preserved"
    assert iso["tree"].is_dir() and stray.is_file()        # nothing lost
    assert git(["rev-parse", "--verify", "--quiet", iso["branch"]], fx["root"])[0] == 0
    assert lst.load(iso["plan_dir"], ctx)["cleanup"] == cleanup    # recorded, retrievable

    # KNOWN POSITIVE — clean it up and retry: worktree removed, branch deleted.
    stray.unlink()
    cleanup = pt.step_cleanup(iso["plan_dir"], ctx, st)
    assert cleanup["worktree"] == "removed"
    assert cleanup["branch_local"] == "deleted"
    assert not iso["tree"].is_dir()
    assert git(["rev-parse", "--verify", "--quiet", iso["branch"]], fx["root"])[0] != 0


# --------------------------------------------------------------------- LND-02.3
def test_retire_plan_drops_a_clean_worktree_and_always_keeps_the_branch(fx):
    iso = isolate(fx, "plan-a")
    work(iso["tree"], "src/f.py", "F = 1\n")
    git(["push", "-q", "origin", iso["branch"]], fx["root"], check=True)

    rc, out = run_cli("retire-plan", iso["plan_dir"], "--reason", "superseded")
    assert (rc, out["status"]) == (0, "removed"), out
    assert not iso["tree"].is_dir()
    # KEPT — local AND remote, exactly the branches `land`'s cleanup would have
    # deleted had this plan landed instead of being abandoned.
    assert git(["rev-parse", "--verify", "--quiet", iso["branch"]], fx["root"])[0] == 0
    assert git(["ls-remote", "--exit-code", "--heads", "origin", iso["branch"]],
               fx["root"])[0] == 0

    # Idempotent — retiring an already-retired plan just re-reports, no error.
    rc, out = run_cli("retire-plan", iso["plan_dir"])
    assert rc == 0 and out["status"] in ("recovered", "noop")


def test_a_retired_plan_is_complete_and_is_never_sent_to_land_again(fx):
    """2026-12-29: 32 of 33 plans that the owner closed by hand still got the next step `land`."""
    import finish
    import land

    iso = isolate(fx, "plan-a")
    work(iso["tree"], "src/f.py", "F = 1\n")
    done = {"action": "complete"}
    assert land.land_action(str(iso["plan_dir"]), done)["action"] == "land"      # the control
    pt.retire_plan(str(iso["plan_dir"]), reason="merged by hand")
    out = finish.finish_action(str(iso["plan_dir"]), land.land_action(str(iso["plan_dir"]), done))
    assert out["action"] == "complete" and "retire-plan" in out["finish"], out


# --------------------------------------------------------------------- LND-02.4
def test_retire_plan_preserves_and_reports_a_dirty_worktree(fx):
    iso = isolate(fx, "plan-a")
    work(iso["tree"], "src/f.py", "F = 1\n")
    stray = iso["tree"] / "stray.txt"
    stray.write_text("in-flight work\n")

    rc, out = run_cli("retire-plan", iso["plan_dir"])
    assert (rc, out["status"]) == (1, "preserved"), out
    assert Path(out["path"]).resolve() == iso["tree"].resolve()
    assert iso["tree"].is_dir() and stray.is_file()
    assert git(["rev-parse", "--verify", "--quiet", iso["branch"]], fx["root"])[0] == 0

    # KNOWN POSITIVE — clean it and retry: the worktree goes, the branch stays.
    stray.unlink()
    rc, out = run_cli("retire-plan", iso["plan_dir"])
    assert (rc, out["status"]) == (0, "removed"), out
    assert git(["rev-parse", "--verify", "--quiet", iso["branch"]], fx["root"])[0] == 0


def test_retire_plan_refuses_a_plan_whose_pr_merged(fx):
    """A plan whose PR merged is finished work; retire-plan (abandon) refuses it and names
    land-verify. Seen 2026-12-09: retire was offered as the only way to close a merged plan."""
    iso = isolate(fx, "plan-a")
    ctx = lst.context(str(iso["plan_dir"]))
    lst.save(str(iso["plan_dir"]), ctx, {"state": "parked", "park": {"kind": "pr-merged-unexpected"},
                                          "pr_url": "https://github.com/acme/app/pull/7"})
    rc, out = run_cli("retire-plan", iso["plan_dir"], "--reason", "done elsewhere")
    assert (rc, out["status"]) == (1, "refused"), out
    assert "land-verify" in out["fix"] and "pull/7" in out["reason"]
    assert iso["tree"].is_dir()    # nothing was torn down


@pytest.mark.parametrize("uv", [False, True])
def test_retire_plan_on_a_never_isolated_plan_records_the_mark(fx, request, uv):
    """With ``uv``: the plan was retired before its first gate, so only the Claude worker
    folder exists (plan_scope makes it at dispatch). Retire still removes it."""
    plan = fx["plans"]["plan-a"]
    base = request.getfixturevalue("uvroot") and _envs(plan, gate=False) if uv else None
    res = pt.retire_plan(str(plan), reason="old")
    assert res["status"] == "retired"
    rec = rsi.load_state(plan)["retired"]
    assert rec["reason"] == "old"
    if uv:
        assert base is not None
        assert rec["uv_cleanup"] == "done" and rec["uv_cleanup_detail"]["removed"][0] == base.name, rec
        assert not base.exists() and (base.parent / "locks" / f"{uve.plan_hash(plan)}.retired").is_file()


# --------------------------------------------------------------------- LND-02.5
def test_a_landed_plans_claim_no_longer_refuses_require_live(fx):
    """s09 rework — the claim `ensure_plan_worktree` wrote at `begin` still named
    the (now torn-down) worktree after `step_cleanup`'s teardown, and
    `require_live` read that stale path as "the checkout vanished" and refused
    every later `plan_ship`/`shipping` call on a plan that had already landed
    successfully. Neuter-checked: commenting out the
    `pwt._clear_claim_path` call `step_cleanup` makes on a non-preserved
    teardown reproduces `WorktreeError: ... and that directory is gone`.
    """
    iso = isolate(fx, "plan-a")
    work(iso["tree"], "src/f.py", "F = 1\n")
    rc, out = _land_with_ack(iso)
    assert (rc, out["action"], out["cleanup"]["worktree"]) == (0, "landed", "removed"), out
    ps.require_live(iso["plan_dir"])                      # no refusal
    # `land_state.context` must still resolve — the whole reason the claim's
    # `path` is nulled instead of the claim being cleared outright.
    ctx = lst.context(iso["plan_dir"])
    assert ctx is not None and ctx["branch"] == iso["branch"]


# --------------------------------------------------------------------- LND-02.6
def test_an_abandoned_plans_claim_no_longer_refuses_require_live(fx):
    """s09 rework — `retire_plan` re-wrote the claim with the dead worktree path
    right after `remove_plan_worktree` cleared it, so `require_live` refused
    immediately after a clean `retire-plan` — telling the operator to "retire
    the plan's isolation state deliberately", which is exactly what they just
    did. Neuter-checked: restoring the unconditional
    `"path": state["path"]` in `retire_plan`'s `_write_claim` call reproduces
    the same raise.
    """
    iso = isolate(fx, "plan-a")
    work(iso["tree"], "src/f.py", "F = 1\n")
    rc, out = run_cli("retire-plan", iso["plan_dir"], "--reason", "superseded")
    assert (rc, out["status"]) == (0, "removed"), out
    ps.require_live(iso["plan_dir"])                      # no refusal


def test_land_cleanup_also_removes_parallel_group_member_worktrees_and_branches(fx):
    import worktree as wt
    iso = isolate(fx, "plan-a")
    work(iso["tree"], "src/f.py", "F = 1\n")
    root, plan_dir = fx["root"], iso["plan_dir"]
    members = {}
    for sid in ("s08", "s09"):
        branch = wt.member_branch("tail", sid, "plan-a")
        mpath = root / wt.WORKTREE_DIRNAME / f"plan-a__tail__{sid}"
        git(["worktree", "add", "-q", "-b", branch, str(mpath), iso["branch"]], root, check=True)
        members[sid] = {"branch": branch, "path": str(mpath)}
    wt._save(plan_dir, "tail", {
        "group": "tail", "repo_root": str(root), "merge_root": str(iso["tree"]),
        "plan_slug": "plan-a", "base_ref": "HEAD", "members": members, "merged": []})
    rc, out = _land_with_ack(iso)
    assert (rc, out["action"]) == (0, "landed"), out
    assert sorted(out["cleanup"]["groups"]["tail"]["removed"]) == ["s08", "s09"], out["cleanup"]
    for m in members.values():
        assert not Path(m["path"]).is_dir()
        assert git(["rev-parse", "--verify", "--quiet", m["branch"]], root)[0] != 0


# --------------------------------------------------------------------- LND-11
# The remote (and local) plan branch is deleted only AT the sha proven to be on
# the landed commit. `pt.git` is wrapped to act at the exact moment between the
# check and the delete — the race each lease exists to win.
def _pushed_and_landed(fx):
    """A plan branch pushed to origin and merged there: `(iso, landed_sha)`."""
    iso = isolate(fx, "plan-a")
    work(iso["tree"], "src/f.py", "F = 1\n")
    git(["push", "-q", "origin", iso["branch"]], fx["root"], check=True)
    git(["push", "-q", "origin", f"{iso['branch']}:main"], fx["root"], check=True)
    return iso, git(["rev-parse", "refs/heads/main"], fx["origin"], check=True)[1]


def _origin_tip(fx, branch):
    rc, out, _ = git(["rev-parse", "--verify", "--quiet", f"refs/heads/{branch}"], fx["origin"])
    return out if rc == 0 else None


def _hook(monkeypatch, verb, before=None, after=None, fake=None):
    """Run `before`/`after` around the first git call whose verb is `verb`, or
    answer it with `fake` instead of running it."""
    real, fired = pt.git, []

    def wrapped(args, cwd, **kw):
        if args[0] != verb or fired:
            return real(args, cwd, **kw)
        fired.append(args)
        if fake is not None:
            return fake
        if before:
            before()
        out = real(args, cwd, **kw)
        if after:
            after()
        return out
    monkeypatch.setattr(pt, "git", wrapped)
    return fired


def test_a_local_branch_advanced_between_the_check_and_the_delete_survives(fx, monkeypatch):
    iso = isolate(fx, "plan-a")
    landed = work(iso["tree"], "src/f.py", "F = 1\n")
    moved = []
    _hook(monkeypatch, "merge-base",
          after=lambda: moved.append(work(iso["tree"], "src/g.py", "G = 1\n", "late")))
    out = pt._delete_local_branch(fx["root"], iso["branch"], landed)
    assert isinstance(out, dict) and out["kept"], out
    assert git(["rev-parse", iso["branch"]], fx["root"])[1] == moved[0]   # nothing lost


def test_a_merged_local_branch_is_deleted_leased_on_its_tested_sha(fx, monkeypatch):
    iso = isolate(fx, "plan-a")
    landed = work(iso["tree"], "src/f.py", "F = 1\n")
    seen = _hook(monkeypatch, "update-ref")
    assert pt._delete_local_branch(fx["root"], iso["branch"], landed) == "deleted"
    assert seen == [["update-ref", "-d", f"refs/heads/{iso['branch']}", landed]]
    assert git(["rev-parse", "--verify", "--quiet", iso["branch"]], fx["root"])[0] != 0


def test_a_merged_remote_branch_is_deleted_under_a_lease_on_its_tip(fx, monkeypatch):
    iso, landed = _pushed_and_landed(fx)
    tip = _origin_tip(fx, iso["branch"])
    seen = _hook(monkeypatch, "push")
    assert pt._delete_remote_branch(fx["root"], "origin", iso["branch"], landed) == "deleted"
    assert f"--force-with-lease=refs/heads/{iso['branch']}:{tip}" in seen[0]
    assert _origin_tip(fx, iso["branch"]) is None


def test_a_remote_branch_with_a_commit_pushed_after_the_land_is_kept(fx):
    iso, landed = _pushed_and_landed(fx)
    extra = work(iso["tree"], "src/g.py", "G = 1\n", "after the land")
    git(["push", "-q", "origin", iso["branch"]], fx["root"], check=True)
    out = pt._delete_remote_branch(fx["root"], "origin", iso["branch"], landed)
    assert "not on the landed commit" in out["kept"], out
    assert _origin_tip(fx, iso["branch"]) == extra


def test_a_remote_branch_that_moves_between_the_check_and_the_push_is_kept(fx, monkeypatch):
    iso, landed = _pushed_and_landed(fx)
    extra = work(iso["tree"], "src/g.py", "G = 1\n", "racing push")
    _hook(monkeypatch, "push", before=lambda: git(
        ["push", "-q", "origin", f"{extra}:refs/heads/{iso['branch']}"], fx["root"], check=True))
    out = pt._delete_remote_branch(fx["root"], "origin", iso["branch"], landed)
    assert "moved from" in out["kept"], out
    assert _origin_tip(fx, iso["branch"]) == extra                  # the lease held


def test_a_remote_branch_deleted_between_the_check_and_the_push_is_already_gone(fx, monkeypatch):
    iso, landed = _pushed_and_landed(fx)
    _hook(monkeypatch, "push", before=lambda: git(
        ["update-ref", "-d", f"refs/heads/{iso['branch']}"], fx["origin"], check=True))
    assert pt._delete_remote_branch(fx["root"], "origin", iso["branch"], landed) \
        == "already-gone"


def test_an_ls_remote_failure_keeps_the_branch_and_is_not_not_pushed(fx):
    iso, landed = _pushed_and_landed(fx)
    git(["remote", "set-url", "origin", str(fx["tmp"] / "no-such.git")], fx["root"], check=True)
    out = pt._delete_remote_branch(fx["root"], "origin", iso["branch"], landed)
    assert out["kept"].startswith("ls-remote failed:"), out
    assert _origin_tip(fx, iso["branch"]) is not None


@pytest.mark.parametrize("verb,fake,reason", [
    ("fetch", (128, "", "network down"), "fetch failed: network down"),
    ("merge-base", (128, "", "bad object"), "ancestry check failed"),
])
def test_a_failed_fetch_or_ancestry_check_keeps_the_branch(fx, monkeypatch, verb, fake, reason):
    iso, landed = _pushed_and_landed(fx)
    _hook(monkeypatch, verb, fake=fake)
    out = pt._delete_remote_branch(fx["root"], "origin", iso["branch"], landed)
    assert reason in out["kept"], out
    assert _origin_tip(fx, iso["branch"]) is not None


def test_no_landed_sha_keeps_the_remote_branch(fx):
    iso, _ = _pushed_and_landed(fx)
    assert pt._delete_remote_branch(fx["root"], "origin", iso["branch"], None) \
        == {"kept": "no landed sha"}
    # KNOWN POSITIVES — the two old answers are unchanged.
    assert pt._delete_remote_branch(fx["root"], None, iso["branch"], None) == "no-remote"
    assert pt._delete_remote_branch(fx["root"], "origin", "plan/never-pushed", None) \
        == "not-pushed"


def test_a_first_call_remote_failure_is_retried_by_finish_then_deleted(fx, monkeypatch):
    import finish
    import finish_ci
    iso, landed = _pushed_and_landed(fx)
    ctx = lst.context(iso["plan_dir"])
    st = {"state": "landed", "landed_on": "origin/main", "landed_sha": landed}
    lst.save(iso["plan_dir"], ctx, st)
    _hook(monkeypatch, "ls-remote", fake=(128, "", "could not resolve host"))
    cleanup = pt.teardown_plan_tree(iso["plan_dir"], ctx, st)
    monkeypatch.undo()
    assert (cleanup["worktree"], cleanup["branch_local"]) == ("removed", "deleted")
    assert cleanup["branch_remote"]["kept"].startswith("ls-remote failed:"), cleanup
    assert _origin_tip(fx, iso["branch"]) is not None

    rc, out = run_cli("land", iso["plan_dir"])          # land names the kept branch
    assert out["action"] == "landed" and "cleanup.branch_remote" in out["message"], out

    monkeypatch.setattr(finish_ci, "ci_verdict", lambda *a, **k: {"verdict": "green"})
    finish.arm(iso["plan_dir"])
    left = finish.finish(iso["plan_dir"], timeout_s=0)["leftovers"]
    assert [(r["target"], r["result"]) for r in left["retried"]] == [("remote-branch", "removed")]
    assert left["plan_branch_remote"] == "deleted"
    assert _origin_tip(fx, iso["branch"]) is None
    assert lst.load(iso["plan_dir"], ctx)["cleanup"]["branch_remote"] == "deleted"


def test_retired_isolated_plan_with_unfinished_land_is_done_not_active(tmp_path):
    import article_block as ab
    import registry as reg
    fx = build_repo(tmp_path, built=True)
    iso = isolate(fx, "plan-a")
    ab.apply_mutation(Path(iso["plan_dir"]) / "PLAN.html", "s01", status="DONE")
    assert reg.classify_plan(iso["plan_dir"])["lifecycle"] == "active"   # KNOWN POSITIVE: unretired
    pt.retire_plan(iso["plan_dir"])
    assert reg.classify_plan(iso["plan_dir"])["lifecycle"] == "done"


# --------------------------------------------------------------------------
# Teardown removes the plan's external uv environments (contract §5, s03)
# --------------------------------------------------------------------------
@pytest.fixture
def uvroot(tmp_path, monkeypatch):
    """conftest puts the uv root under the temp folder, which uv_root() refuses; these
    tests check the cleanup, so no folder counts as temp here."""
    monkeypatch.setattr(uve, "temp_roots", lambda: ())
    return tmp_path / "uv-venvs"


def _envs(plan_dir, sid="s01", wr=None, gate=True):
    """A session's uv folders and owner.json, as setup leaves them; returns the base."""
    uve.ensure_worker_uv_roots(plan_dir, sid, wr)
    if gate:
        uve.ensure_gate_uv_roots(plan_dir, sid, wr)
    return uve.uv_venv_base(plan_dir, sid, wr)


def _lock_files(root):
    return {p.name: p.stat().st_ino for p in (root / "locks").glob("*.lock")}


def _hold(root, name, op):
    fd = os.open(root / "locks" / name, os.O_RDWR | os.O_CREAT, 0o600)
    fcntl.flock(fd, op)
    return fd


def test_teardown_removes_only_this_plans_marked_uv_folders(tmp_path, uvroot):
    """A landed plan loses every folder whose owner.json names it (one keyed by a Codex
    worktree path too) and its gate cache. Another plan's folders and cache, an unmarked
    folder, the root, the locks folder and every lock file stay; the tombstone is written."""
    fx = build_repo(tmp_path, ("plan-a", "plan-b"))
    iso, other = isolate(fx, "plan-a"), fx["plans"]["plan-b"]
    codex_wt = tmp_path / "codex-worktree"
    codex_wt.mkdir()
    mine = [_envs(iso["plan_dir"], "s01"), _envs(iso["plan_dir"], "s02", wr=codex_wt)]
    theirs = _envs(other, "s01")
    unmarked = uvroot / "0123456789abcdef"
    unmarked.mkdir()
    locks_before = _lock_files(uvroot)
    ctx = lst.context(iso["plan_dir"])
    cleanup = pt.step_cleanup(iso["plan_dir"], ctx, {"landed_sha": work(iso["tree"], "f.py", "F = 1\n")})
    assert cleanup["uv_cleanup"] == "done", cleanup
    assert sorted(cleanup["uv_cleanup_detail"]["removed"]) == sorted(
        [b.name for b in mine] + [f"gate-cache/{uve.plan_hash(iso['plan_dir'])}"])
    assert not any(b.exists() for b in mine)
    assert not (uvroot / "gate-cache" / uve.plan_hash(iso["plan_dir"])).exists()
    assert (theirs / "owner.json").is_file() and (uvroot / "gate-cache" / uve.plan_hash(other)).is_dir()
    assert unmarked.is_dir() and (uvroot / "locks").is_dir()
    assert {k: v for k, v in _lock_files(uvroot).items() if k in locks_before} == locks_before
    assert (uvroot / "locks" / f"{uve.plan_hash(iso['plan_dir'])}.retired").is_file()
    assert lst.load(iso["plan_dir"], ctx)["cleanup"]["uv_cleanup"] == "done"


def test_a_busy_plan_lock_leaves_the_tombstone_and_the_retry_removes_later(fx, uvroot, capsys):
    """Another session's gate holds the plan lock SHARED: teardown never waits. It writes
    the tombstone (setups now refuse), records uv_cleanup pending with the retry command,
    and keeps the folder; `--prune-plan-uv` removes it once the lock is free."""
    plan = fx["plans"]["plan-a"]
    base = _envs(plan)
    fd = _hold(uvroot, f"{uve.plan_hash(plan)}.lock", fcntl.LOCK_SH)
    try:
        pt.retire_plan(str(plan))
    finally:
        os.close(fd)
    rec = rsi.load_state(plan)["retired"]
    assert rec["uv_cleanup"] == "pending" and "--prune-plan-uv" in rec["uv_cleanup_detail"]["retry"], rec
    assert (base / "owner.json").is_file() and "--prune-plan-uv" in capsys.readouterr().err
    with pytest.raises(uve.LockRefused, match="remove the tombstone"):
        uve.ensure_worker_uv_roots(plan, "s01")
    assert pt.main(["--prune-plan-uv", str(plan)]) == 0
    assert not base.exists() and rsi.load_state(plan)["retired"]["uv_cleanup"] == "done"


def test_prune_plan_uv_refuses_a_plan_that_has_not_ended(fx, uvroot, capsys):
    """An active plan: no tombstone is written and nothing is removed."""
    plan = fx["plans"]["plan-a"]
    base = _envs(plan)
    assert pt.main(["--prune-plan-uv", str(plan)]) == 2
    assert json.loads(capsys.readouterr().out)["uv_cleanup"] == "refused"
    assert (base / "owner.json").is_file()
    assert not (uvroot / "locks" / f"{uve.plan_hash(plan)}.retired").exists()


@pytest.mark.parametrize("where", ["run_state", "plan_worktree"])
@pytest.mark.parametrize("value", ["false", True, {}, {"reason": "old"}, {"schema": 1}, {"x": 1}, "real"])
def test_prune_plan_uv_trusts_only_a_retirement_record_it_can_merge_into(fx, uvroot, capsys, where, value):
    """Only a record retire_plan wrote is a recorded end. The string "false", True, {} or a
    partial dict ({"schema": 1}, {"x": 1}, a reason alone): refused, nothing written. "real":
    the record the REAL retire_plan writes (its cleanup left pending by a busy plan lock)."""
    plan = fx["plans"]["plan-a"]
    if where == "plan_worktree":
        isolate(fx, "plan-a")
    base = _envs(plan)
    if value == "real":
        fd = _hold(uvroot, f"{uve.plan_hash(plan)}.lock", fcntl.LOCK_SH)
        try:
            pt.retire_plan(str(plan))
        finally:
            os.close(fd)
        store = pt.pwt.load_state(plan) if where == "plan_worktree" else rsi.load_state(plan)
        assert store["retired"]["uv_cleanup"] == "pending", store
        capsys.readouterr()
    elif where == "plan_worktree":
        pt.pwt._save(plan, {**pt.pwt.load_state(plan), "retired": value})
    else:
        rsi.save_state(plan, {**rsi.load_state(plan), "retired": value})
    ok = value == "real"
    assert pt.main(["--prune-plan-uv", str(plan)]) == (0 if ok else 2)
    out = json.loads(capsys.readouterr().out)
    assert out["uv_cleanup"] == ("done" if ok else "refused"), out
    assert base.exists() is not ok
    assert (uvroot / "locks" / f"{uve.plan_hash(plan)}.retired").exists() is ok
    if not ok:   # refused: the record is left exactly as it was
        store = pt.pwt.load_state(plan) if where == "plan_worktree" else rsi.load_state(plan)
        assert store["retired"] == value, store


@pytest.mark.parametrize("made_for", ["another-folder-same-name", "this-folder"])
def test_prune_plan_uv_refuses_a_landed_record_made_for_another_folder(fx, uvroot, tmp_path, made_for):
    """Land records carry no plan folder today; one that does must name this folder."""
    plan = fx["plans"]["plan-a"]
    isolate(fx, "plan-a")
    ctx = lst.context(plan)
    other = tmp_path / "elsewhere" / plan.name
    other.mkdir(parents=True)
    lst.save(plan, ctx, {"state": "landed", "plan_dir": str(other if made_for != "this-folder" else plan)})
    base = _envs(plan)
    ok = made_for == "this-folder"
    assert pt.main(["--prune-plan-uv", str(plan)]) == (0 if ok else 2)
    assert base.exists() is not ok
    assert (uvroot / "locks" / f"{uve.plan_hash(plan)}.retired").exists() is ok


@pytest.mark.parametrize("attack", ["key", "null", "not-json", "list", "marker-link", "child-link"])
def test_a_folder_that_fails_the_marker_checks_is_kept(fx, uvroot, tmp_path, attack):
    """A marker whose key does not recompute (another session), a null field, a marker that
    is not valid JSON or is a JSON list, a marker that is a symlink, or a key folder swapped for a symlink to a real marked folder: kept and
    logged, and the link target is untouched. The plan's honest folder goes (positive)."""
    plan = fx["plans"]["plan-a"]
    bad, good = _envs(plan, "s01"), _envs(plan, "s02")
    marker = bad / "owner.json"
    rec = json.loads(marker.read_text())
    target = bad
    if attack in ("key", "null"):
        marker.write_text(json.dumps({**rec, **({"session_id": "s02"} if attack == "key" else {"write_root": None})}))
    elif attack in ("not-json", "list"):
        marker.write_text("{not json" if attack == "not-json" else json.dumps([rec]))
    elif attack == "marker-link":
        (tmp_path / "real.json").write_text(marker.read_text())
        marker.unlink()
        marker.symlink_to(tmp_path / "real.json")
    else:
        target = tmp_path / "elsewhere"
        bad.rename(target)
        bad.symlink_to(target)
    pt.retire_plan(str(plan))
    out = rsi.load_state(plan)["retired"]
    assert out["uv_cleanup"] == "done", out
    assert out["uv_cleanup_detail"]["removed"] == [good.name, f"gate-cache/{uve.plan_hash(plan)}"]
    assert [k["folder"] for k in out["uv_cleanup_detail"]["kept"]] == [bad.name]
    assert os.path.lexists(bad) and (target / "worker").is_dir() and not good.exists()


@pytest.mark.parametrize("crash", ["after-rename", "owner-gone", "copy-kept"])
def test_an_interrupted_removal_is_finished_by_the_retry(fx, uvroot, monkeypatch, crash):
    """rmtree stops after the rename (and, for owner-gone, after it removed owner.json).
    The retry validates `.<key>.deleting` against the marker copy saved in locks/ and
    removes it. copy-kept: the retry itself stops again after validating against the copy;
    the copy stays intact for the next retry, which then finishes."""
    import shutil
    plan = fx["plans"]["plan-a"]
    base = _envs(plan)
    copy = uvroot / "locks" / f"{base.name}.deleting.json"
    real = shutil.rmtree

    def stop(path, *a, dir_fd=None, **k):
        if crash != "after-rename":
            os.unlink(f"{path}/owner.json", dir_fd=dir_fd) if os.path.lexists(
                f"{uvroot}/{path}/owner.json") else None
        raise OSError("injected stop")
    setattr(stop, "avoids_symlink_attacks", True)
    monkeypatch.setattr(uvp.shutil, "rmtree", stop)
    pt.retire_plan(str(plan))
    gone = uvroot / f".{base.name}.deleting"
    saved = copy.read_text()
    assert rsi.load_state(plan)["retired"]["uv_cleanup"] == "incomplete" and gone.is_dir() and not base.exists()
    assert (gone / "owner.json").exists() is (crash == "after-rename")
    if crash == "copy-kept":
        assert pt.main(["--prune-plan-uv", str(plan)]) == 1
        assert copy.read_text() == saved and not (gone / "owner.json").exists()
    monkeypatch.setattr(uvp.shutil, "rmtree", real)
    assert pt.main(["--prune-plan-uv", str(plan)]) == 0
    assert not gone.exists() and not copy.exists()
    assert rsi.load_state(plan)["retired"]["uv_cleanup"] == "done"


# The prune reads the later of mtime and ctime, and ctime cannot be set back: a test that
# needs an idle folder builds it now and runs the prune with the clock 40 days ahead.
LATER = time.time() + 40 * 86400


def _aged_unmarked(root, folder="0123456789abcdef", days=10, fresh=False):
    """A key folder with no owner.json whose files' mtimes are ``days`` old (their ctime is
    now). ``fresh``: x.py's mtime is LATER, so it is new to a prune run at LATER."""
    d = root / folder
    (d / "worker" / "lib").mkdir(parents=True, exist_ok=True)
    (d / "worker" / "lib" / "x.py").write_text("x = 1\n")
    old = time.time() - days * 86400
    for p in sorted(d.rglob("*"), reverse=True) + [d]:
        os.utime(p, (old, old), follow_symlinks=False)
    if fresh:
        os.utime(d / "worker" / "lib" / "x.py", (LATER, LATER))
    return d


@pytest.mark.parametrize("case", ["dry-run", "recent", "key-lock", "open-file", "apply"])
def test_prune_unmarked_removes_only_idle_unmarked_folders(uvroot, case):
    """Dry run removes nothing. --apply skips a folder with a recent file, a held key lock
    (setup holds it while it writes a marker) or an open file (lsof), and removes an idle
    one; a marked folder is never listed; the root and the lock file stay."""
    (uvroot / "locks").mkdir(parents=True, mode=0o700)
    d = _aged_unmarked(uvroot, fresh=(case == "recent"))
    marked = _aged_unmarked(uvroot, folder="fedcba9876543210")
    (marked / "owner.json").write_text("{}")
    held = None
    if case == "key-lock":
        held = _hold(uvroot, f"{d.name}.lock", fcntl.LOCK_EX)
    elif case == "open-file":   # ANOTHER process (the prune ignores its own descriptors)
        import subprocess
        with open(d / "worker" / "lib" / "x.py") as f:
            child = subprocess.Popen(["sleep", "60"], stdin=f)
    try:
        out = uvp.prune_unmarked(apply=(case != "dry-run"), now=LATER)
    finally:
        if case == "open-file":
            child.kill()
            child.wait()
        elif held is not None:
            os.close(held)
    rows = {Path(r["folder"]).name: r for r in out["folders"]}
    assert list(rows) == [d.name] and rows[d.name]["size_bytes"] > 0
    assert rows[d.name]["old_enough"] is (case != "recent")
    assert d.exists() is (case != "apply") and marked.is_dir() and uvroot.is_dir(), rows
    if case == "apply":
        assert rows[d.name]["result"] == "removed" and (uvroot / "locks" / f"{d.name}.lock").is_file()
    else:
        want = {"key-lock": "kept: a setup or gate run holds this uv folder", "open-file": "kept: lsof"}
        assert rows[d.name].get("result", "").startswith(want.get(case, "")), rows
        assert ("result" in rows[d.name]) is (case in want)


@pytest.mark.parametrize("first", ["prune", "setup"])
def test_setup_and_unmarked_prune_never_both_proceed_on_one_folder(fx, uvroot, monkeypatch, first):
    """Both hold the folder's key lock: setup while it checks for and writes owner.json,
    the prune through its re-check and rename. Whichever comes second is refused."""
    plan = fx["plans"]["plan-a"]
    base = uve.uv_venv_base(plan, "s01")
    (uvroot / "locks").mkdir(parents=True, mode=0o700)
    _aged_unmarked(uvroot, folder=base.name)
    seen = {}
    if first == "prune":
        def idle_then_setup(path):
            try:
                uve.ensure_worker_uv_roots(plan, "s01")
            except uve.LockRefused as e:
                seen["setup"] = str(e)
            return True
        monkeypatch.setattr(uvp, "_idle", idle_then_setup)
        row = uvp.prune_unmarked(apply=True, now=LATER)["folders"][0]
        assert row["result"] == "removed" and "busy" in seen["setup"] and not base.exists()
    else:
        real = uve._write_owner

        def prune_then_write(*a):
            seen["row"] = uvp.prune_unmarked(apply=True, now=LATER)["folders"][0]
            return real(*a)
        monkeypatch.setattr(uve, "_write_owner", prune_then_write)
        uve.ensure_worker_uv_roots(plan, "s01")
        assert seen["row"]["result"].startswith("kept") and "busy" in seen["row"]["result"]
        assert (base / "owner.json").is_file()
