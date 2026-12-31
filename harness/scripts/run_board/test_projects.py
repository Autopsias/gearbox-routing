"""project_facts.py: what the Projects view reads from a specification and its plans, and what its pages say."""
import json
import subprocess
import sys
import threading
import time
from html import unescape
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import board_server  # noqa: E402
import project_pages  # noqa: E402
import project_facts as pr  # noqa: E402

SPEC = """---
endeavour: Garden <Water> (first try)
documents: [docs/spec/prd.md, docs/spec/missing.md]
---
# Garden

## Outcome
The garden gets water when it is dry [L1]. Nobody carries a can.

## Requirements
- R1: The pump starts when the soil is dry: below 20 percent, for 5 minutes (R2, R3) [L4] — shown by: a test
- R2: The tank sends a warning when it is empty
- R3: The valve closes in <b>frost</b> weather, and nobody has to go outside
- R4: A phone shows the last watering
- R5: Rain stops the plan of the day
- R6: WITHDRAWN 2026-01-03: a second tank
- R7: The log keeps each start

## Open questions
- OQ1: Who fills the tank? It is empty in July. — owner: the owner — blocks: P4
- OQ2: Does the neighbour share R2 with us? Owner: the neighbour; blocks: views.
- OQ3: closed by L9. Which pump?
- OQ4: Is the hose long enough? — blocking
- OQ5: What colour has the box? (L7) — owner: CTO — blocks: nothing

## Plans
- P1: Pump, tank and valve — covers: R1, R2, R3, R7 — status: done
- P2: Frost: the valve again — covers: R2, R7 — status: ready
- P3: Phone — covers: R4, R2 — status: thin
- P4: Rain and phone — covers: R4 — status: thin

## Results
- 2026-01-05 — R1: ACHIEVED — evidence: the pump ran 5 times
- 2026-01-05 — R2: GAP — evidence: no warning came
- 2026-01-05 — R3: GAP — evidence: the valve froze
- 2026-01-05 — R7: GAP — evidence: one start is missing
- R7: ACHIEVED — 2026-02-01 — _plans/frost-2026-01-20/ — evidence: all 9 starts are there
- R2: GAP — 2026-02-01 — _plans/frost-2026-01-20/ — evidence: the warning is late
- R6: ACHIEVED — 2026-02-01 — _plans/frost-2026-01-20/ — evidence: old
- R1-after-winter: NEVER CHECKED — 2026-02-01 — _plans/frost-2026-01-20/ — evidence: due 2026-03-01, count the starts
- a line in no known form
"""


def git(folder, *args):
    subprocess.run(["git", "-C", str(folder), "-c", "user.name=t", "-c", "user.email=t@example.com", *args], check=True, capture_output=True)


def plan(tree, name, number, log=(), sessions=2):
    folder = tree / "_plans" / name
    folder.mkdir(parents=True)
    (folder / "manifest.json").write_text(json.dumps({"title": name, "sessions": [{"id": "s%d" % i} for i in range(sessions)],
                                                      "spec_ref": {"path": "SPEC.md", "plan": number}}), encoding="utf-8")
    if log:
        (folder / "run.ndjson").write_text("".join(json.dumps({"ts": "2026-02-01T10:00:00Z", **r}) + "\n" for r in log), encoding="utf-8")
    return folder


@pytest.fixture
def garden(tmp_path):
    """A repository with a project: plan 1 done by its status, plan 2 merged with a merge step that says 'parked', plan 3 at work."""
    tree = tmp_path / "work" / "garden"
    (tree / "docs/spec/views").mkdir(parents=True)
    git(tree.parent, "init", "-q", "-b", "main", str(tree))
    git(tree, "commit", "-q", "--no-verify", "--allow-empty", "-m", "first")
    (tree / "SPEC.md").write_text(SPEC, encoding="utf-8")
    (tree / "docs/spec/prd.md").write_text("# What it does (draft)\n", encoding="utf-8")
    (tree / "docs/spec/views/garden-water-one-page.html").write_text("<p>x", encoding="utf-8")
    ended = [{"event": "status_changed", "article": a, "to": "DONE"} for a in ("s0", "s1")]
    plan(tree, "frost-2026-01-20", "P2", [*ended, {"event": "plan_land_parked"}])
    plan(tree, "phone-2026-02-10", "P3", [{"event": "status_changed", "article": "s0", "to": "DONE"}, {"event": "status_changed", "article": "s1", "to": "DOING"}])
    git(tree, "add", "-A")
    git(tree, "commit", "-q", "--no-verify", "-m", "x")
    return tree


