"""The Local Lane (land_local.py): real git, no mocks. A repo whose push is disabled, a repo with
a bare remote and no CI, and the two refusals that keep an untested commit off the default branch."""
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS))

import _land_fixture as fix  # noqa: E402
import land  # noqa: E402
import land_local  # noqa: E402
import land_state as lst  # noqa: E402
import test_land_pr as tp  # noqa: E402
from worktree import git  # noqa: E402

DISABLED = "DISABLED://export-only"


def make(tmp_path, *, push="remote", gates=None, built=False):
    fx = fix.build_repo(tmp_path, gates=gates or {}, built=built)
    if push == "disabled":
        git(["remote", "set-url", "--push", "origin", DISABLED], fx["root"], check=True)
    elif push == "none":
        git(["remote", "remove", "origin"], fx["root"], check=True)
    iso = fix.isolate(fx, "plan-a")
    iso["head"] = fix.work(iso["tree"], "src/feature.py", "F = 1\n")
    iso["state"] = lst.state_path(fx["root"], "plan-a")
    return fx, iso


def on_default(fx, sha, repo="root"):
    return git(["merge-base", "--is-ancestor", sha, "refs/heads/main"], fx[repo])[0] == 0


def ref(fx, name, repo="root"):
    rc, out, _ = git(["rev-parse", "--verify", "--quiet", name], fx[repo])
    return out if rc == 0 else None


def assert_recorded(fx, iso, out):
    sha = out["merge_sha"]
    assert ref(fx, "refs/plan-lands/plan-a") == sha
    assert tp.state(iso["state"])["landed_sha"] == sha
    finished = tp.sj.load_dict((iso["state"].parent / "finish.json").read_text())
    assert finished["finished_at"] and finished["landed_sha"] == sha
    done = tp.events(iso["plan_dir"], "plan_land_complete")[-1]
    assert (done["lane"], done["outcome"], done["landed_sha"]) == ("local", "landed", sha)
    assert not iso["tree"].exists()
    assert not list((fx["root"] / ".plan-worktrees").glob("*__local-*")), "the temporary worktree is gone"
    assert land_local.land_local(iso["plan_dir"], auto=True)["action"] == "landed", "safe to run again"


@pytest.mark.parametrize("push", ["disabled", "none"])
def test_a_repo_it_cannot_push_to_is_landed_locally_and_never_pushed(tmp_path, push, monkeypatch):
    fx, iso = make(tmp_path, push=push)
    before = fix.origin_main(fx)
    calls, real = [], land_local.git
    monkeypatch.setattr(land_local, "git", lambda args, *a, **kw: calls.append(args) or real(args, *a, **kw))
    (iso["plan_dir"] / "kept.md").write_text("x\n")
    out = land_local.land_local(iso["plan_dir"], auto=True)
    assert out["action"] == "landed", out
    assert on_default(fx, iso["head"]) and fix.origin_main(fx) == before
    assert not [c for c in calls if c[0] in ("push", "fetch")]
    assert out["checkout"]["status"] in ("up-to-date", "no-remote"), out["checkout"]
    assert (fx["root"] / "src" / "feature.py").is_file(), "the owner's checkout followed the branch"
    assert git(["status", "--porcelain", "--untracked-files=no", "--", "src"], fx["root"])[1] == ""
    assert (fx["root"] / "_plans" / "plan-a" / "kept.md").is_file()
    assert_recorded(fx, iso, out)


def test_no_writable_remote_and_a_checkout_that_could_lose_work_publishes_nothing(tmp_path):
    fx, iso = make(tmp_path, push="none")
    before = fix.local_main(fx)
    (fx["root"] / "src").mkdir(exist_ok=True)
    (fx["root"] / "src" / "feature.py").write_text("mine\n")   # the merge brings this path
    out = land_local.land_local(iso["plan_dir"], auto=True)
    assert (out["action"], out["kind"]) == ("land-parked", "publish-blocked"), out
    assert fix.local_main(fx) == before and iso["tree"].exists()


