"""PL-01 — worktree isolation mechanism (contract §2 M3, §3 rules 5-7, §4).

The END-TO-END proof is `skills/plan-execute/fixtures/worktree-parallel/run.sh`:
three concurrent members, a producer-first merge, and both planted failures. This
file covers the paths that proof cannot cheaply reach — the ones where being
wrong destroys work rather than merely failing:

  * containment DETECTION (§3 rule 6) — advisory containment is worth nothing
    unless a member that ignored its worktree is actually caught;
  * cleanup NEVER force-deleting a branch that still carries unmerged commits,
    even when the operator forced the worktree removal;
  * the base-ref VERIFICATION that S02 §4 says not to skip;
  * `verify.gate_cwd` sending a member's gates into that member's worktree and
    leaving the integration session's gates on the merged tree.

Every check runs against a real git repository. Run:
    scripts/pytest-m -q skills/plan-execute/scripts/test_worktree.py
"""

import json
import os
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS))

import closeout_pipeline as cp  # noqa: E402
import commit_preflight as cpf  # noqa: E402
import commit_rework as crw  # noqa: E402
import manifest_io as mio  # noqa: E402
import verify as vfy  # noqa: E402
import worktree as wt  # noqa: E402


def _repo(tmp_path):
    root = tmp_path / "proj"
    (root / "src").mkdir(parents=True)
    (root / "src" / "alpha.py").write_text("A = 1\n")
    (root / "src" / "beta.py").write_text("B = 1\n")
    (root / ".gitignore").write_text("__pycache__/\n*.pyc\n")
    wt.git(["init", "-q", "-b", "main"], root, check=True)
    wt.git(["config", "user.email", "t@example.com"], root, check=True)
    wt.git(["config", "user.name", "T"], root, check=True)
    wt.git(["add", "-A"], root, check=True)
    wt.git(["commit", "-q", "-m", "base"], root, check=True)
    return root


def _manifest():
    return {
        "plan_schema_version": 4,
        "sessions": [
            {"id": "s01", "items": ["i1"],
             "dispatch": {"parallel_group": "g", "isolation": "worktree", "depends_on": []}},
            {"id": "s02", "items": ["i2"],
             "dispatch": {"parallel_group": "g", "isolation": "worktree", "depends_on": []}},
            {"id": "s03", "items": ["i3"],
             "dispatch": {"integrates_group": "g", "depends_on": ["s01", "s02"]}},
        ],
        "items": [{"id": "i1", "touches": "src/alpha.py"},
                  {"id": "i2", "touches": "src/beta.py"},
                  {"id": "i3", "touches": "src"}],
    }


@pytest.fixture
def group(tmp_path, monkeypatch):
    monkeypatch.setenv(wt.STAGGER_MS_ENV, "0")
    root = _repo(tmp_path)
    plan_dir = root / "_plans" / "fixture"
    plan_dir.mkdir(parents=True)
    m = _manifest()
    paths = wt.prepare_members(plan_dir, m, ["s01", "s02"], project_root=root)
    return {"root": root, "plan_dir": plan_dir, "manifest": m, "paths": paths}


# ------------------------------------------------------- creation + base ref
def test_members_get_distinct_worktrees_off_the_pinned_base(group):
    assert len(set(group["paths"].values())) == 2
    state = wt.load_state(group["plan_dir"], "g")
    base = state["base_ref"]
    for path in group["paths"].values():
        # `git worktree add -b` with no start-point bases on local HEAD (S02 §4).
        # These were given an explicit start-point, so each one IS the base.
        assert wt.git(["rev-parse", "HEAD"], Path(path))[1] == base


def test_pinned_base_survives_a_commit_landing_mid_flight(group):
    root, plan_dir = group["root"], group["plan_dir"]
    before = wt.load_state(plan_dir, "g")["base_ref"]
    (root / "later.txt").write_text("landed mid-flight\n")
    wt.git(["add", "-A"], root, check=True)
    wt.git(["commit", "-q", "-m", "later"], root, check=True)
    wt.prepare_members(plan_dir, group["manifest"], ["s01"], project_root=root)
    assert wt.load_state(plan_dir, "g")["base_ref"] == before


def test_a_drifted_worktree_is_refused_rather_than_dispatched_into(group):
    """KNOWN POSITIVE for the base-ref check: rewrite a member's branch onto an
    unrelated root and confirm `prepare_members` refuses instead of merging
    unrelated history into the integration tree later."""
    path = Path(group["paths"]["s01"])
    wt.git(["checkout", "-q", "--orphan", "detached"], path, check=True)
    wt.git(["commit", "-q", "--allow-empty", "-m", "unrelated root"], path, check=True)
    with pytest.raises(wt.WorktreeError, match="NOT based on the group's pinned base ref"):
        wt.prepare_members(group["plan_dir"], group["manifest"], ["s01"],
                           project_root=group["root"])


# ------------------------------------------------------------- containment
def test_containment_catches_a_member_that_wrote_into_the_shared_tree(group):
    """Contract §3 rule 6. Containment is ADVISORY — nothing confines a member to
    its worktree — so the integration session has to DETECT the violation. If
    this stops firing, an isolated group silently degrades to the shared tree it
    was declared to escape."""
    (group["root"] / "src" / "alpha.py").write_text("A = 'written in the SHARED tree'\n")
    rep = wt.containment_report(group["plan_dir"], group["manifest"], "g")
    assert [s["session"] for s in rep["stray"]] == ["s01"]
    assert rep["stray"][0]["paths"] == ["src/alpha.py"]


def test_containment_ignores_edits_that_predate_the_group(tmp_path, monkeypatch):
    """The baseline (§3 rule 7) is what keeps integration from sweeping up an
    unrelated edit that was already in the tree. A control, not decoration: with
    the baseline dropped this would report a stray write that no member made."""
    monkeypatch.setenv(wt.STAGGER_MS_ENV, "0")
    root = _repo(tmp_path)
    (root / "src" / "alpha.py").write_text("A = 'dirty BEFORE the group ran'\n")
    plan_dir = root / "_plans" / "fixture"
    plan_dir.mkdir(parents=True)
    m = _manifest()
    wt.prepare_members(plan_dir, m, ["s01", "s02"], project_root=root)
    assert wt.containment_report(plan_dir, m, "g")["stray"] == []