def view(tree, cards=(), tabs=(), **more):
    today = SimpleNamespace(open=list(tabs), facts={"cards": list(cards)}, picks=tree.parent / "picks.ndjson", again=lambda card, pick: False)
    return pr.Projects(today, snapshot=tree.parent / "none.json", home=tree.parent.parent, find=lambda: [tree], **more)


def facts(tree):
    (project,) = view(tree).read().values()
    assert "problem" not in project, project
    return project


def by_id(project):
    return {r["id"]: r for r in project["reqs"]}


def test_a_requirement_shows_its_newest_check_and_the_plan_that_checks_it_next(garden):
    project = facts(garden)
    r = by_id(project)
    assert {i: r[i]["state"] for i in r} == {"R1": "met", "R2": "gap", "R3": "gap", "R4": "soon", "R5": "none", "R7": "met"}      # R6 is withdrawn
    assert (r["R2"]["now"], r["R2"]["next"], r["R3"]["now"], r["R3"]["next"]) == (1, 2, 0, None)
    assert r["R7"]["healed"] and not r["R1"]["healed"]
    assert r["R1"]["short"] == "The pump starts when the soil is dry" and "shown by" not in r["R1"]["rest"]
    assert project_pages.counts(project) == {"met": 2, "gap": 2, "never": 0, "soon": 1, "none": 1}


def test_a_plan_is_done_when_its_results_are_on_the_main_branch_whatever_the_merge_step_says(garden):
    states = [(p["state"], p["words"]) for p in facts(garden)["plans"]]
    assert states == [("done", "done, 1 not met"), ("done", "done, 1 not met"), ("run", "1 of 2 sessions done"), ("", "starts after plan 3")]


def test_results_that_are_only_on_a_branch_do_not_make_a_plan_done(garden):
    git(garden, "checkout", "-q", "-b", "next")
    git(garden, "branch", "-f", "main", "HEAD~1")
    assert facts(garden)["plans"][1]["words"] == "the merge stopped, 1 not met"


def test_a_line_that_nobody_can_read_and_a_check_after_the_merge_are_counted(garden):
    project = facts(garden)
    assert project["unread"] == 1 and [(x["id"], x["due"]) for x in project["later"]] == [("R1-after-winter", "2026-03-01")]


@pytest.mark.parametrize("number, who, stops, blocking, title", [
    ("OQ1", "you", "plan 4", False, "Who fills the tank?"),
    ("OQ2", "the neighbour", "the pages for other people", False, "Does the neighbour share R2 with us?"),
    ("OQ4", "", "", True, "Is the hose long enough?"),
    ("OQ5", "you", "", False, "What colour has the box?")])
def test_a_question_says_whose_it_is_and_what_it_stops(garden, number, who, stops, blocking, title):
    q = {x["id"]: x for x in facts(garden)["questions"]}
    assert set(q) == {"OQ1", "OQ2", "OQ4", "OQ5"}
    assert (q[number]["who"], q[number]["stops"], q[number]["blocking"], q[number]["title"]) == (who, stops, blocking, title)
    assert q["OQ2"]["about"] == "R2 is: The tank sends a warning when it is empty. It is not met."


def test_a_question_that_stops_a_finished_plan_says_that_the_plan_is_done():
    q = pr.explain(pr.read_questions(["- OQ1: Is the tap open? — owner: owner — blocks: P2"]), [], [{"n": 2, "state": "done"}])
    assert (q[0]["stops"], q[0]["about"]) == ("", "Plan 2 is done without this answer.")


@pytest.mark.parametrize("state, stops", [("met", ""), ("gap", "the plan for R7")])
def test_a_question_about_the_plan_of_a_requirement_stops_nothing_when_that_is_met(state, stops):
    (q,) = pr.explain(pr.read_questions(["- OQ1: Which plan has it? — owner: owner — blocks: plan-for-R7"]), [{"id": "R7", "short": "x", "state": state}], [])
    assert q["stops"] == stops


