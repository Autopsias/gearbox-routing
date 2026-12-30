"""`begin` says whether main conflicts with the plan branch. Real git repos and plan worktree."""
import hashlib
import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from _land_fixture import build_repo, isolate, main_side, run_cli
from test_land_repair import _close
import main_conflict as mc
import main_tip as mt
import plan_scope as ps
import review_context
from worktree import git


def _plan(tmp_path):
    fx = build_repo(tmp_path)
    isolate(fx, "plan-a")
    plan_dir = fx["plans"]["plan-a"]
    return fx, plan_dir, Path(ps.plan_worktree(plan_dir))


def _write(root, rel, text):
    (root / rel).parent.mkdir(parents=True, exist_ok=True)
    (root / rel).write_text(text)


def _commit(tree, rel, text):
    _write(tree, rel, text)
    git(["add", "-A"], tree, check=True)
    git(["commit", "-qm", "plan work"], tree, check=True)


def _snapshot(tree):
    files = {str(p.relative_to(tree)): hashlib.sha256(p.read_bytes()).hexdigest()
             for p in sorted(tree.rglob("*")) if p.is_file() and p.name != ".git"}
    index = Path(git(["rev-parse", "--path-format=absolute", "--git-path", "index"], tree)[1])
    return git(["rev-parse", "HEAD"], tree)[1], index.read_bytes(), files


def _report(plan_dir, tree):
    before = _snapshot(tree)
    out = mc.attach(plan_dir, {"action": "dispatch"})
    assert _snapshot(tree) == before and out["action"] == "dispatch"
    return out["main_conflict"]


@pytest.mark.parametrize("rel,result", [
    ("shared.txt", "conflict"), ("evals/routing/outcomes.jsonl", "none"), ("projects/p/memory/m.md", "none")])
def test_conflict_in_code_counts_and_in_records_does_not(tmp_path, rel, result):
    fx, plan_dir, tree = _plan(tmp_path)
    _commit(tree, rel, "plan\n")
    main_side(fx, rel, "main\n")
    report = _report(plan_dir, tree)
    assert (report["result"], report["files"], report["total"]) == (
        (result, [rel], 1) if result == "conflict" else (result, [], 0)), report
    events = [json.loads(x) for x in (plan_dir / "run.ndjson").read_text().split("\n") if x]
    assert events[-1]["event"] == "main_conflict" and events[-1]["main"] == report["main"]


def test_no_conflict_is_none(tmp_path):
    fx, plan_dir, tree = _plan(tmp_path)
    _commit(tree, "src/new.py", "N = 1\n")
    main_side(fx, "src/a.py", "A = 2\n")
    report = _report(plan_dir, tree)
    assert (report["result"], report["fetched"], report["uncommitted_overlap"]) == ("none", True, []), report


def test_conflict_in_path_with_brackets_is_counted(tmp_path):
    fx, plan_dir, tree = _plan(tmp_path)
    names = ["src/[id] page.py", "src/a\rb.py"] + [f"src/f{i:02}.py" for i in range(10)]
    for name in names:
        _write(tree, name, "plan\n")
        _write(fx["root"], name, "main\n")
    git(["add", "-A"], tree, check=True)
    git(["commit", "-qm", "plan work"], tree, check=True)
    git(["add", "-A", "--", "src"], fx["root"], check=True)
    git(["commit", "-qm", "main"], fx["root"], check=True)
    git(["push", "-q", "origin", "main"], fx["root"], check=True)
    report = _report(plan_dir, tree)
    assert report["total"] == len(names) and len(report["files"]) == 10
    assert set(report["files"]) <= set(names) and names[0] in report["files"] and names[1] in report["files"], report


def test_custom_merge_driver_is_not_started(tmp_path):
    fx, plan_dir, tree = _plan(tmp_path)
    ran = tmp_path / "ran"
    git(["config", "merge.mine.driver", f"touch '{ran}'"], fx["root"], check=True)
    _write(tree, ".gitattributes", "shared.txt merge=mine\n")
    _commit(tree, "shared.txt", "plan\n")
    main_side(fx, "shared.txt", "main\n")
    assert _report(plan_dir, tree)["result"] == "conflict" and not ran.exists()