def test_a_stray_write_refuses_the_merge(group):
    (group["root"] / "src" / "alpha.py").write_text("A = 'shared tree'\n")
    res = wt.merge_group(group["plan_dir"], group["manifest"], "g",
                         integration_session="s03")
    assert res["status"] == "containment"
    assert res["merged"] == []


# ------------------------------------------------------------------ commits
def test_the_orchestrator_commits_a_member_and_the_member_never_has_to(group):
    path = Path(group["paths"]["s01"])
    (path / "src" / "alpha.py").write_text("A = 2\n")
    sha = wt.commit_member(group["plan_dir"], group["manifest"], "s01", "m")
    assert sha and wt.git(["rev-parse", "HEAD"], path)[1] == sha
    # And it lands on the member's OWN branch, not the shared checkout.
    assert wt.git(["rev-parse", "HEAD"], group["root"])[1] != sha
    assert wt.commit_member(group["plan_dir"], group["manifest"], "s01", "m") is None


def test_a_member_commit_never_stages_the_plans_directory(group):
    """2026-09-24: the review gate wrote its findings ledger into the member's
    FROZEN `_plans/` copy, `git add -A` committed it, and §8.b then refused every
    later ship of the plan. A tree dirty ONLY under `_plans/` commits nothing."""
    path = Path(group["paths"]["s01"])
    ledger = path / "_plans" / "fixture" / "_verify_state" / "s01.medium.claude.findings.ndjson"
    ledger.parent.mkdir(parents=True, exist_ok=True)
    ledger.write_text("{}\n")
    assert wt.commit_member(group["plan_dir"], group["manifest"], "s01", "m") is None
    (path / "src" / "alpha.py").write_text("A = 2\n")
    sha = wt.commit_member(group["plan_dir"], group["manifest"], "s01", "m")
    files = wt.git(["show", "--name-only", "--format=", sha], path)[1].split()
    assert files == ["src/alpha.py"], files


def _install_hook(root, body):
    """Write a pre-commit hook into the SHARED .git (worktrees share hooks)."""
    rc, hooks, _ = wt.git(["rev-parse", "--git-common-dir"], root)
    assert rc == 0
    d = Path(root) / hooks if not Path(hooks).is_absolute() else Path(hooks)
    h = d / "hooks" / "pre-commit"
    h.parent.mkdir(parents=True, exist_ok=True)
    h.write_text(body)
    h.chmod(0o755)


def test_a_formatting_hook_that_rewrites_files_does_not_fail_the_commit(group):
    """end-of-file-fixer / trailing-whitespace fail the FIRST commit and fix the
    files. One re-stage-and-retry is the standard response; without it the
    orchestrator halts the plan on a hook that already did its job."""
    path = Path(group["paths"]["s01"])
    (path / "src" / "alpha.py").write_text("A = 2")  # no trailing newline
    _install_hook(group["root"], "#!/bin/sh\n"
                  "f=src/alpha.py\n"
                  '[ -s "$f" ] && [ "$(tail -c1 "$f")" != "" ] || exit 0\n'
                  'printf "\\n" >> "$f"\n'
                  'echo "fix end of files....Failed" >&2\n'
                  'echo "- files were modified by this hook" >&2\n'
                  "exit 1\n")
    sha = wt.commit_member(group["plan_dir"], group["manifest"], "s01", "m")
    assert sha, "a formatting hook must not strand the commit"
    assert (path / "src" / "alpha.py").read_text().endswith("\n")


def test_a_hook_that_rewrites_an_UNSTAGED_file_is_still_detected(group):
    """The `` M path`` case, which the MM case above cannot reach.

    `git status --porcelain` puts the staged code in column 1 and the worktree
    code in column 2, so a tracked file the hook rewrote but the member never
    touched prints with a LEADING SPACE. Read that output through `git(...)`'s
    default `strip=True` and the first line loses that space, every column
    shifts left, and the hook rewrite reads as a clean tree — the retry never
    fires and `commit_member` raises on a hook that already did its job.

    The file the hook rewrites must sort FIRST (`src/alpha.py` before
    `src/beta.py`), because stripping only damages the first line."""
    path = Path(group["paths"]["s02"])
    (path / "src" / "beta.py").write_text("B = 2\n")          # the member's own edit, staged
    _install_hook(group["root"], "#!/bin/sh\n"
                  "f=src/alpha.py\n"
                  'grep -q FIXED "$f" && exit 0\n'
                  'echo "# FIXED" >> "$f"\n'
                  'echo "ruff format: reformatted src/alpha.py" >&2\n'
                  "exit 1\n")
    sha = wt.commit_member(group["plan_dir"], group["manifest"], "s02", "m")
    assert sha, "a hook rewriting an unstaged tracked file must not strand the commit"
    assert "FIXED" in (path / "src" / "alpha.py").read_text()


def test_a_hook_that_GENERATES_a_file_is_still_detected(group):
    """A generating hook (pip-compile, `go mod tidy`, terraform-docs) writes a
    NEW file rather than rewriting a tracked one, so its only trace is a ``??``
    line. `git add -A` ran moments earlier, so an untracked file after the
    failed commit can only be the hook's doing — excluding ``??`` makes the
    retry miss it and strands a commit the hook already prepared."""
    path = Path(group["paths"]["s02"])
    (path / "src" / "beta.py").write_text("B = 2\n")
    _install_hook(group["root"], "#!/bin/sh\n"
                  "f=src/generated.txt\n"
                  '[ -f "$f" ] && exit 0\n'
                  'echo GENERATED > "$f"\n'
                  'echo "ruff format: reformatted src/generated.txt" >&2\n'
                  "exit 1\n")
    sha = wt.commit_member(group["plan_dir"], group["manifest"], "s02", "m")
    assert sha, "a generating hook must not strand the commit"
    rc, out, _ = wt.git(["show", "--name-only", "--format=", sha], path)
    assert "src/generated.txt" in out, "the generated file must land in the commit"


