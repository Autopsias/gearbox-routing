"""Prototype records: shape, the refusal of a new plan, the session text, the report.

Run: pytest skills/plan-builder/scripts/test_prototypes.py -q
"""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

import build_plan  # noqa: E402
import parallel_shaping_fixtures as shaping  # noqa: E402
import prototypes  # noqa: E402

SKIPPED = {"id": "PT1", "kind": "technical", "question": "Does it fit?", "status": "skipped",
           "why_skipped": "a repair with a failing test"}
RAN = {"id": "PT2", "kind": "output", "question": "Is the message useful?", "status": "yes",
       "yes_bar": "names the decision", "no_bar": "lists the inbox", "data": "real: 3 stored days",
       "evidence": "_evidence/prototypes/PT2/", "ai_check": "2 rounds", "owner_look": "yes, this one",
       "changed": "s02 prints 3 lines", "minutes": 20}
PLANNED = {"id": "PT3", "kind": "flow", "question": "Does the path work?", "status": "planned",
           "yes_bar": "one mail arrives", "no_bar": "none arrives", "runs_in": "s01"}


def _spec(*records):
    spec = shaping.chained_justified()
    spec["plan_schema_version"] = 9
    spec.pop("prototypes", None)
    if records:
        spec["prototypes"] = [dict(r) for r in records]
    return spec


def _main(monkeypatch, tmp_path, spec, *flags):
    src, out = tmp_path / "spec-in.json", tmp_path / "plan"
    src.write_text(json.dumps(spec))
    monkeypatch.setattr(sys, "argv", ["build_plan.py", str(src), str(out), *flags])
    build_plan.main()
    return out


def test_first_build_without_records_is_refused_and_a_rebuild_is_not(monkeypatch, tmp_path, capsys):
    with pytest.raises(ValueError, match="PROTOTYPES refused: the plan has no prototype record"):
        _main(monkeypatch, tmp_path, _spec())
    out = _main(monkeypatch, tmp_path, _spec(SKIPPED))
    capsys.readouterr()
    spec = json.loads((out / "spec.json").read_text())
    del spec["prototypes"]
    _main(monkeypatch, tmp_path, spec, "--rebuild")
    assert "WARNING: the plan has no prototype record" in capsys.readouterr().err


def test_a_screen_needs_a_screen_record():
    spec = _spec(RAN)
    spec["items"][0]["touches"] = "web/src/Page.tsx"
    with pytest.raises(ValueError, match="s01 change a screen"):
        prototypes.refuse_new_plan(spec)
    spec["prototypes"].append({**SKIPPED, "kind": "screen"})
    prototypes.refuse_new_plan(spec)


def test_the_current_version_is_refused_and_an_older_plan_is_left_alone(capsys):
    spec = _spec()
    with pytest.raises(ValueError, match="PROTOTYPES refused"):
        prototypes.refuse_new_plan(spec)
    prototypes.warn_plan(spec)
    assert "WARNING: the plan has no prototype record" in capsys.readouterr().err
    spec["plan_schema_version"] = 8
    prototypes.refuse_new_plan(spec)
    prototypes.warn_plan(spec)
    assert not capsys.readouterr().err


@pytest.mark.parametrize("change, fault", [
    ({"id": "P2"}, "id must be PT"),
    ({"kind": "mockup"}, "kind must be one of"),
    ({"status": "done"}, "status must be one of"),
    ({"no_bar": " "}, "needs 'no_bar'"),
    ({"owner_look": ""}, "needs 'owner_look'"),
    ({"ai_check": ""}, "needs 'ai_check'"),
    ({"changed": 3}, "'changed' must be text"),
    ({"verdict": "good"}, "unknown key 'verdict'"),
])
def test_a_malformed_record_is_named(change, fault):
    problems = prototypes.record_problems([{**RAN, **change}])
    assert any(fault in p for p in problems), problems


def test_good_records_pass_and_a_planned_one_names_its_session():
    assert prototypes.record_problems([SKIPPED, RAN, PLANNED], {"s01"}) == []
    assert "runs_in must name the session" in prototypes.record_problems([PLANNED], {"s09"})[0]
    assert "used twice" in " ".join(prototypes.record_problems([RAN, RAN]))
    assert prototypes.record_problems([{**RAN, "kind": "data", "ai_check": ""}]) == []
    # An endeavour names a stage, not a session.
    assert prototypes.record_problems([{**PLANNED, "runs_in": "prd"}]) == []


def test_every_session_reads_the_records_and_the_closing_review_starts_with_a_user():
    spec = _spec(RAN, PLANNED)
    build = build_plan.gen_session_context_md(spec["sessions"][0], {}, spec=spec)
    assert "**PT2** (output, yes)" in build and "evidence: _evidence/prototypes/PT2/" in build
    assert "AI user check" not in build
    closing = build_plan.gen_session_context_md({"id": "s09", "acceptance_review": True}, {}, spec=spec)
    assert "## AI user check (do this first)" in closing


def test_the_page_shows_what_was_tried(monkeypatch, tmp_path):
    out = _main(monkeypatch, tmp_path, _spec({**RAN, "question": "Is <b> safe?"}))
    page = (out / "PLAN.html").read_text()
    assert "Tried before the build" in page and "Is &lt;b&gt; safe?" in page


def test_a_finished_record_of_a_session_wins(tmp_path, capsys):
    (tmp_path / "spec.json").write_text(json.dumps(_spec(PLANNED)))
    done = tmp_path / "_evidence/prototypes"
    done.mkdir(parents=True)
    (done / "PT3.json").write_text(json.dumps({**RAN, "id": "PT3", "kind": "flow", "changed": "Nothing."}))
    assert prototypes.main(["check", str(tmp_path)]) == 0
    assert "flow: 1 ran, 0 changed something, 20 minutes" in "\n".join(prototypes.report([tmp_path]))
    (done / "PT3.json").write_text(json.dumps({**RAN, "id": "PT3", "kind": "flow", "changed": "proposed: s02"}))
    assert "flow: 1 ran, 0 changed something" in "\n".join(prototypes.report([tmp_path]))


def test_a_record_in_a_trial_folder_and_its_plan_counts_once_as_the_one_that_ran(tmp_path):
    trial, plan = tmp_path / "trial/docs/spec", tmp_path / "plan"
    trial.mkdir(parents=True)
    plan.mkdir()
    (trial / "prototypes.json").write_text(json.dumps({"prototypes": [RAN, SKIPPED, PLANNED]}))
    (plan / "spec.json").write_text(json.dumps(_spec(RAN, SKIPPED, {**RAN, **PLANNED, "status": "no"})))
    for order in ([tmp_path / "trial", plan], [plan, tmp_path / "trial"]):
        text = "\n".join(prototypes.report(order))
        assert "output: 1 ran, 1 changed something, 20 minutes" in text
        assert "flow: 1 ran" in text and "technical: 0 ran, 0 changed something, 0 minutes, 1 skipped" in text


def test_check_reads_an_endeavour_and_says_when_nothing_was_listed(tmp_path, capsys):
    assert prototypes.main(["check", str(tmp_path)]) == 2
    (tmp_path / "docs/spec").mkdir(parents=True)
    assert prototypes.main(["check", str(tmp_path)]) == 1
    assert "list the doubts first" in capsys.readouterr().out
    (tmp_path / "docs/spec/prototypes.json").write_text(json.dumps({"prototypes": [RAN]}))
    assert prototypes.main(["check", str(tmp_path)]) == 0
    (tmp_path / "docs/spec/prototypes.json").write_bytes(b"\xff{")
    assert prototypes.main(["check", str(tmp_path)]) == 2