@pytest.mark.parametrize("state, why", [("met", "No work waits for it, and perhaps it needs no answer now."), ("gap", "No work waits for it.")])
def test_a_question_about_a_requirement_that_is_met_says_that_it_perhaps_needs_no_answer(state, why):
    questions = pr.explain(pr.read_questions(["- OQ1: Which plan has R7? — owner: owner — blocks: nothing"]), [{"id": "R7", "short": "x", "state": state}], [])
    assert pr.items({"address": "a", "name": "A", "spec": "SPEC.md", "root": "/a", "plans": [], "prototypes": [], "questions": questions})[0]["why"][0] == why


def test_a_question_whose_last_part_asks_names_its_requirement():
    (q,) = pr.read_questions(["- OQ1: R3 (" + "a long story of the valve " * 6 + ") is built, but nobody asked for it; keep it, or drop it?"])
    assert q["title"] == "R3: keep it, or drop it?" and q["more"].startswith("R3 (a long story")


def test_a_first_sentence_that_several_requirements_share_is_no_title():
    rows = pr.read_requirements(["- R1: Later, not now. The gate opens by phone, and it closes at night", "- R2: Later, not now. The lamp works in rain", "- R3: Water runs"], [], [])
    assert [(r["short"], r["about"]) for r in rows] == [("The gate opens by phone, and it closes at night", "Later, not now"), ("The lamp works in rain", "Later, not now"), ("Water runs", "")]


def test_a_prototype_waits_until_the_owner_said_something_and_a_damaged_record_says_not_read(garden):
    base = {"kind": "screen", "status": "planned", "yes_bar": "a", "no_bar": "b", "runs_in": "s0"}
    file = garden / "docs/spec/prototypes.json"
    file.write_text(json.dumps({"prototypes": [{**base, "id": "a", "question": "Is the dial clear?", "evidence": "a.html"}, {**base, "id": "b", "question": "Later?"}]}), encoding="utf-8")
    page = view(garden).page("/projects/garden-water")[1]
    assert "Is the dial clear?" in page.split("The whole project")[0] and "<b>1</b> for you to look at" in page and "<b>1</b> to come" in page
    file.write_text(json.dumps({"prototypes": [{**base, "id": "a", "question": "Is the dial clear?", "evidence": "a.html", "status": "yes"}]}), encoding="utf-8")
    page = view(garden).page("/projects/garden-water")[1]
    assert "<b>1</b> for you to look at" in page and "</b> answered" not in page
    file.write_text('{"prototypes": [', encoding="utf-8")
    assert "Not read: a record is damaged." in view(garden).page("/projects/garden-water")[1]


@pytest.mark.parametrize("look, waits", [("", True), ("waiting", True), ("Waiting: nobody was there", True), ("yes, this one", False), ("not needed: only an AI reads it", False)])
def test_a_prototype_that_says_waiting_waits_for_the_owner(look, waits):
    assert project_pages.to_look({"kind": "screen", "status": "yes", "evidence": "a.html", "owner_look": look}) is waits


def test_the_pages_escape_the_words_of_the_specification_and_carry_the_facts_of_the_drawing(garden):
    v = view(garden)
    title, page, _ = v.page("/projects/garden-water")
    assert title == "Garden <Water>" and "<h1>Garden &lt;Water&gt;</h1>" in page and "<b>frost" not in page and "style=" not in page
    drawn = json.loads(unescape(page.split('data-project="')[1].split('"')[0]))
    assert [len(drawn["plans"]), len(drawn["reqs"])] == [4, 6] and "1 line of SPEC.md is in a form" in page
    listed = v.page("/projects")[1]
    assert "2 things wait for you" in listed and "2 of 6 requirements are not met." in listed and "1 in no plan." in listed
    assert "<li>After winter: " in page and "Late: it was due 1 March" in page          # two checks of one requirement differ in their first words
    late = "1 requirement is not met, and no later plan checks it", "1 check after a merge is late", "2 questions for other people stop work"
    assert ". ".join(late) + "." in listed and all(words + "</a>" in page for words in late) and "2 other open questions" in page and "Late: it was due 1 March" in page
    assert v.page("/projects/nothing") is None and v.page("/money") is None and v.page("/project/x.html") is None