def test_a_real_hook_refusal_still_fails_the_commit(group):
    """The known-negative: a hook that refuses WITHOUT touching the tree (a
    ratchet, a lint error) must still surface, not be retried into success."""
    path = Path(group["paths"]["s01"])
    (path / "src" / "alpha.py").write_text("A = 3\n")
    _install_hook(group["root"], "#!/bin/sh\necho 'RATCHET: blocked' >&2\nexit 1\n")
    with pytest.raises(wt.WorktreeError):
        wt.commit_member(group["plan_dir"], group["manifest"], "s01", "m")


def test_commit_member_is_a_noop_for_a_non_isolated_session(group):
    m = group["manifest"]
    m["sessions"][0]["dispatch"].pop("isolation")
    assert wt.commit_member(group["plan_dir"], m, "s01", "m") is None


# ------------------------------------------------------------------ cleanup
def test_cleanup_preserves_a_worktree_holding_git_invisible_output(group):
    """The S02 §6 shape: real output in a path git cannot see. The barred
    mechanism destroyed it silently; this one must refuse and say so."""
    path = Path(group["paths"]["s01"])
    (path / ".gitignore").write_text("__pycache__/\n*.pyc\n*.bin\n")
    wt.git(["add", "-A"], path, check=True)
    wt.git(["commit", "-q", "-m", "ignore rule"], path, check=True)
    (path / "output.bin").write_text("real, and invisible to git status\n")
    assert wt._porcelain(path) == [], "the plant must be invisible to plain git status"
    res = wt.cleanup_group(group["plan_dir"], "g")
    assert [p["session"] for p in res["preserved"]] == ["s01"]
    assert (path / "output.bin").exists()


def test_cleanup_ignores_tool_caches(group):
    cache = Path(group["paths"]["s01"]) / "src" / "__pycache__"
    cache.mkdir()
    (cache / "alpha.cpython-313.pyc").write_text("x")
    res = wt.cleanup_group(group["plan_dir"], "g")
    assert res["preserved"] == [], res["preserved"]
    assert set(res["removed"]) == {"s01", "s02"}


def test_cleanup_never_force_deletes_a_branch_carrying_unmerged_commits(group):
    """`--force` covers the WORKTREE only. Nothing overrides the branch check:
    cleanup uses `git branch -d`, never `-D`, so unmerged work always survives
    the operator's own impatience."""
    path = Path(group["paths"]["s01"])
    (path / "src" / "alpha.py").write_text("A = 'never merged'\n")
    wt.commit_member(group["plan_dir"], group["manifest"], "s01", "m")
    (path / "scratch.txt").write_text("still dirty\n")
    res = wt.cleanup_group(group["plan_dir"], "g", force=True)
    kept = {b["branch"] for b in res["branches_kept"]}
    assert "plan/g/s01" in kept, res
    assert wt.git(["rev-parse", "--verify", "refs/heads/plan/g/s01"],
                  group["root"])[0] == 0


# ----------------------------------------------------------------- gate cwd
def test_member_gates_run_inside_that_members_worktree(group):
    """Contract M4. A gate reading the working tree would otherwise test its
    peers' half-finished edits."""
    g = {"cwd": str(group["root"]), "argv": ["true"]}
    assert vfy.gate_cwd(group["plan_dir"], "s01", g) == group["paths"]["s01"]


def test_a_gate_subdirectory_keeps_its_position_under_the_worktree(group):
    g = {"cwd": str(group["root"] / "src"), "argv": ["true"]}
    assert vfy.gate_cwd(group["plan_dir"], "s01", g) == str(
        Path(group["paths"]["s01"]) / "src"
    )


def test_a_skill_gate_with_no_declared_cwd_still_lands_in_the_worktree(group):
    """`shipping._resolve_gate` gives a skill-kind gate no `cwd` at all. If that
    absence fell through as "no redirect", every skill gate would run against the
    shared tree its peers are still editing."""
    assert vfy.gate_cwd(group["plan_dir"], "s01", {"kind": "skill", "skill": "x"}) == \
        group["paths"]["s01"]
    assert vfy.gate_cwd(group["plan_dir"], "s03", {"kind": "skill", "skill": "x"}) is None


def test_the_integration_sessions_gates_stay_on_the_merged_tree(group):
    """The whole point of §3 rule 3: the integration gate set must test the
    MERGED tree. Redirecting it into a worktree would test the pre-merge state
    and let the clean-merge-but-broken failure through."""
    g = {"cwd": str(group["root"]), "argv": ["true"]}
    assert vfy.gate_cwd(group["plan_dir"], "s03", g) == str(group["root"])


# --------------------------------------------------------------------- merge
def test_producer_first_order_is_manifest_document_order(group):
    for sid, name in (("s01", "alpha"), ("s02", "beta")):
        p = Path(group["paths"][sid])
        (p / "src" / f"{name}.py").write_text(f"{name.upper()} = 2\n")
        wt.commit_member(group["plan_dir"], group["manifest"], sid, "m")
    res = wt.merge_group(group["plan_dir"], group["manifest"], "g",
                         integration_session="s03")
    assert res["status"] == "merged"
    assert res["merged"] == ["s01", "s02"]
    assert (group["root"] / "src" / "alpha.py").read_text() == "ALPHA = 2\n"
    assert (group["root"] / "src" / "beta.py").read_text() == "BETA = 2\n"