def test_uncommitted_overlap_is_possible(tmp_path):
    fx, plan_dir, tree = _plan(tmp_path)
    main_side(fx, "src/a.py", "A = 2\n")
    (tree / "src" / "a.py").write_text("A = 3\n")
    report = _report(plan_dir, tree)
    assert (report["result"], report["uncommitted_overlap"], report["uncommitted_total"]) == (
        "possible", ["src/a.py"], 1), report


@pytest.mark.parametrize("rel", ["src/projects/x.py", "projects/p/run.py", "evals/routing/outcomes_report.py",
                                 "docs/worth-adopting/measure.py", "projects/memory.py"])
def test_code_beside_the_records_counts(tmp_path, rel):
    fx, plan_dir, tree = _plan(tmp_path)
    _commit(tree, rel, "plan\n")
    main_side(fx, rel, "main\n")
    assert _report(plan_dir, tree)["files"] == [rel]


@pytest.mark.parametrize("place", ["_plans/p/x", "_plans_index", "evals/routing/outcomes", "projects/p/memory/x",
                                   "docs/worth-adopting/ledger/x"])
def test_a_record_needs_a_record_place_and_a_data_suffix(place):
    data = [place + s for s in (".md", ".json", ".ndjson", ".jsonl", ".html")]
    code = [place + s for s in ("", ".py", ".sh", ".js", ".yaml", ".toml", ".MD", ".md.py", ".jsonc")]
    if place == "_plans_index":  # one file, not a folder: only its own name is the record
        data, code = [place + ".md"], code + data[1:]
    assert mc._code(data) == []
    assert mc._code(code) == sorted(code)
    assert mc._code(["src/" + p for p in data]) == sorted("src/" + p for p in data)


@pytest.mark.parametrize("on_disk", [True, False])
@pytest.mark.parametrize("mine,theirs", [("src/n", "src/n/b.py"), ("src/n/b.py", "src/n")])
def test_uncommitted_file_against_a_directory_on_main_is_possible(tmp_path, mine, theirs, on_disk):
    fx, plan_dir, tree = _plan(tmp_path)
    main_side(fx, theirs, "main\n")
    _write(tree, mine, "plan\n")
    if not on_disk:  # only the index has it
        git(["add", "-A"], tree, check=True)
        (tree / mine).unlink()
    report = _report(plan_dir, tree)
    assert (report["result"], report["uncommitted_overlap"]) == ("possible", ["src/n"]), report


@pytest.mark.parametrize("mine,theirs", [("src/n", "src/n/b.py"), ("src/n/b.py", "src/n")])
def test_committed_file_against_a_directory_keeps_its_name(tmp_path, mine, theirs):
    fx, plan_dir, tree = _plan(tmp_path)
    _commit(tree, mine, "plan\n")
    main_side(fx, theirs, "main\n")
    report = _report(plan_dir, tree)
    assert (report["result"], report["files"]) == ("conflict", ["src/n"]), report


@pytest.mark.parametrize("change,names", [(["rm", "-q", "src/a.py"], ["src/a.py"]),
                                          (["mv", "src/a.py", "src/moved.py"], ["src/a.py", "src/moved.py"])])
def test_uncommitted_delete_or_rename_of_a_file_main_changed(tmp_path, change, names):
    fx, plan_dir, tree = _plan(tmp_path)
    main_side(fx, "src/a.py", "A = 2\n")
    git(change, tree, check=True)
    assert _report(plan_dir, tree)["uncommitted_overlap"] == names


# Cases that no comparison of equal names finds: git has to merge.
def _lines(first="a", last="z"):
    return "".join(f"{x}\n" for x in [first, *"bcdefgh", last])


def _on_main(fx, *args):
    """Run one git command on main, from a clone of its own."""
    other = fx["tmp"] / "mover"
    git(["clone", "-q", str(fx["origin"]), str(other)], fx["tmp"], check=True)
    git(["config", "user.email", "o@example.com"], other, check=True)
    git(["config", "user.name", "O"], other, check=True)
    git(list(args), other, check=True)
    git(["commit", "-qm", "main"], other, check=True)
    git(["push", "-q", "origin", "HEAD:main"], other, check=True)