def test_zero_ci_repo_with_a_bare_remote_is_pushed_and_the_checkout_follows(tmp_path):
    fx, iso = make(tmp_path)
    out = land_local.land_local(iso["plan_dir"], auto=True)
    assert out["action"] == "landed", out
    assert fix.origin_main(fx) == out["merge_sha"] and on_default(fx, iso["head"], "origin")
    assert out["checkout"]["status"] == "fast-forwarded", out["checkout"]
    assert fix.local_main(fx) == out["merge_sha"]
    start = tp.events(iso["plan_dir"], "plan_land_start")
    assert [(e["lane"], e["auto"]) for e in start] == [("local", True)]
    assert_recorded(fx, iso, out)


def test_without_auto_nothing_is_published_and_a_merge_by_hand_is_finished(tmp_path):
    fx, iso = make(tmp_path)
    before = fix.origin_main(fx)
    out = land_local.land_local(iso["plan_dir"])
    assert (out["action"], out["kind"]) == ("land-parked", "merge-needs-person"), out
    assert fix.origin_main(fx) == before and iso["tree"].exists()
    subprocess.run(out["command"], shell=True, check=True)
    done = land_local.land_local(iso["plan_dir"])
    assert done["action"] == "landed" and done["merge_sha"] == out["merged_sha"], done
    assert_recorded(fx, iso, done)


def test_a_killed_run_is_seen_when_pushes_go_to_another_repository(tmp_path, monkeypatch):
    fx, iso = make(tmp_path)
    other = tmp_path / "push.git"
    git(["clone", "-q", "--bare", str(fx["origin"]), str(other)], tmp_path, check=True)
    git(["remote", "set-url", "--push", "origin", str(other)], fx["root"], check=True)

    def killed(*a):
        raise tp.subprocess.SubprocessError("killed")
    with monkeypatch.context() as patch:
        patch.setattr(land_local, "_landed", killed)
        with pytest.raises(tp.subprocess.SubprocessError):
            land_local.land_local(iso["plan_dir"], auto=True)
    pushed = git(["rev-parse", "main"], other, check=True)[1]
    out = land_local.land_local(iso["plan_dir"], auto=True)
    assert (out["action"], out.get("merge_sha")) == ("landed", pushed), out
    assert git(["rev-parse", "main"], other, check=True)[1] == pushed, "never merged twice"


def test_a_conflict_that_only_the_merged_tree_shows_is_caught_before_publish(tmp_path):
    # Each side passes alone: only the merge holds both files.
    fx, iso = make(tmp_path, built=True,
                   gates={"marker-gate": tp.gate("! { test -f src/feature.py && test -f src/other.py; }")})
    moved = fix.main_side(fx, "src/other.py", "O = 1\n")
    out = land_local.land_local(iso["plan_dir"], auto=True)
    assert out["action"] == "land-repair", out
    assert fix.origin_main(fx) == moved and ref(fx, "refs/plan-lands/plan-a") is None
    assert (iso["tree"] / "src" / "other.py").is_file(), "the repair session sees what it was tested against"
    assert not list((fx["root"] / ".plan-worktrees").glob("*__local-*"))


def test_a_gate_red_then_green_on_the_same_tree_is_never_published(tmp_path, monkeypatch):
    green = tmp_path / "green"
    fx, iso = make(tmp_path, gates={"marker-gate": tp.gate(f"test -e {green}")})
    before = fix.origin_main(fx)
    first = land_local.land_local(iso["plan_dir"], auto=True)
    assert first["kind"] == "gate-base-differs", first      # red on the base too: no repair round
    base = tp.state(iso["state"])["base_sha"]
    green.touch()
    calls, real = [], land_local.git
    monkeypatch.setattr(land_local, "git", lambda args, *a, **kw: calls.append(args) or real(args, *a, **kw))
    out = land_local.land_local(iso["plan_dir"], auto=True)
    assert (out["action"], out["kind"]) == ("land-parked", "gate-flaky"), out
    assert tp.state(iso["state"])["base_sha"] == base and tp.state(iso["state"])["plan_head"] == iso["head"]
    assert not [c for c in calls if c[0] == "push"] and fix.origin_main(fx) == before
    assert ref(fx, "refs/plan-lands/plan-a") is None
    fix.work(iso["tree"], "src/feature.py", "F = 2\n")    # the plan changes: the hold clears
    assert land_local.land_local(iso["plan_dir"], auto=True)["action"] == "landed"


