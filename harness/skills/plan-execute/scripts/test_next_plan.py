"""The step from one plan of a SPEC.md to the next (next_plan.py): the reader on text, then a real
land in a repo with no remote, run from a linked work folder (the shape an Orca workspace has)."""
import json
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS))

import _land_fixture as fix  # noqa: E402
import finish  # noqa: E402
import land_local  # noqa: E402
import next_plan  # noqa: E402
from worktree import git  # noqa: E402

SPEC = """# SPEC
## Requirements
- R1: a [L1]
- R2: b [L1]
- R3: c [L1]
## Open questions
- OQ1: Is training off? — owner: CTO — blocks: P2
- OQ2: closed by L9 — blocks: P2
- OQ3: Who owns the rules? — owner: Upstream — blocks: P20
## Plans
- P1: Base — covers: R1, R2 — status: thin
- P2: Register: emails and files — covers: R3 — status: thin
  - Detail: "tell the CISO first" [L4]
<!--
- P9: old — covers: R3 — status: thin
-->
- P3: Search — covers: R3 — status: thin

## Results
[OPEN]
"""
DONE = SPEC.replace("covers: R1, R2 — status: thin", "covers: R1, R2 — status: done").replace(
    "[OPEN]\n", "- R1: GAP — 2026-12-20 — _plans/plan-a/ — evidence: x\n"
                "- R1: ACHIEVED — 2026-12-21 — _plans/plan-a/ — evidence: y\n"
                "- R2: NEVER CHECKED — 2026-12-21 — _plans/plan-a — evidence: needs the real files\n")


def test_it_names_the_next_plan_and_what_only_the_owner_can_do_first():
    out = next_plan.read_spec(DONE, "P1", "plan-a")
    assert out["next"] == {"plan": "P2", "title": "Register: emails and files", "covers": ["R3"]}
    assert out["owner_first"] == ['"tell the CISO first" [L4]', "OQ1: Is training off? — owner: CTO — blocks: P2"]
    assert (out["gap"], out["never_checked"], out["result_not_written"]) == ([], ["R2"], [])
    assert out["status_in_spec"] == "done" and out["earlier_open"] == []


def test_a_missing_write_back_is_named_and_another_plans_result_does_not_hide_it():
    other = SPEC.replace("[OPEN]\n", "- R1: ACHIEVED — 2026-12-21 — _plans/plan-b/ — evidence: y\n")
    out = next_plan.read_spec(other, "P1", "plan-a")
    assert out["result_not_written"] == ["R1", "R2"] and out["status_in_spec"] == "thin"


def test_the_order_of_the_list_decides_and_an_earlier_open_plan_is_named():
    out = next_plan.read_spec(SPEC, "P2", "plan-a")
    assert out["next"]["plan"] == "P3" and out["earlier_open"] == ["P1"] and out["owner_first"] == []
    skipped = SPEC.replace("covers: R3 — status: thin\n  -", "covers: R3 — status: done\n  -")
    assert next_plan.read_spec(skipped, "P1", "plan-a")["next"]["plan"] == "P3"


def test_the_last_plan_has_no_next_and_an_unknown_plan_is_none():
    out = next_plan.read_spec(SPEC, "P3", "plan-a")
    assert out["next"] is None and "owner_first" not in out
    assert next_plan.read_spec(SPEC, "P9", "plan-a") is None      # only in a comment


def _pilot(tmp_path, *, linked=True, spec_ref=True):
    """A repo with no remote. ``linked``: the plan lives in a second work folder, on its own branch."""
    fx = fix.build_repo(tmp_path, gates={})
    root = fx["root"]
    git(["remote", "remove", "origin"], root, check=True)
    (root / "SPEC.md").write_text(SPEC)
    if spec_ref:
        manifest = root / "_plans" / "plan-a" / "manifest.json"
        manifest.write_text(json.dumps({**json.loads(manifest.read_text()),
                                        "spec_ref": {"path": "SPEC.md", "plan": "P1"}}))
    git(["add", "-A"], root, check=True)
    git(["commit", "-q", "-m", "spec"], root, check=True)
    if linked:
        folder = tmp_path / "plan-1-folder"
        git(["worktree", "add", "-q", "-b", "plan-1", str(folder), "main"], root, check=True)
        fx = {**fx, "primary": root, "root": folder.resolve(), "plans": {"plan-a": folder.resolve() / "_plans" / "plan-a"}}
    iso = fix.isolate(fx, "plan-a")
    fix.work(iso["tree"], "SPEC.md", DONE, "closing review writes the results")
    out = land_local.land_local(iso["plan_dir"], auto=True)
    assert out["action"] == "landed", out
    return fx, iso


def _complete(iso):
    return finish.finish_action(iso["plan_dir"], {"action": "complete"})