def _start(tmp_path, rel="src/mod/x.py"):
    """A plan whose branch and main both have `rel`."""
    fx, plan_dir, tree = _plan(tmp_path)
    main_side(fx, rel, _lines())
    git(["fetch", "-q", "origin"], tree, check=True)
    git(["merge", "-q", "--ff-only", "origin/main"], tree, check=True)
    return fx, plan_dir, tree


@pytest.mark.parametrize("commit", [True, False])
def test_a_plan_rename_takes_mains_edit_to_the_uncommitted_file(tmp_path, commit):
    fx, plan_dir, tree = _start(tmp_path)
    git(["mv", "src/mod/x.py", "src/mod/y.py"], tree, check=True)
    if commit:
        git(["commit", "-qm", "rename"], tree, check=True)
    _write(tree, "src/mod/y.py", _lines(first="plan"))
    main_side(fx, "src/mod/x.py", _lines(last="main"))
    report = _report(plan_dir, tree)
    assert report["result"] == "possible" and "src/mod/y.py" in report["uncommitted_overlap"], report


def test_a_main_rename_under_an_uncommitted_edit(tmp_path):
    fx, plan_dir, tree = _start(tmp_path)
    _write(tree, "src/mod/x.py", _lines(first="plan"))
    _on_main(fx, "mv", "src/mod/x.py", "src/mod/y.py")
    report = _report(plan_dir, tree)
    assert (report["result"], report["uncommitted_overlap"]) == ("possible", ["src/mod/x.py"]), report


def test_a_new_file_in_a_directory_main_renamed(tmp_path):
    fx, plan_dir, tree = _start(tmp_path)
    _write(tree, "src/mod/new.py", "N = 1\n")
    _on_main(fx, "mv", "src/mod", "src/pkg")
    report = _report(plan_dir, tree)
    assert report["result"] == "possible"
    assert report["uncommitted_overlap"] == ["src/mod/new.py", "src/pkg/new.py"], report  # here, and where it would go


def test_an_uncommitted_directory_rename_over_a_file_main_adds(tmp_path):
    fx, plan_dir, tree = _start(tmp_path)
    git(["mv", "src/mod", "src/pkg"], tree, check=True)
    main_side(fx, "src/mod/new.py", "N = 1\n")
    report = _report(plan_dir, tree)
    assert report["result"] == "possible" and report["uncommitted_total"] >= 1, report


def test_a_filter_and_a_hook_of_the_repository_are_not_started(tmp_path):
    fx, plan_dir, tree = _plan(tmp_path)
    ran, hooks = tmp_path / "ran", tmp_path / "hooks"
    _write(hooks, "post-index-change", f"#!/bin/sh\ntouch '{ran}'\n")
    (hooks / "post-index-change").chmod(0o755)
    git(["config", "filter.mine.clean", f"touch '{ran}'; cat"], fx["root"], check=True)
    git(["config", "core.hooksPath", str(hooks)], fx["root"], check=True)
    main_side(fx, "src/a.py", "A = 2\n")
    _write(tree, ".gitattributes", "*.py filter=mine\n")
    _write(tree, "src/a.py", "A = 3\n")
    ran.unlink(missing_ok=True)  # the fixture's own commits ran the hook
    report = _report(plan_dir, tree)
    assert (report["result"], ran.exists()) == ("possible", False), report


def test_a_state_git_cannot_commit_is_unknown(tmp_path):
    fx, plan_dir, tree = _plan(tmp_path)
    main_side(fx, "src/a.py", "A = 2\n")
    git(["init", "-q", "src/empty"], tree, check=True)  # a repository without a commit: `add` refuses it
    _write(tree, "src/empty/f", "x\n")
    report = _report(plan_dir, tree)
    assert report["result"] == "unknown" and "uncommitted" in report["reason"], report