def test_the_integration_review_base_is_the_tree_before_the_member_merges(group):
    """`begin` merges the members BEFORE the integration session's first
    `dispatch_started`, so a base derived from that timestamp is the merged tip
    and the review surface is EMPTY (model-rating-and-gateways g1-integration,
    2026-09-27: INDETERMINATE twice). The base must be the pre-merge HEAD, so the
    gate reviews the members' combined diff plus any hand conflict resolution."""
    import llm_review_surface as lrs
    import review_context as rvc
    import run_state_io as rsi
    root, plan_dir = group["root"], group["plan_dir"]
    pre_merge = wt.git(["rev-parse", "HEAD"], root)[1]
    for sid, name in (("s01", "alpha"), ("s02", "beta")):
        (Path(group["paths"][sid]) / "src" / f"{name}.py").write_text(f"{name.upper()} = 2\n")
        wt.commit_member(plan_dir, group["manifest"], sid, "m")
    assert wt.merge_group(plan_dir, group["manifest"], "g",
                          integration_session="s03")["status"] == "merged"
    rsi.log_event(plan_dir, "dispatch_started", session_ids=["s03"])
    # Control: the timestamp derivation alone lands on the merged tip -- the defect.
    assert rvc.derive_base(plan_dir, "s03", root) == wt.git(["rev-parse", "HEAD"], root)[1]
    base = rvc.gate_env(plan_dir, "s03", str(root)).get(rvc.BASE_ENV)
    assert base == pre_merge
    assert lrs.diff_stat(str(root), base) == ["src/alpha.py", "src/beta.py"]


def test_a_reworked_member_is_merged_again_and_an_unchanged_one_is_not(group):
    """A member reworked after its merge has new commits on its branch. Skipping
    it by id alone left the integration tree on the pre-rework state and begin
    reported "nothing new"."""
    root, plan_dir, m = group["root"], group["plan_dir"], group["manifest"]
    for sid, name in (("s01", "alpha"), ("s02", "beta")):
        (Path(group["paths"][sid]) / "src" / f"{name}.py").write_text(f"{name.upper()} = 2\n")
        wt.commit_member(plan_dir, m, sid, "m")
    assert wt.merge_group(plan_dir, m, "g", integration_session="s03")["merged"] == ["s01", "s02"]
    (Path(group["paths"]["s01"]) / "src" / "alpha.py").write_text("ALPHA = 3\n")
    wt.commit_member(plan_dir, m, "s01", "rework")
    res = wt.merge_group(plan_dir, m, "g", integration_session="s03")
    assert res["merged"] == ["s01"]
    assert (root / "src" / "alpha.py").read_text() == "ALPHA = 3\n"
    assert wt.merge_group(plan_dir, m, "g", integration_session="s03")["merged"] == []


def test_a_containment_refusal_carries_its_merge_root(group):
    """begin's recovery note aims `reset --hard` at `merge_root`; a refusal that
    carried none fell back to the operator's own checkout."""
    (group["root"] / "src" / "alpha.py").write_text("A = 'shared tree'\n")
    res = wt.merge_group(group["plan_dir"], group["manifest"], "g", integration_session="s03")
    assert res["status"] == "containment"
    assert res["merge_root"] == str(group["root"])   # no plan worktree here: the outer repo


def test_a_second_round_conflict_resets_to_that_rounds_start_not_base_ref(group):
    """After a rework, a later integration round can conflict. Resetting to the
    group's `base_ref` would also undo the merges round one landed; the note must
    name the head THIS round started from."""
    import group_scope as gs
    root, plan_dir, m = group["root"], group["plan_dir"], group["manifest"]
    for sid, name in (("s01", "alpha"), ("s02", "beta")):
        (Path(group["paths"][sid]) / "src" / f"{name}.py").write_text(f"{name.upper()} = 2\n")
        wt.commit_member(plan_dir, m, sid, "m")
    assert wt.merge_group(plan_dir, m, "g", integration_session="s03")["status"] == "merged"
    (root / "src" / "alpha.py").write_text("ALPHA = 'hand fix on the merged tree'\n")
    wt.git(["commit", "-qam", "hand fix"], root, check=True)
    round_two = wt.git(["rev-parse", "HEAD"], root)[1]
    (Path(group["paths"]["s01"]) / "src" / "alpha.py").write_text("ALPHA = 'rework'\n")
    wt.commit_member(plan_dir, m, "s01", "rework")
    res = wt.merge_group(plan_dir, m, "g", integration_session="s03")
    assert res["status"] == "conflict"
    assert res["pre_merge"] == round_two != res["base_ref"]
    assert wt.git(["rev-parse", "HEAD"], root)[1] == round_two     # the abort left it here
    note = gs.merge_recovery(res, "s03")
    assert f"reset --hard {round_two[:12]}" in note
    assert res["base_ref"][:12] not in note


def test_merge_group_skips_containment_when_all_members_already_merged(group):
    """Once every member tip is already merged, uncommitted edits in the merge
    root belong to the integration session's rework, not stray member writes."""
    root, plan_dir, m = group["root"], group["plan_dir"], group["manifest"]
    for sid, name in (("s01", "alpha"), ("s02", "beta")):
        (Path(group["paths"][sid]) / "src" / f"{name}.py").write_text(f"{name.upper()} = 2\n")
        wt.commit_member(plan_dir, m, sid, "m")
    assert wt.merge_group(plan_dir, m, "g", integration_session="s03")["status"] == "merged"
    # Integration session edits a member-declared file during rework without committing yet.
    (root / "src" / "alpha.py").write_text("ALPHA = 'integration rework'\n")
    res = wt.merge_group(plan_dir, m, "g", integration_session="s03")
    assert res["status"] == "merged"
    assert res["merged"] == []
    assert res["containment"] == {"stray": [], "clean": True}
    assert res["merge_root"] == str(root)