def test_the_list_view_names_what_no_plan_has_and_counts_each_plan(garden):
    page = view(garden).page("/projects/garden-water")[1]
    text = page.split('class="aslines"')[1].split('class="every"')[0]
    assert "<h3>In no plan</h3>" in text and "Rain stops the plan of the day" in text
    lines = [li.split("<div>")[-1].split("</div>")[0] for li in text.split('class="way"')[1].split("</ol>")[0].split("</li>")[:-1]]
    assert lines == ["1 requirement met, and 2 that a later plan checked again", "1 requirement met", "2 requirements to check, 1 of them again", "1 requirement to check again"]


def test_the_legend_of_the_list_shows_only_the_states_in_use(garden):
    listed = view(garden).page("/projects")[1].split("<h2>Repositories")[0]
    assert "</i>runs</li>" in listed and "</i>done</li>" in listed and "</i>stopped</li>" not in listed


def test_the_reason_that_requirements_in_no_plan_share_stands_in_their_heading():
    reqs = [{"state": "none", "about": "Later, not now"}, {"state": "none", "about": "Later, not now"}, {"state": "met", "about": ""}]
    assert project_pages.in_no_plan({"reqs": reqs}) == "In no plan: later, not now"
    assert project_pages.in_no_plan({"reqs": [*reqs, {"state": "none", "about": ""}]}) == "In no plan"


def test_a_long_goal_is_short_first(garden):
    p = {**facts(garden), "asks": []}
    assert "The whole goal" not in project_pages.project_page(p, [])[1]
    p["outcome"] = "The garden gets water. " * 20
    assert "<summary>The whole goal</summary>" in project_pages.project_page(p, [])[1]


def test_a_date_of_another_year_shows_its_year():
    year = time.strftime("%Y")
    assert [project_pages.day(d) for d in (year + "-12-05", "2020-12-05", "2026-02-31", "")] == ["5 December", "5 December 2020", "2026-02-31", ""]


def test_the_server_page_keeps_a_gap_name_that_stands_in_a_specification():
    page = board_server.project_html("a & b", "<p>{{token}} {{title}}</p>", 1.5, "t0ken").decode()
    assert "<title>a &amp; b · Run Board</title>" in page and "<p>{{token}} {{title}}</p>" in page and page.count("t0ken") == 1 and 'name="read" content="1.500"' in page


def test_a_page_shows_the_last_facts_at_once_and_the_new_ones_later(garden, monkeypatch):
    projects, gate, real = view(garden), threading.Event(), pr.read
    assert "Water &lt;" not in projects.page("/projects")[1] and "Nobody carries a can" in projects.page("/projects/garden-water")[1]
    monkeypatch.setattr(pr, "read", lambda *a: gate.wait(9) and real(*a))
    (garden / "SPEC.md").write_text(SPEC.replace("Nobody carries a can", "The can stays dry"), encoding="utf-8")
    projects.read_at -= 60
    begin = time.monotonic()
    assert "Nobody carries a can" in projects.page("/projects/garden-water")[1] and time.monotonic() - begin < 5
    gate.set()
    while "The can stays dry" not in projects.page("/projects/garden-water")[1]:
        assert time.monotonic() - begin < 9
        time.sleep(0.02)


def test_all_work_folders_of_a_repository_share_one_git_folder(garden):
    beside = garden.parent / "beside"
    git(garden, "worktree", "add", "-q", str(beside), "-b", "other")
    assert pr.repository(beside) == pr.repository(garden) == (garden / ".git").resolve()
    (beside / ".git").write_bytes(b"\xff")
    assert pr.repository(beside) != pr.repository(garden)


def test_a_card_of_today_stands_on_the_page_of_the_project_whose_folder_its_tab_has(garden):
    card = {"session": "s", "title": "Which hose?"}
    inside = view(garden, [card], [{"session": "s", "cwd": str(garden / "docs")}]).page("/projects/garden-water")[1]
    beside = view(garden, [card], [{"session": "s", "cwd": str(garden) + "-2"}]).page("/projects/garden-water")[1]
    assert '<a href="/">Answer it on Today</a>' in inside and "Which hose?" in inside and "Which hose?" not in beside