# Uncommitted work has two layers, the index and the files on disk. Each state: shell steps in the plan worktree,
# then the paths that main's edit of src/a.py and its new src/n.py touch. "?": git cannot compare it.
A, N = "src/a.py", "src/n.py"
STATES = {
    "new, staged, then deleted": (f"echo p >{N}; git add {N}; rm {N}", [N]),
    "new, staged, then changed": (f"echo p >{N}; git add {N}; echo q >{N}", [N]),
    "new, staged, then a directory": (f"echo p >{N}; git add {N}; rm {N}; mkdir {N}; echo q >{N}/x", [N]),
    "new, intent to add": (f"echo p >{N}; git add -N {N}", [N]),
    "new, intent to add, then deleted": (f"echo p >{N}; git add -N {N}; rm {N}", []),
    "new, staged though ignored, then deleted": (f"echo n.py >.gitignore; echo p >{N}; git add -f {N}; rm {N}", [N]),
    "edit, staged, then reverted": (f"cp {A} k; echo p >{A}; git add {A}; mv k {A}", [A]),
    "edit, staged, then deleted": (f"echo p >{A}; git add {A}; rm {A}", [A]),
    "delete, staged, then back on disk": (f"git rm -q --cached {A}", [A]),
    "delete, on disk only": (f"rm {A}", [A]),
    "mode, staged, then reverted": (f"chmod +x {A}; git add {A}; chmod -x {A}", [A]),
    "link, staged, then a file again": (f"cp {A} k; ln -sf k {A}; git add {A}; rm {A}; mv k {A}", [A]),
    "rename, staged, then deleted": (f"git mv {A} src/m.py; rm src/m.py", [A, "src/m.py"]),
    "rename, staged, then back": (f"git mv {A} src/m.py; mv src/m.py {A}", [A, "src/m.py"]),
    "assume-unchanged edit": (f"git update-index --assume-unchanged {A}; echo p >{A}", [A]),
    "assume-unchanged delete": (f"git update-index --assume-unchanged {A}; rm {A}", [A]),
    "skip-worktree edit": (f"git update-index --skip-worktree {A}; echo p >{A}", [A]),
    "skip-worktree and assume-unchanged edit": (
        f"git update-index --assume-unchanged {A}; git update-index --skip-worktree {A}; echo p >{A}", [A]),
    "skip-worktree, not on disk": (f"git update-index --skip-worktree {A}; rm {A}", []),
    "skip-worktree, staged edit, not on disk": (
        f"echo p >{A}; git add {A}; git update-index --skip-worktree {A}; rm {A}", [A]),
    "new, outside a sparse checkout": (f"git sparse-checkout set --cone docs; mkdir -p src; echo p >{N}", [N]),
    "unmerged index": ("git checkout -qb t; echo p >both; git add both; git commit -qm t; git checkout -q -;"
                       "echo q >both; git add both; git commit -qm q; ! git cherry-pick t", "?"),
    "merge in progress": ("git checkout -qb t; echo p >both; git add both; git commit -qm t; git checkout -q -;"
                          "git merge -q --no-ff --no-commit t", "?"),
}


def test_every_uncommitted_state_has_its_case():
    assert len(STATES) == 23


@pytest.mark.parametrize("state", [
    "new, staged, then deleted",
    "new, staged, then changed",
    "new, staged, then a directory",
    "new, intent to add",
    "new, intent to add, then deleted",
    "new, staged though ignored, then deleted",
    "edit, staged, then reverted",
    "edit, staged, then deleted",
    "delete, staged, then back on disk",
    "delete, on disk only",
    "mode, staged, then reverted",
    "link, staged, then a file again",
    "rename, staged, then deleted",
    "rename, staged, then back",
    "assume-unchanged edit",
    "assume-unchanged delete",
    "skip-worktree edit",
    "skip-worktree and assume-unchanged edit",
    "skip-worktree, not on disk",
    "skip-worktree, staged edit, not on disk",
    "new, outside a sparse checkout",
    "unmerged index",
    "merge in progress",
])
def test_each_layer_of_the_uncommitted_work_is_compared(tmp_path, state):
    fx, plan_dir, tree = _plan(tmp_path)
    steps, touched = STATES[state]
    subprocess.run(["/bin/sh", "-ec", steps], cwd=tree, capture_output=True, check=True)
    main_side(fx, "src/other.py", "O = 1\n")
    report = _report(plan_dir, tree)  # main touches none of it
    assert report["result"] == ("unknown" if touched == "?" else "none"), report
    main_side(fx, A, "A = 2\n")
    main_side(fx, N, "main\n")
    report = _report(plan_dir, tree)
    if touched == "?":
        assert report["result"] == "unknown" and "uncommitted" in report["reason"], report
    else:
        assert (report["result"], report["uncommitted_overlap"]) == ("possible" if touched else "none", touched), report