def test_a_finished_plan_says_that_main_is_behind_and_its_command_repairs_it(tmp_path):
    fx, iso = _pilot(tmp_path)
    done = _complete(iso)["next_plan"]
    assert done["next"]["plan"] == "P2" and done["command"] == "/plan-builder P2 from SPEC.md"
    assert done["never_checked"] == ["R2"] and done["result_not_written"] == []
    assert (fx["primary"] / "SPEC.md").read_text() == SPEC, "main does not have the plan yet"
    behind = done["main_behind"]
    assert (behind["branch"], behind["has_the_plan"]) == ("main", "plan-1")
    subprocess.run(behind["argv"], check=True, capture_output=True)
    assert (fx["primary"] / "SPEC.md").read_text() == DONE
    assert _complete(iso)["next_plan"]["main_behind"] is None


def test_in_the_primary_folder_main_is_not_behind_and_a_built_next_plan_is_run(tmp_path):
    fx, iso = _pilot(tmp_path, linked=False)
    folder = fx["root"] / "_plans" / "register-2026-12-26"
    folder.mkdir()
    (folder / "manifest.json").write_text(json.dumps({"spec_ref": {"path": "./SPEC.md", "plan": "P2"}}))
    (fx["root"] / "_plans" / "zz-broken").mkdir()
    (fx["root"] / "_plans" / "zz-broken" / "manifest.json").write_bytes(b"\xff{")
    done = _complete(iso)["next_plan"]
    assert done["main_behind"] is None
    assert done["command"] == "/plan-execute _plans/register-2026-12-26 --auto"


@pytest.mark.parametrize("remove", [False, True])
def test_a_plan_without_a_spec_ref_or_with_a_lost_spec_still_completes(tmp_path, remove):
    fx, iso = _pilot(tmp_path, linked=False, spec_ref=remove)
    if remove:
        git(["rm", "-q", "SPEC.md"], fx["root"], check=True)
        git(["commit", "-q", "-m", "gone"], fx["root"], check=True)
    out = _complete(iso)
    assert out["action"] == "complete"
    assert ("next_plan" in out) is remove and (not remove or "is not on main" in out["next_plan"]["error"])


START = SPEC.replace("## Plans\n", """## Shared decisions
- D1: One database — binds: P1, P2 — prevents: two records [L2]
- D2: One search — binds: P3, P12 — prevents: two answers [L3]
## Boundaries
- Out: live mail [L4]
## Plans
""")


def test_the_start_of_a_plan_holds_what_the_specification_settled():
    out = next_plan.read_start(START)
    assert (out["plan"], out["place"], out["covers"]) == ("P1", "1 of 3", {"R1": "R1: a [L1]", "R2": "R2: b [L1]"})
    assert [d[:2] for d in out["binds"]] == ["D1"] and [d[:2] for d in out["does_not_name_this_plan"]] == ["D2"]
    assert out["boundaries"] == ["Out: live mail [L4]"] and out["owner_first"] == []
    second = next_plan.read_start(DONE)
    assert second["plan"] == "P2" and [x[:6] for x in second["open_from_earlier"]] == ["R2: NE"]
    assert second["owner_first"] == ['"tell the CISO first" [L4]', "OQ1: Is training off? — owner: CTO — blocks: P2"]
    assert next_plan.read_start(START, "P9") is None
    lost = next_plan.read_start(START.replace("- R2: b [L1]\n", ""))
    assert lost["covers"]["R2"] == "NOT IN ## Requirements"


def test_the_start_check_names_what_a_fresh_session_would_miss(tmp_path, capsys):
    root = tmp_path / "repo"
    root.mkdir()
    for argv in (["init", "-q", "-b", "main"], ["config", "user.email", "a@b.c"], ["config", "user.name", "n"],
                 ["commit", "-q", "--allow-empty", "-m", "first"]):
        git(argv, root, check=True)
    folder = tmp_path / "spec-folder"
    git(["worktree", "add", "-q", "-b", "spec", str(folder), "main"], root, check=True)
    (folder / "SPEC.md").write_text(START)
    assert next_plan.main([str(folder / "SPEC.md")]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["start_from"] == "main" and out["command"] == "/plan-builder P1 from SPEC.md"
    assert [s.split(" ")[-2:] for s in out["stops"]] == [["not", "committed"], ["from", "main"]]
    (folder / ".gitignore").write_text("private/\n.venv/\n")
    git(["add", "-A"], folder, check=True)
    git(["commit", "-q", "-m", "spec"], folder, check=True)
    assert len(next_plan.start(folder / "SPEC.md")["stops"]) == 1
    git(["merge", "-q", "--ff-only", "spec"], root, check=True)
    for d in ("private", ".venv"):
        (root / d).mkdir()
        (root / d / "x").write_text("x")
    ready = next_plan.start(folder / "SPEC.md")
    assert ready["stops"] == [] and ready["not_in_a_new_folder"] == ["private/"]
    assert next_plan.main([str(folder / "SPEC.md"), "P9"]) == 1 and "lists no plan P9" in capsys.readouterr().err