def test_a_merge_conflict_parks_before_any_gate(tmp_path):
    fx, iso = make(tmp_path)
    moved = fix.main_side(fx, "src/feature.py", "F = 2\n")
    out = land_local.land_local(iso["plan_dir"], auto=True)
    assert (out["action"], out["kind"]) == ("land-parked", "sync-conflict"), out
    assert fix.origin_main(fx) == moved


@pytest.mark.parametrize("push", ["remote", "none"])
def test_publish_is_refused_when_the_default_branch_moved_during_the_gates(tmp_path, push):
    # The gate itself moves the default branch: after the pin, before the publish.
    root = tmp_path / "proj"
    if push == "remote":
        script = (f"git -C {root} commit-tree -p refs/remotes/origin/main -m racer "
                  f"'refs/remotes/origin/main^{{tree}}' | xargs -I@ git -C {root} push -q origin @:refs/heads/main")
    else:
        script = (f"git -C {root} -c user.name=r -c user.email=r@x commit -q --allow-empty -m racer")
    fx, iso = make(tmp_path, push=push, gates={"marker-gate": tp.gate(script)})
    out = land_local.land_local(iso["plan_dir"], auto=True)
    assert (out["action"], out["kind"]) == ("land-parked", "default-moved"), out
    repo = "origin" if push == "remote" else "root"
    assert not on_default(fx, iso["head"], repo)
    assert git(["log", "-1", "--format=%s", "main"], fx[repo])[1] == "racer"
    assert ref(fx, "refs/plan-lands/plan-a") is None and iso["tree"].exists()


def two_commits(fx):
    """The default branch gets a second commit, so a rewind to its first one is a real move."""
    git(["-c", "user.name=r", "-c", "user.email=r@x", "commit", "-q", "--allow-empty", "-m", "later"],
        fx["root"], check=True)


MOVES = {"rewind": ["reset", "-q", "--keep", "HEAD~1"], "switch": ["checkout", "-q", "-b", "other"]}


@pytest.mark.parametrize("move", MOVES)
def test_a_checkout_that_moves_just_before_the_merge_is_not_published_into(tmp_path, move, monkeypatch):
    fx, iso = make(tmp_path, push="none")
    two_commits(fx)
    real = land_local.lpm._removable

    def racing(*a):
        git(MOVES[move], fx["root"], check=True)
        return real(*a)

    monkeypatch.setattr(land_local.lpm, "_removable", racing)
    out = land_local.land_local(iso["plan_dir"], auto=True)
    assert out["action"] == "land-parked", out
    assert out["kind"] == {"rewind": "default-moved", "switch": "publish-blocked"}[move], out
    assert not on_default(fx, iso["head"]) and not (fx["root"] / "src" / "feature.py").exists()


@pytest.mark.parametrize("move", MOVES)
def test_the_printed_command_refuses_a_checkout_that_moved_after_the_park(tmp_path, move):
    fx, iso = make(tmp_path, push="none")
    two_commits(fx)
    out = land_local.land_local(iso["plan_dir"])
    git(MOVES[move], fx["root"], check=True)
    head = ref(fx, "HEAD")
    assert subprocess.run(out["command"], shell=True, check=False).returncode != 0, out["command"]
    assert ref(fx, "HEAD") == head and not on_default(fx, iso["head"])


@pytest.mark.parametrize("printed", ["local-publish", "catch-up"])
def test_a_printed_command_keeps_an_ignored_file_in_the_checkout(tmp_path, printed):
    fx, iso = make(tmp_path, push="none" if printed == "local-publish" else "remote")
    if printed == "local-publish":
        name, command = "src/feature.py", land_local.land_local(iso["plan_dir"])["command"]
    else:                                          # what a land prints when its own fetch failed
        name = "local.cfg"
        fix.main_side(fx, name, "theirs\n")
        command = land_local.lpm.safe_fast_forward(lst.context(iso["plan_dir"]), "offline")["command"]
    # git also refuses over the untracked plan record; move it so only the ignored file is in the way.
    (fx["root"] / "_plans").rename(tmp_path / "record-aside")
    mine = fx["root"] / name
    (fx["root"] / ".git" / "info" / "exclude").write_text(name + "\n")
    mine.parent.mkdir(parents=True, exist_ok=True)
    mine.write_text("mine\n")
    rc = subprocess.run(command, shell=True, check=False).returncode
    assert mine.read_text() == "mine\n" and rc != 0, command