def _build_member_plan(tmp_path):
    sys.path.insert(0, str(SCRIPTS.parent.parent / "plan-builder" / "scripts"))
    import build_plan

    root = _repo(tmp_path)
    cl = root / ".claude"
    cl.mkdir(parents=True, exist_ok=True)
    (cl / "deploy-targets.json").write_text("{}")
    (cl / "eval-gates.json").write_text(json.dumps({
        "adv": {"kind": "skill", "skill": "adversarial-review", "args": ""},
    }))
    plan_dir = root / "_plans" / "fixture"
    spec = {
        "title": "Member Preflight Plan",
        "categories": [{"key": "work", "label": "Work"}],
        "items": [{"id": "i1", "title": "Item 1", "category": "work", "touches": "src/alpha.py"}],
        "phases": [],
        "sessions": [{
            "id": "s01", "title": "Member 1", "items": ["i1"], "model": "Sonnet", "prompt": "do it",
            "dispatch": {"parallel_group": "g", "isolation": "worktree", "depends_on": []},
            "verify": {"gates": ["adv"], "on_fail": "rework", "max_rework": 2},
        }],
        "infographic": {
            "type": "phase-journey", "title": "t",
            "phases": [{"num": 1, "name": "P1", "items": ["i1"]}],
            "anchor_now": {"name": "a", "tagline": "b"},
            "anchor_goal": {"name": "c", "tagline": "d"},
        },
    }
    build_plan.build(spec, plan_dir, project_root=str(root))
    manifest = mio.load_manifest(plan_dir)
    paths = wt.prepare_members(plan_dir, manifest, ["s01"], project_root=root)
    return root, plan_dir, manifest, Path(paths["s01"])


def test_member_preflight_precedes_commit_and_review(tmp_path, monkeypatch):
    """REL-02: isolated member preflight runs BEFORE commit_member and BEFORE items
    are marked DONE; commit_member failure preserves BOTH stdout and stderr for
    classify_commit_failure; worker edits stay intact on disk unstaged."""
    import article_block as ab
    import run as runner

    monkeypatch.setenv(wt.STAGGER_MS_ENV, "0")
    root, plan_dir, manifest, member_dir = _build_member_plan(tmp_path)
    (member_dir / "src" / "alpha.py").write_text("A = 42\n")
    ab.apply_mutation(plan_dir / "PLAN.html", "s01", status="DOING", note=None)

    events = []
    real_commit = wt.commit_member

    def fake_preflight(repo_root, changed_paths=None):
        events.append(("preflight", str(repo_root)))
        return {
            "ok": False, "checked_paths": ["src/alpha.py"], "checks_run": ["ruff"],
            "failures": [{"check_id": "ruff", "repairable": True, "returncode": 1,
                          "excerpt": "src/alpha.py:1:1: F401 unused import"}],
            "check_id": "ruff", "repairable": True,
            "excerpt": "src/alpha.py:1:1: F401 unused import",
            "halt_tag": "[ruff] src/alpha.py:1:1: F401 unused import",
        }

    def spy_commit(*a, **kw):
        events.append(("commit_member",))
        return real_commit(*a, **kw)

    monkeypatch.setattr(cpf, "run_staged_preflight", fake_preflight)
    monkeypatch.setattr(wt, "commit_member", spy_commit)

    co_file = tmp_path / "co1.txt"
    co_file.write_text(
        "<plan-execute-closeout>\n"
        '{"session":"s01","result":"DONE","items_completed":["i1"],"items_blocked":[],'
        '"notes":{"i1":"done","s01":"done"},"dispatch_next":true,"human_checkpoint_reason":null}\n'
        "</plan-execute-closeout>\n"
    )
    monkeypatch.setattr(runner, "_missing_dispatch_receipt", lambda *a, **kw: None)
    captured = []
    monkeypatch.setattr(runner, "_out", lambda obj, **kw: captured.append(obj))
    runner.cmd_apply(plan_dir, "s01", co_file)

    assert events == [("preflight", str(member_dir))], "preflight must precede commit_member and block it"
    assert captured and captured[-1]["action"] == "rework" and captured[-1]["check_id"] == "ruff"
    statuses = ab.read_all_statuses((plan_dir / "PLAN.html").read_text())
    assert statuses["i1"] != "DONE" and statuses["s01"] == "PARTIAL"
    assert (member_dir / "src" / "alpha.py").read_text() == "A = 42\n"
    assert wt.git(["diff", "--cached", "--name-only"], member_dir)[1] == ""

    # Second proof: same rework closeout refuses; fresh closeout passes preflight and hits gitleaks on commit_member.
    monkeypatch.setattr(cpf, "run_staged_preflight", lambda *a, **kw: _pf_ok())
    monkeypatch.setattr(wt, "commit_member", real_commit)
    assert crw.member_preflight_and_commit(plan_dir, manifest, mio.session_by_id(manifest)["s01"], "s01", "DONE")["status"] == "stale-closeout"
    cp.persist(plan_dir, "s01", {"session": "s01", "result": "DONE", "items_completed": ["i1"], "items_blocked": [], "notes": {}, "human_checkpoint_reason": None})
    _install_hook(root, "#!/bin/sh\necho 'COMMIT BLOCKED: gitleaks found secret-shaped content in src/alpha.py'\necho 'Fix every COMMIT BLOCKED line above' >&2\nexit 1\n")
    res = crw.member_preflight_and_commit(plan_dir, manifest, mio.session_by_id(manifest)["s01"], "s01", "DONE")
    assert res["status"] == "halted" and res["payload"]["check_id"] == "gitleaks" and res["payload"]["repairable"] is False
    assert (member_dir / "src" / "alpha.py").read_text() == "A = 42\n"
    assert wt.git(["diff", "--cached", "--name-only"], member_dir)[1] == ""


def _pf_ok():
    return {"ok": True, "checked_paths": ["src/alpha.py"], "checks_run": [],
            "failures": [], "check_id": None, "repairable": True, "excerpt": "", "halt_tag": ""}