def test_a_project_that_cannot_be_read_says_so_on_the_list_and_on_its_page(garden, monkeypatch):
    v = view(garden)
    monkeypatch.setattr(pr, "read", lambda *a: 1 / 0)
    for path in ("/projects", "/projects/garden-water"):
        assert "Garden &lt;Water&gt; is not read. ZeroDivisionError" in v.page(path)[1]


@pytest.mark.planted("scripts/run_board/projects.html", "<main", "<main style='color:red'")
def test_the_page_has_nothing_inline_that_its_own_policy_blocks():
    page = "".join((board_server.HERE / name).read_text(encoding="utf-8") for name in ("projects.html", "projects.js"))
    assert "{{token}}" in page and "style=" not in page and "onclick" not in page and "<script>" not in page


def test_the_newest_copy_of_a_project_counts(garden, tmp_path):
    copy = tmp_path / "work" / "garden-copy"
    git(garden, "worktree", "add", "-q", "-b", "next", str(copy))
    (copy / "SPEC.md").write_text(SPEC.replace("- R5: Rain", "- R8: Wind stops it\n- R5: Rain"), encoding="utf-8")
    subprocess.run(["git", "-C", str(copy), "-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-q", "--no-verify", "-am", "y", "--date", "2099-01-01T00:00:00Z"],
                   check=True, capture_output=True, env={"GIT_COMMITTER_DATE": "2099-01-01T00:00:00Z", "PATH": "/usr/bin:/bin:/opt/homebrew/bin"})
    assert pr.specs([garden, copy])["garden-water"][2] == copy and pr.specs([garden])["garden-water"][2] == garden


@pytest.mark.parametrize("body, runs", [
    ({"project": "garden-water", "file": 0}, []),                               # a text file goes to Orca
    ({"project": "garden-water", "file": 2}, ["one-page.html"]),                # a page goes to the browser
    ({"project": "garden-water", "file": -1}, None), ({"project": "garden-water", "file": 9}, None), ({"project": "garden-water", "file": True}, None),
    ({"project": "garden-water", "file": "../../etc/passwd"}, None), ({"project": "other", "file": 0}, None), ({}, None)])
def test_only_a_listed_file_opens(garden, body, runs):
    shown, asked = [], []
    v = view(garden, show=lambda cmd, **_: shown.append(cmd), ask=lambda *a: asked.append(a) or {})
    v.read()
    assert [f[0] for f in v.facts["garden-water"]["files"]] == ["Specification", "Requirements", "One page"]
    problem = v.open(body)
    if runs is None:
        assert problem and not shown and not asked
    else:
        assert problem is None and [c[1].endswith(r) for c, r in zip(shown, runs, strict=True)] == [True] * len(runs) and len(asked) == 1 - len(runs)


@pytest.mark.parametrize("name, how", [("run.command", "file"), ("../outside.md", "file"), ("docs/link.md", "link"), ("docs/tool.sh", "file"), ("docs/page.html", "link to a script")])
def test_a_name_in_the_specification_opens_nothing_outside_the_project_and_runs_nothing(garden, name, how):
    file = garden / name
    outside = garden.parent / "secret.md"
    script = garden / "docs" / "script.command"
    for one in (outside, script):
        one.write_text("# x", encoding="utf-8")
    if how == "file":
        file.write_text("# x", encoding="utf-8")
    else:
        file.symlink_to(outside if how == "link" else script)
    spec = garden / "SPEC.md"
    assert pr.inside(file, garden) is None and pr.inside(spec, garden) == spec.resolve()
    assert [f[0] for f in pr.read_files("garden-water", spec, {"documents": "[%s]" % name}, garden)] == ["Specification", "One page"]


def test_a_file_that_becomes_a_script_after_the_page_was_read_does_not_open_and_a_text_never_runs(garden):
    shown = []
    v = view(garden, show=lambda cmd, **_: shown.append(cmd), ask=lambda *_: None)          # Orca does not answer
    v.read()
    page = Path(v.facts["garden-water"]["files"][2][1])
    page.unlink()
    (garden / "x.command").write_text("echo", encoding="utf-8")
    page.symlink_to(garden / "x.command")
    assert v.open({"project": "garden-water", "file": 2}) and not shown
    assert v.open({"project": "garden-water", "file": 0}) is None and shown[0][:-1] == (["open", "-t"] if sys.platform == "darwin" else ["xdg-open"])