@pytest.mark.parametrize("then", ["as-parked", "checked-out", "moved"])
def test_the_printed_command_for_a_branch_no_checkout_holds(tmp_path, then):
    fx, iso = make(tmp_path, push="none")
    git(["checkout", "-q", "-b", "other"], fx["root"], check=True)
    out = land_local.land_local(iso["plan_dir"])
    assert "update-ref" in out["command"], out
    if then == "checked-out":
        git(["checkout", "-q", "main"], fx["root"], check=True)
    elif then == "moved":
        git(["branch", "-f", "main", iso["head"] + "~1"], fx["root"], check=True)
        two = git(["commit-tree", "-p", "main", "-m", "racer", "main^{tree}"], fx["root"], check=True)[1]
        git(["update-ref", "refs/heads/main", two], fx["root"], check=True)
    before = fix.local_main(fx)
    rc = subprocess.run(out["command"], shell=True, check=False).returncode
    if then != "as-parked":
        assert rc != 0 and fix.local_main(fx) == before
        return
    assert rc == 0
    done = land_local.land_local(iso["plan_dir"])
    assert done["action"] == "landed" and done["merge_sha"] == out["merged_sha"], done


CHANGES = {  # what a person changes while the gates run: (the repo at the start, git arguments, the park)
    "push-disabled": ("remote", f"remote set-url --push origin {DISABLED}", "remote-changed"),
    "remote-removed": ("remote", "remote remove origin", "remote-changed"),
    "url-replaced": ("remote", "remote set-url --push origin {copy}", "remote-changed"),
    "remote-added": ("none", "remote add origin {copy}", "remote-changed"),
    "default-renamed": ("remote", "symbolic-ref refs/remotes/origin/HEAD refs/remotes/origin/trunk",
                        "default-renamed"),
}


@pytest.mark.parametrize("auto", [True, False])
@pytest.mark.parametrize("change", CHANGES)
def test_what_changed_during_the_gates_is_read_again_before_publishing(tmp_path, change, auto):
    push, args, kind = CHANGES[change]
    root, copy = tmp_path / "proj", tmp_path / "copy.git"
    # the copy holds the same commits, so a lease alone would let a push to it through
    script = f"git clone -q --bare {root} {copy}; git -C {root} {args.format(copy=copy)}"
    fx, iso = make(tmp_path, push=push, gates={"marker-gate": tp.gate(script)})
    before = (fix.local_main(fx), fix.origin_main(fx))
    out = land_local.land_local(iso["plan_dir"], auto=auto)
    assert (out["action"], out.get("kind")) == ("land-parked", kind), out
    assert "command" not in out
    assert (fix.local_main(fx), fix.origin_main(fx)) == before
    assert git(["log", "--format=%H", "main"], copy)[1].count(iso["head"]) == 0
    assert ref(fx, "refs/plan-lands/plan-a") is None


def test_a_skill_gate_reads_the_merged_tree_and_its_pass_carries_to_the_next_run(tmp_path):
    fx, iso = make(tmp_path, gates={"marker-gate": {"kind": "skill", "skill": "review"}})
    first = land_local.land_local(iso["plan_dir"], auto=True)
    assert first["action"] == "invoke-skill", first
    (tree,) = (fx["root"] / ".plan-worktrees").glob("*__local-*")
    assert str(tree) in first["args"], "the skill is pointed at the merged tree"
    assert land.land_record(iso["plan_dir"], "marker-gate", "pass")["action"] == "land-gate-recorded"
    out = land_local.land_local(iso["plan_dir"], auto=True)
    assert out["action"] == "landed", out
    assert tp.events(iso["plan_dir"], "plan_land_complete")[-1]["restarts"] == 0
    assert_recorded(fx, iso, out)