def test_manual_commit_retry_refuses_hard_stop_and_preserves_attempt_evidence(tmp_path, monkeypatch):
    """Negative regression (Finding 1): manual mode must NOT retry when a hard stop
    fires alongside unstaged edits, and any failed formatter retry must preserve
    evidence from EVERY attempt."""
    import auto_hygiene as ah

    monkeypatch.setenv(wt.STAGGER_MS_ENV, "0")
    root, plan_dir, manifest, member_dir = _build_member_plan(tmp_path)
    (member_dir / "src" / "alpha.py").write_text("A = 7\n")
    marker = tmp_path / "hook_runs.txt"
    monkeypatch.setattr(cpf, "run_staged_preflight", lambda *a, **kw: _pf_ok())
    _install_hook(
        root,
        f'#!/bin/sh\necho run >> "{marker}"\nif [ "$(wc -l < "{marker}")" -eq 1 ]; then\n'
        '  echo "# rewrite" >> src/alpha.py\n  echo "COMMIT BLOCKED: gitleaks found secret-shaped content in src/alpha.py"\n  exit 1\nfi\n'
        'echo "src/alpha.py:1:1: F401 unused import" >&2\nexit 1\n',
    )
    res = crw.member_preflight_and_commit(plan_dir, manifest, mio.session_by_id(manifest)["s01"], "s01", "DONE")
    assert res["status"] == "halted" and res["payload"]["check_id"] == "gitleaks" and res["payload"]["repairable"] is False
    assert len(marker.read_text().splitlines()) == 1, "hard stop must never retry"

    # Part B: a recognized formatter failure that still fails on retry preserves both attempts.
    marker2 = tmp_path / "fmt_runs.txt"
    _install_hook(
        root,
        f'#!/bin/sh\necho run >> "{marker2}"\nif [ "$(wc -l < "{marker2}")" -eq 1 ]; then\n'
        '  echo "# formatted" >> src/alpha.py\n  echo "ruff format: reformatted src/alpha.py" >&2\n  exit 1\nfi\n'
        'echo "src/alpha.py:1:1: F401 unused import" >&2\nexit 1\n',
    )
    wt.git(["add", "src/alpha.py"], member_dir, check=True)
    rc, out, err = ah.safe_commit_with_autofix_retry(member_dir, ["commit", "-m", "fmt"], plan_dir, "s01", auto_mode=False)
    assert rc != 0 and len(marker2.read_text().splitlines()) == 2
    combined = f"{out}\n{err}"
    assert "ruff format: reformatted src/alpha.py" in combined and "F401 unused import" in combined


def test_nothing_to_commit_phrase_cannot_suppress_hard_stop_or_nonempty_index(tmp_path, monkeypatch):
    """Negative regression (Finding 5): 'nothing to commit' in hook output must never
    suppress a hard stop or accept a no-op when the index is non-empty."""
    monkeypatch.setenv(wt.STAGGER_MS_ENV, "0")
    root, plan_dir, manifest, member_dir = _build_member_plan(tmp_path)
    (member_dir / "src" / "alpha.py").write_text("A = 9\n")
    monkeypatch.setattr(cpf, "run_staged_preflight", lambda *a, **kw: _pf_ok())
    _install_hook(root, '#!/bin/sh\necho "COMMIT BLOCKED: gitleaks found secret-shaped content in src/alpha.py"\necho "nothing to commit, working tree clean" >&2\nexit 1\n')
    res = crw.member_preflight_and_commit(plan_dir, manifest, mio.session_by_id(manifest)["s01"], "s01", "DONE")
    assert res["status"] == "halted" and res["payload"]["check_id"] == "gitleaks" and res["payload"]["repairable"] is False

    # Part B: plain 'nothing to commit' with a non-empty index still raises WorktreeError.
    _install_hook(root, '#!/bin/sh\necho "nothing to commit, working tree clean"\nexit 1\n')
    with pytest.raises(wt.WorktreeError):
        wt.commit_member(plan_dir, manifest, "s01", "should-fail")


def test_unstage_preserves_unrelated_staged_and_member_requires_sha(tmp_path, monkeypatch):
    """Regressions (Findings 1 & 2): non-isolated unstage must not clear unrelated staged
    files, and any isolated member claiming items_completed must produce a commit sha."""
    monkeypatch.setenv(wt.STAGGER_MS_ENV, "0")
    root, plan_dir, manifest, member_dir = _build_member_plan(tmp_path)
    (root / "unrelated.txt").write_text("keep staged\n")
    (root / "scoped.txt").write_text("unstage only me\n")
    wt.git(["add", "unrelated.txt", "scoped.txt"], root, check=True)
    assert crw.unstage_cleanly(root) is False
    assert set(wt.git(["diff", "--cached", "--name-only"], root)[1].splitlines()) == {"unrelated.txt", "scoped.txt"}
    assert crw.unstage_cleanly(root, ["scoped.txt"]) is True
    assert wt.git(["diff", "--cached", "--name-only"], root)[1].splitlines() == ["unrelated.txt"]

    (member_dir / "src" / "alpha.py").write_text("A = 11\n")
    monkeypatch.setattr(cpf, "run_staged_preflight", lambda *a, **kw: _pf_ok())
    monkeypatch.setattr(wt, "commit_member", lambda *a, **kw: None)
    res = crw.member_preflight_and_commit(plan_dir, manifest, mio.session_by_id(manifest)["s01"], "s01", "DONE", items_completed=["i1"])
    assert res["status"] == "halted" and res["payload"]["check_id"] == "missing_evidence" and res["payload"]["repairable"] is False


