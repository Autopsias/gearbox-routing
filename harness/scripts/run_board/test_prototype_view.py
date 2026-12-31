"""The prototypes on a project page, and a plan page in the present style."""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import plan_view  # noqa: E402
import project_facts as pr  # noqa: E402
import prototype_view as pv  # noqa: E402
from test_projects import garden, plan, view  # noqa: E402, F401 — `garden` is a fixture


def record(**more):
    return {"id": "PT1", "kind": "screen", "status": "yes", "question": "Do you find the dry plant?", "yes_bar": "a", "no_bar": "b", "runs_in": "s0", "data": "x", "changed": "a red mark", "ai_check": "ok", "minutes": 5, **more}


@pytest.fixture
def trial(garden):  # noqa: F811
    folder = garden.parent.parent / "Trial" / "prototypes" / "P1"
    folder.mkdir(parents=True)
    for name in ("app.py", "a.html", "mail.txt", "notes.md"):
        (folder / name).write_text("x", encoding="utf-8")
    return folder


def names(garden, r):  # noqa: F811
    (garden / "docs/spec/prototypes.json").write_text(json.dumps({"prototypes": [r]}), encoding="utf-8")
    v = view(garden)
    page = v.page("/projects/garden-water")[1]
    return [f[1].name for f in v.facts["garden-water"]["files"] if f[2] == "look"], page


@pytest.mark.parametrize("kind, evidence, files", [
    ("screen", "~/Trial/prototypes/P1/app.py", ["a.html", "notes.md"]), ("technical", "~/Trial/prototypes/P1/app.py", []), ("data", "3 of 4 lines. Files: ~/Trial/prototypes/ (private)", ["result.md"]),
    ("screen", "~/Trial/other/P1/", []), ("screen", "~/Trial/prototypes/../secret/", [])])
def test_a_prototype_opens_its_pages_and_no_folder_outside_the_trials(garden, trial, kind, evidence, files):  # noqa: F811
    for place in (trial.parent / "PT1" / "result.md", trial.parents[1] / "other/P1/x.html", trial.parents[1] / "secret/y.html"):
        place.parent.mkdir(parents=True, exist_ok=True)
        place.write_text("x", encoding="utf-8")
    found, page = names(garden, record(kind=kind, evidence=evidence))
    assert found == files and page.split('id="prototypes"')[1].split("</section>")[0].count("data-open=") == len(files) and "a red mark" in page and "Works" in page


def test_each_plan_gives_its_prototypes_from_the_copy_that_changed_last(garden):  # noqa: F811
    trees = [garden, *(garden.parent / ("copy%d" % i) for i in range(3))]
    for i, tree in enumerate(trees):
        for n in ("one-2026-03-01", "two-2026-03-02"):
            folder = plan(tree, n, "P1")
            (folder / "spec.json").write_text(json.dumps({"prototypes": [record(question="%s, copy %d?" % (n[:3], i), evidence="x")]}), encoding="utf-8")
            pr.os.utime(folder / "spec.json", (i, i))
    found = pr.read_prototypes("garden", garden / "SPEC.md", trees, [{"name": "one-2026-03-01"}, {"name": "two-2026-03-02"}], garden.parent)
    assert sorted(r["question"] for r in found) == ["one, copy 3?", "two, copy 3?"]


def test_an_old_plan_page_gets_the_present_style_and_asks_the_internet_for_nothing(tmp_path):
    old = tmp_path / "PLAN.html"
    old.write_text('<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Inter"><style>.gone{color:red}</style><p>S01</p>', encoding="utf-8")
    page = plan_view.page(old).decode()
    assert page.index(".gone") < page.index("Bricolage Grotesque") < page.index("<p>S01</p>") and "/fonts/figtree.woff2" in page and "googleapis" not in page.split("</style>")[0]
    assert '<link rel="stylesheet" href="https://fonts' not in page and "googleapis" in old.read_text(encoding="utf-8")


def test_a_name_from_a_record_opens_only_a_trial_folder():
    assert pv.trial_roots([{"evidence": "~/A/prototypes/x and ~/.ssh/id and ~/B/prototypes/ ~/../C/prototypes/x"}], Path("/h")) == ["/h/A/prototypes", "/h/B/prototypes"]