def test_a_directory_git_cannot_read_is_unknown(tmp_path):
    fx, plan_dir, tree = _plan(tmp_path)
    _write(tree, "src/n/x.py", "X = 1\n")
    main_side(fx, "src/n/x.py", "X = 2\n")
    (tree / "src" / "n").chmod(0)
    try:
        report = mc.attach(plan_dir, {})["main_conflict"]
    finally:
        (tree / "src" / "n").chmod(0o755)
    assert report["result"] == "unknown" and "could not open directory" in report["reason"], report


def test_a_hook_that_the_settings_name_and_a_split_index_stay_untouched(tmp_path):
    fx, plan_dir, tree = _plan(tmp_path)
    ran, hooks = tmp_path / "ran", tmp_path / "hooks"
    git(["config", "core.splitIndex", "true"], tree, check=True)
    git(["config", "splitIndex.maxPercentChange", "0"], tree, check=True)
    _write(tree, "src/staged.py", "S = 1\n")
    git(["add", "-A"], tree, check=True)
    main_side(fx, "src/a.py", "A = 2\n")
    _write(tree, "src/a.py", "A = 3\n")
    _write(hooks, "reference-transaction", f"#!/bin/sh\ntouch '{ran}'\n")
    (hooks / "reference-transaction").chmod(0o755)
    git(["config", "core.hooksPath", str(hooks)], tree, check=True)
    for event in ("post-index-change", "reference-transaction"):
        git(["config", f"hook.my.{event}.command", f"touch '{ran}'; true"], tree, check=True)
        git(["config", f"hook.my.{event}.event", event], tree, check=True)
    admin = Path(git(["rev-parse", "--absolute-git-dir"], tree)[1].strip())
    ran.unlink(missing_ok=True)

    def shared():
        return {p.name: p.read_bytes() for p in admin.glob("sharedindex.*")}

    before, environ = shared(), dict(os.environ)
    report = mc.attach(plan_dir, {})["main_conflict"]
    assert (report["result"], report["fetched"], ran.exists()) == ("possible", True, False), report
    assert before and shared() == before and dict(os.environ) == environ


def test_no_remote_is_unknown(tmp_path):
    fx, plan_dir, tree = _plan(tmp_path)
    git(["remote", "remove", "origin"], fx["root"], check=True)
    assert _report(plan_dir, tree)["result"] == "unknown"


def test_a_fetch_that_hangs_compares_the_known_ref(tmp_path, monkeypatch):
    fx, plan_dir, tree = _plan(tmp_path)
    git(["config", "remote.origin.uploadpack", "sleep 60; true"], fx["root"], check=True)
    monkeypatch.setattr(mt, "FETCH_SECONDS", 1)
    report = _report(plan_dir, tree)
    assert (report["result"], report["fetched"]) == ("none", False), report
    assert "fetch failed" in report["reason"]


def test_a_git_too_old_for_write_tree_is_unknown(tmp_path, monkeypatch):
    fx, plan_dir, tree = _plan(tmp_path)
    shim = tmp_path / "bin" / "git"
    _write(shim.parent, "git", f'#!/bin/sh\ncase " $* " in *" merge-tree "*) echo usage >&2; exit 129;; esac\n'
           f'exec {shutil.which("git")} "$@"\n')
    shim.chmod(0o755)
    monkeypatch.setenv("PATH", f"{shim.parent}{os.pathsep}{os.environ['PATH']}")
    assert _report(plan_dir, tree) == {"result": "unknown", "reason": "usage"}


def test_a_plan_without_its_own_worktree_gets_no_field(tmp_path):
    fx = build_repo(tmp_path)
    assert mc.attach(fx["plans"]["plan-a"], {"a": 1}) == {"a": 1}