def test_preflight_digest_invalidation_and_verify_finalize_halt_refusal(tmp_path, monkeypatch):
    """Regressions (Findings 3 & 4): cached preflight_passed must re-run when working-tree
    digest changes, and verify_finalize must refuse commit_preflight_halted state."""
    import plan_scope as pscope

    root, plan_dir, manifest, _ = _build_member_plan(tmp_path)
    # Make s01 non-isolated in manifest for non_isolated_preflight.
    manifest["sessions"][0]["dispatch"] = {"depends_on": []}
    (plan_dir / "manifest.json").write_text(json.dumps(manifest))
    monkeypatch.setattr(pscope, "plan_worktree", lambda *a, **kw: str(root))
    monkeypatch.setattr(pscope, "claim", lambda *a, **kw: {"path": str(root)})
    (root / "src" / "alpha.py").write_text("A = 1\n")

    calls: list[int] = []
    def _ok_pf(*_a, **_kw):
        calls.append(1)
        return {"ok": True, "checked_paths": ["src/alpha.py"], "checks_run": [],
                "failures": [], "check_id": None, "repairable": True, "excerpt": "", "halt_tag": ""}
    monkeypatch.setattr(cpf, "run_staged_preflight", _ok_pf)

    state = {"session_id": "s01", "gate_status": {}, "outcome": None, "rework_count": 0, "failures": {}}
    assert crw.non_isolated_preflight(plan_dir, manifest, "s01", state) is None
    assert len(calls) == 1 and state["preflight_passed"] is True and state.get("preflight_digest")
    # Unchanged tree -> cache hit, no re-run.
    assert crw.non_isolated_preflight(plan_dir, manifest, "s01", state) is None
    assert len(calls) == 1
    # Working-tree edit -> digest changes -> preflight re-runs.
    (root / "src" / "alpha.py").write_text("A = 2\n")
    assert crw.non_isolated_preflight(plan_dir, manifest, "s01", state) is None
    assert len(calls) == 2
    # Binary tracked diff & untracked symlink target changes MUST invalidate digest.
    blob = root / "src" / "blob.bin"
    blob.write_bytes(b"\x00\x01\x02\xff")
    wt.git(["add", "src/blob.bin"], root, check=True)
    wt.git(["commit", "-m", "add bin"], root, check=True)
    blob.write_bytes(b"\x00\x01\x03\xff")
    d_bin1 = crw._working_tree_digest(root)
    blob.write_bytes(b"\x00\x01\x04\xff")
    assert crw._working_tree_digest(root) != d_bin1
    sym = root / "src" / "untracked.sym"
    sym.symlink_to("target_a")
    d_sym1 = crw._working_tree_digest(root)
    sym.unlink()
    sym.symlink_to("target_b")
    assert crw._working_tree_digest(root) != d_sym1

    # Finding 4: direct verify_finalize refuses halted AND pending commit-rework states.
    halted_state = {"session_id": "s01", "gates": ["g1"], "gate_status": {"g1": "passed"},
                    "outcome": None, "commit_preflight_halted": True, "rework_count": 0, "failures": {}}
    res_fin = vfy.verify_finalize(plan_dir, "s01", _state=halted_state, skip_evidence=True)
    assert res_fin["action"] == "halted" and res_fin["halted"] is True
    rework_state = {"session_id": "s01", "gates": ["g1"], "gate_status": {"g1": "passed"}, "outcome": "rework",
                    "commit_preflight_halted": False, "rework_count": 1, "failures": {"commit-preflight:ruff": "err"}}
    assert vfy.verify_finalize(plan_dir, "s01", _state=rework_state, skip_evidence=True)["action"] == "stale-closeout"


def test_autofix_retry_redacts_logged_attempt1_excerpts(tmp_path):
    """Regression (Finding 5): commit_hook_autofix_retry in run.ndjson must redact
    credential-shaped output from attempt 1 stdout and stderr."""
    import auto_hygiene as ah
    import auto_policy as ap

    root, plan_dir, _, member_dir = _build_member_plan(tmp_path)
    ap.set_auto_mode(plan_dir, True)
    (member_dir / "src" / "alpha.py").write_text("A = 3\n")
    wt.git(["add", "src/alpha.py"], member_dir, check=True)
    marker = tmp_path / "retry_count.txt"
    cred = "sampleCred" + "Value98765"
    fake_url = "https://user:" + cred + "@example.com/alpha.py"
    _install_hook(
        root,
        "#!/bin/sh\n"
        f'echo x >> "{marker}"\n'
        f'if [ "$(wc -l < "{marker}")" -eq 1 ]; then\n'
        '  echo "# formatted" >> src/alpha.py\n'
        f'  echo "reformatted {fake_url}"\n'
        '  echo "ruff format: reformatted src/alpha.py" >&2\n'
        f'  echo "fixing {fake_url}" >&2\n'
        "  exit 1\n"
        "fi\n"
        "exit 0\n",
    )
    rc, out, err = ah.safe_commit_with_autofix_retry(
        member_dir, ["commit", "-m", "fmt-redact"], plan_dir, "s01", auto_mode=True,
    )
    assert rc == 0, f"expected autofix retry to succeed: {out}\n{err}"
    events = [json.loads(ln) for ln in (plan_dir / "run.ndjson").read_text().splitlines() if ln.strip()]
    retries = [e for e in events if e.get("event") == "commit_hook_autofix_retry"]
    assert len(retries) == 1
    assert cred not in retries[0]["attempt1_stdout"]
    assert cred not in retries[0]["attempt1_stderr"]
    assert "REDACTED" in (retries[0]["attempt1_stdout"] + retries[0]["attempt1_stderr"])


def test_isolated_retry_same_halted_closeout_refuses_before_preflight_and_commit(tmp_path, monkeypatch):
    """Negative regression: retrying member_preflight_and_commit on the same halted closeout
    MUST refuse before running run_staged_preflight or commit_member."""
    monkeypatch.setenv(wt.STAGGER_MS_ENV, "0")
    _, plan_dir, manifest, member_dir = _build_member_plan(tmp_path)
    (member_dir / "src" / "alpha.py").write_text("A = 42\n")
    co = {"session": "s01", "result": "DONE", "items_completed": ["i1"], "items_blocked": [], "notes": {}, "human_checkpoint_reason": None}
    cp.persist(plan_dir, "s01", co)
    monkeypatch.setattr(cpf, "run_staged_preflight", lambda *a, **kw: {
        "ok": False, "checked_paths": ["src/alpha.py"], "checks_run": ["gitleaks"],
        "failures": [{"check_id": "gitleaks", "repairable": False}], "check_id": "gitleaks",
        "repairable": False, "excerpt": "gitleaks secret", "halt_tag": "[gitleaks]",
    })
    sess = mio.session_by_id(manifest)["s01"]
    assert crw.member_preflight_and_commit(plan_dir, manifest, sess, "s01", "DONE", items_completed=["i1"])["status"] == "halted"
    called: list[str] = []
    monkeypatch.setattr(cpf, "run_staged_preflight", lambda *a, **kw: called.append("pf") or {"ok": True, "checked_paths": ["src/alpha.py"], "checks_run": [], "failures": [], "check_id": None, "repairable": True, "excerpt": "", "halt_tag": ""})
    monkeypatch.setattr(wt, "commit_member", lambda *a, **kw: called.append("commit") or "deadbeef")
    res_same = crw.member_preflight_and_commit(plan_dir, manifest, sess, "s01", "DONE", items_completed=["i1"])
    assert res_same["status"] == "halted" and called == []
    cp.persist(plan_dir, "s01", co)
    res_fresh = crw.member_preflight_and_commit(plan_dir, manifest, sess, "s01", "DONE", items_completed=["i1"])
    assert res_fresh["status"] == "committed" and called == ["pf", "commit"]