@pytest.mark.parametrize("auto", [True, False])
def test_a_push_that_only_one_destination_takes_parks_and_names_both(tmp_path, auto):
    fx, iso = make(tmp_path)
    refusing = tmp_path / "refusing.git"
    git(["clone", "-q", "--bare", str(fx["origin"]), str(refusing)], tmp_path, check=True)
    hook = refusing / "hooks" / "pre-receive"
    hook.write_text("#!/bin/sh\nexit 1\n")
    hook.chmod(0o755)
    for url in (fx["origin"], refusing):
        git(["remote", "set-url", "--add", "--push", "origin", str(url)], fx["root"], check=True)
    out = land_local.land_local(iso["plan_dir"], auto=auto)
    if not auto:
        assert subprocess.run(out["command"], shell=True, check=False).returncode != 0
        out = land_local.land_local(iso["plan_dir"])
    for _ in range(2):
        assert (out["action"], out.get("kind")) == ("land-parked", "partial-push"), out
        assert str(fx["origin"]) in out["brief"] and str(refusing) in out["brief"]
        assert ref(fx, "refs/plan-lands/plan-a") is None and iso["tree"].exists()
        out = land_local.land_local(iso["plan_dir"], auto=True)


def test_a_repair_never_merges_into_a_plan_tree_that_switched_branch(tmp_path):
    fx, iso = make(tmp_path)
    git(["checkout", "-q", "-b", "other"], iso["tree"], check=True)
    head = git(["rev-parse", "HEAD"], iso["tree"])[1]
    moved = fix.main_side(fx, "src/other.py", "O = 1\n")
    git(["fetch", "-q", "origin"], fx["root"], check=True)
    with pytest.raises(land_local.Stop) as stopped:
        land_local._sync_for_repair(lst.context(iso["plan_dir"]), moved)
    assert stopped.value.kind == "plan-branch-not-checked-out"
    assert git(["rev-parse", "HEAD"], iso["tree"])[1] == head


@pytest.mark.parametrize("verb", ["land-record", "land-verify"])
def test_the_owners_answer_continues_in_the_local_lane(tmp_path, verb):
    if verb == "land-record":
        gates = {"marker-gate": {"kind": "skill", "skill": "review"}}
        answer = tp.SimpleNamespace(gate="marker-gate", status="passed", findings_count=None, result_file=None)
    else:
        gates = {"marker-gate": tp.gate("echo 'VERIFIER: on_box_human'; exit 2", indeterminate_exit=2)}
        answer = tp.SimpleNamespace(decision="verified-on-box", note="read it")
    fx, iso = make(tmp_path, gates=gates)
    land_local.land_local(iso["plan_dir"], auto=True)
    out = land.CLI[verb](str(iso["plan_dir"]), answer)
    assert out["recorded"], out
    if verb == "land-record":
        assert out["action"] == "landed", out
    else:                       # verified on-box: a person still publishes
        assert out["kind"] == "merge-needs-person", out
    assert tp.events(iso["plan_dir"], "plan_land_complete")[-1]["lane"] == "local"


def test_an_upstream_rollback_after_the_tip_check_is_never_undone_by_the_push(tmp_path, monkeypatch):
    fx, iso = make(tmp_path)
    two_commits(fx)
    git(["push", "-q", "origin", "HEAD:refs/heads/main"], fx["root"], check=True)
    rolled, older = (git(["rev-parse", r], fx["origin"])[1] for r in ("refs/heads/main", "refs/heads/main~1"))
    real = land_local._push_argv

    def rollback_then_push(ctx, base, merged):
        git(["update-ref", "refs/heads/main", older, rolled], fx["origin"], check=True)
        return real(ctx, base, merged)

    monkeypatch.setattr(land_local, "_push_argv", rollback_then_push)
    out = land_local.land_local(iso["plan_dir"], auto=True)
    assert (out["action"], out.get("kind")) == ("land-parked", "default-moved"), out
    assert git(["rev-parse", "refs/heads/main"], fx["origin"])[1] == older
    assert not on_default(fx, iso["head"], "origin")
