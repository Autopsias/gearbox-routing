"""The route and the progress line (progress.py), and the page header that ask_page.py writes from it."""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import progress  # noqa: E402

PRD = ["Problem and users", "OKRs", "Scope and non-goals", "Invariants", "Shared nouns and seams", "Journeys",
       "Epic map", "Deferred decisions and risks"]


def _doc(root: Path, name: str, heads: list[str], open_from: int, status: str = "draft") -> None:
    f = root / name
    f.parent.mkdir(parents=True, exist_ok=True)
    body = "\n".join(f"## {h}\n{'[OPEN]' if i >= open_from else '- text [L1]'}\n" for i, h in enumerate(heads))
    f.write_text(f"---\ntemplate: x\nstatus: {status}\n---\n# T\n\n{body}")


def _agree(root: Path, stages: str) -> None:
    log = root / "docs/spec/log.md"
    log.parent.mkdir(parents=True, exist_ok=True)
    with log.open("a") as fh:
        fh.write(f'## L1 · 2026-12-25 · spec · - · accept\nP: Stages: {stages} — about 9 questions\nA: "yes"\n\n')


def _line(root: Path) -> str:
    text = progress.line(root)
    assert text
    return text


def test_the_line_counts_down_as_the_documents_grow(tmp_path):
    _agree(tmp_path, "vision, prd")
    assert _line(tmp_path) == ("Progress: stage 1 of 2 (Vision) · 0 of 4 sections written · about 48 questions left, "
                               "about 2 h 25 min without breaks · next: purpose")
    vision = ["Purpose", "Principles", "Scope", "Alignment test"]
    _doc(tmp_path, "VISION.md", vision, 2)
    second = _line(tmp_path)
    assert "2 of 4 sections written · about 39 questions left" in second and second.endswith("next: scope")
    _doc(tmp_path, "VISION.md", vision, 9, "final")
    _doc(tmp_path, "docs/spec/prd.md", PRD, 4)
    assert _line(tmp_path).startswith("Progress: stage 2 of 2 (PRD) · 4 of 8 sections written · about 15 questions left")
    _doc(tmp_path, "docs/spec/prd.md", PRD, 9)
    assert _line(tmp_path).endswith("about 2 questions left, about 5 min without breaks · next: your read of the whole document")
    _doc(tmp_path, "docs/spec/prd.md", PRD, 9, "final")
    assert _line(tmp_path) == "Progress: all 2 stages done · next: the first plan"


def test_the_newest_agreed_route_counts_and_without_one_there_is_no_line(tmp_path):
    assert progress.line(tmp_path) is None and progress.main([str(tmp_path)]) == 3
    _agree(tmp_path, "vision, prd, architecture, prd-epic, views")
    _agree(tmp_path, "prd, architecture")
    assert "stage 1 of 2 (PRD)" in _line(tmp_path)


def test_a_second_detailed_block_is_its_own_stage(tmp_path):
    _agree(tmp_path, "prd-epic, prd-epic")
    _doc(tmp_path, "docs/spec/prd-epic-a.md", ["Context"], 9, "final")
    assert "stage 2 of 2 (Detailed block) · 0 of 5" in _line(tmp_path)


def test_every_stage_of_the_contract_has_a_route_entry_and_an_unknown_one_is_refused(tmp_path, capsys):
    contract = (HERE.parent / "references/contract.md").read_text()
    slugs = re.search(r"\*\*Valid phase/mode slugs:\*\* (.*)\.", contract)
    assert slugs and {x.strip("` ") for x in slugs[1].split(",")} - {"plan-builder"} == set(progress.STAGES)
    assert progress.main([str(tmp_path), "--route", ", ".join(progress.STAGES)]) == 0
    out = capsys.readouterr()
    assert "Not measured, so a rough number: Brainstorm, Research, Brief, Experience, Business case." in out.out
    assert "P: Stages: vision, brainstorm" in out.err
    assert progress.main([str(tmp_path), "--route", "vision, prds"]) == 2


@pytest.mark.parametrize("agreed", [True, False])
def test_the_page_header_is_written_by_the_script(tmp_path, agreed):
    if agreed:
        _agree(tmp_path, "prd")
    env = dict(os.environ, GRILL_HOME=str(tmp_path / "docs/spec/.question-page"))
    ask = [sys.executable, str(HERE / "ask_page.py")]
    new = subprocess.run([*ask, "new", "--topic", "T", "--intent", "goal"], env=env, capture_output=True, text=True, check=True)
    session = json.loads(new.stdout)["session"]
    card = {"id": "q1", "round": 1, "title": "Q?", "rec": {"option": "A", "why": "w"}, "options": [{"k": "A", "text": "x"}]}
    patch = json.dumps({"intent": "Round 3 of about 16", "questions": [card]})
    r = subprocess.run([*ask, "patch", "--session", session], input=patch, env=env, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    shown = json.loads((Path(session) / "state.json").read_text())["intent"]
    if agreed:
        assert shown.startswith("Stage 1 of 1 (PRD) · 0 of 8 sections written · about 30 questions left")
    else:
        assert shown == "Round 3 of about 16" and "agree the route first" in r.stderr