def test_isolated_rework_stale_closeout_and_failed_unstage_halt(tmp_path, monkeypatch):
    """Negative regressions: isolated rework rejects same/missing closeout; failed unstage halts."""
    import ship_state_io as ssio
    from verify_paths import verify_state_path

    monkeypatch.setenv(wt.STAGGER_MS_ENV, "0")
    _, plan_dir, manifest, member_dir = _build_member_plan(tmp_path)
    (member_dir / "src" / "alpha.py").write_text("A = 42\n")
    co = {"session": "s01", "result": "DONE", "items_completed": ["i1"], "items_blocked": [], "notes": {}, "human_checkpoint_reason": None}
    cp.persist(plan_dir, "s01", co)
    ruff_fail = {"ok": False, "checked_paths": ["src/alpha.py"], "checks_run": ["ruff"], "failures": [{"check_id": "ruff", "repairable": True}], "check_id": "ruff", "repairable": True, "excerpt": "src/alpha.py:1:1: F401", "halt_tag": "[ruff]"}
    monkeypatch.setattr(cpf, "run_staged_preflight", lambda *a, **kw: ruff_fail)
    sess = mio.session_by_id(manifest)["s01"]
    assert crw.member_preflight_and_commit(plan_dir, manifest, sess, "s01", "DONE", items_completed=["i1"])["status"] == "rework"
    called: list[str] = []
    monkeypatch.setattr(cpf, "run_staged_preflight", lambda *a, **kw: called.append("pf") or _pf_ok())
    monkeypatch.setattr(wt, "commit_member", lambda *a, **kw: called.append("commit") or "deadbeef")
    assert crw.member_preflight_and_commit(plan_dir, manifest, sess, "s01", "DONE", items_completed=["i1"])["status"] == "stale-closeout"
    (plan_dir / "_closeouts" / "s01.json").unlink()
    assert crw.member_preflight_and_commit(plan_dir, manifest, sess, "s01", "DONE", items_completed=["i1"])["status"] == "stale-closeout"
    assert called == [] and ssio.read_json_with_bak(verify_state_path(plan_dir, "s01"))["rework_count"] == 1
    cp.persist(plan_dir, "s01", co)
    wt.git(["add", "src/alpha.py"], member_dir, check=True)
    lock_rel = wt.git(["rev-parse", "--git-path", "index.lock"], member_dir, check=True)[1]
    lock_path = Path(lock_rel) if Path(lock_rel).is_absolute() else member_dir / lock_rel
    lock_path.write_text("locked")
    try:
        monkeypatch.setattr(cpf, "run_staged_preflight", lambda *a, **kw: ruff_fail)
        res_lock = crw.member_preflight_and_commit(plan_dir, manifest, sess, "s01", "DONE", items_completed=["i1"])
    finally:
        lock_path.unlink(missing_ok=True)
    assert res_lock["status"] == "halted" and res_lock["payload"]["repairable"] is False and "unstage_cleanly failed" in res_lock["payload"]["reason"]
    assert wt.git(["diff", "--cached", "--name-only"], member_dir)[1] == "src/alpha.py"
    assert ssio.read_json_with_bak(verify_state_path(plan_dir, "s01"))["rework_count"] == 1


def test_digest_uncacheable_on_fallback_diff_or_oserror(tmp_path, monkeypatch):
    """Negative regression: fallback diff non-zero or untracked OSError returns None (uncacheable)."""
    import plan_scope as pscope

    root, plan_dir, manifest, _ = _build_member_plan(tmp_path)
    manifest["sessions"][0]["dispatch"] = {"depends_on": []}
    (plan_dir / "manifest.json").write_text(json.dumps(manifest))
    real_git = wt.git
    for fail_cached in (False, True):
        def fake_git(args, cwd, _fc=fail_cached, **kw):
            return (128, "", "fail") if ("diff" in args and ("HEAD" in args or (("--cached" in args) == _fc))) else real_git(args, cwd, **kw)
        with monkeypatch.context() as mp:
            mp.setattr(wt, "git", fake_git)
            assert crw._working_tree_digest(root) is None
    (root / "src" / "new.txt").write_text("x\n")
    with monkeypatch.context() as mp:
        mp.setattr(Path, "read_bytes", lambda self: (_ for _ in ()).throw(PermissionError("denied")))
        assert crw._working_tree_digest(root) is None
    (root / "src" / "new.txt").unlink()
    (root / "src" / "bad.sym").symlink_to("tgt")
    monkeypatch.setattr(os, "readlink", lambda p: (_ for _ in ()).throw(OSError("denied")))
    assert crw._working_tree_digest(root) is None
    monkeypatch.setattr(pscope, "plan_worktree", lambda *a, **kw: str(root))
    monkeypatch.setattr(pscope, "claim", lambda *a, **kw: {"path": str(root)})
    calls: list[int] = []
    monkeypatch.setattr(cpf, "run_staged_preflight", lambda *a, **kw: calls.append(1) or _pf_ok())
    st = {"session_id": "s01", "preflight_passed": True, "preflight_digest": "old", "gate_status": {}, "outcome": None}
    assert crw.non_isolated_preflight(plan_dir, manifest, "s01", st) is None and len(calls) == 1 and st["preflight_digest"] == "old"