def test_begin_prints_it_and_a_merge_between_sessions_stays_out_of_the_next_review(tmp_path):
    fx = build_repo(tmp_path, built=True, v8=True)
    plan_dir = fx["plans"]["plan-a"]
    code, out = run_cli("begin", plan_dir, "--sessions", "s01")
    assert code == 0 and out["main_conflict"]["result"] == "none", out
    tree = Path(ps.plan_worktree(plan_dir))
    (tree / "src" / "f.py").write_text("F = 1\n")
    _close(plan_dir, "s01", "plan-a-i1")

    main_side(fx, "src/main_only.py", "M = 1\n")
    git(["fetch", "-q", "origin"], tree, check=True)
    git(["merge", "-q", "--no-edit", "origin/main"], tree, check=True)

    item = json.dumps({"id": "w-02", "category": "work", "title": "X", "touches": "src/g.py",
                       "research_status": "skipped", "research_reason": "fixture"})
    code, added = run_cli("add-session", plan_dir, "--id", "s02", "--title", "Two", "--new-item", item,
                          "--task-class", "standard_build", "--allow-builder-drift",
                          "--infographic-group", "P1")
    assert code == 0, added
    run_cli("release", plan_dir)
    code, out = run_cli("begin", plan_dir, "--sessions", "s02")
    assert code == 0, out
    base = review_context.get_base(plan_dir, "s02", str(tree))
    assert "src/main_only.py" not in git(["diff", "--name-only", base], tree)[1].splitlines()
    assert "src/main_only.py" in git(["ls-files"], tree)[1].splitlines()


# The plan already holds main's change (B), by a commit or in the uncommitted work. Each: shell steps, then overlap.
PICK = "git fetch -q origin; git cherry-pick origin/main >/dev/null"
HELD = {
    "picked, then edited": (f"{PICK}; echo 'A = 3' >{A}", []),
    "picked, committed on top, then edited": (
        f"{PICK}; chmod +x {A}; git commit -qam more; echo q >>{A}", []),
    "picked, then deleted": (f"{PICK}; rm {A}", []),
    "same content, not staged": (f"echo 'A = 2' >{A}", []),
    "same content, staged": (f"echo 'A = 2' >{A}; git add {A}", []),
    "same content, staged, then changed": (f"echo 'A = 2' >{A}; git add {A}; echo p >{A}", [A]),
    "other content, staged, then main's": (f"echo p >{A}; git add {A}; echo 'A = 2' >{A}", [A]),
    "same content, other mode": (f"echo 'A = 2' >{A}; chmod +x {A}", [A]),
}


@pytest.mark.parametrize("case", [
    "picked, then edited",
    "picked, committed on top, then edited",
    "picked, then deleted",
    "same content, not staged",
    "same content, staged",
    "same content, staged, then changed",
    "other content, staged, then main's",
    "same content, other mode",
])
def test_a_change_the_plan_already_has_is_no_overlap(tmp_path, case):
    fx, plan_dir, tree = _plan(tmp_path)
    main_side(fx, A, "A = 2\n")
    steps, overlap = HELD[case]
    subprocess.run(["/bin/sh", "-ec", steps], cwd=tree, capture_output=True, check=True)
    report = _report(plan_dir, tree)
    assert (report["result"], report["uncommitted_overlap"]) == ("possible" if overlap else "none", overlap), report


def test_a_pick_of_only_the_first_of_two_main_changes_still_overlaps(tmp_path):
    fx, plan_dir, tree = _plan(tmp_path)
    main_side(fx, A, "A = 2\n")
    subprocess.run(["/bin/sh", "-ec", PICK], cwd=tree, capture_output=True, check=True)
    main_side(fx, A, "A = 4\n")
    (tree / A).write_text("A = 3\n")
    report = _report(plan_dir, tree)
    assert (report["result"], report["uncommitted_overlap"]) == ("conflict", [A]), report


def test_uncommitted_work_on_a_file_main_deleted_and_the_plan_changed_still_overlaps(tmp_path):
    fx, plan_dir, tree = _plan(tmp_path)
    _commit(tree, A, "A = 3\n")
    _on_main(fx, "rm", "-q", A)
    (tree / A).write_text("A = 4\n")
    report = _report(plan_dir, tree)
    assert (report["result"], report["uncommitted_overlap"]) == ("conflict", [A]), report
