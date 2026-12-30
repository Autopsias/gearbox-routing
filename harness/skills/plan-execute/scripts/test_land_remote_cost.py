"""The gate asks the AWS cost, says which kind of run it is, and runs here at the limit (cirun contract section 12).

Also: a fallback inside a queued job asks for no second place, and the documented `mac_part` example is valid.
"""
import json

import pytest

import remote_gate as rg
import ship_state_io as ssio
from test_land_remote_gate import SCRIPTS, _lines, execute, fakes, gate, git_repo, govruns, n


@pytest.mark.parametrize("session,kind", [("s01", "session"), ("land:plan-x", "land")])
def test_the_gate_asks_the_cost_first_and_says_which_kind_of_run_it_is(tmp_path, monkeypatch, session, kind):
    b = fakes(tmp_path, monkeypatch, [[0, "passed"]])
    top = git_repo(tmp_path / "repo")
    rg.execute(gate(tmp_path / "m.txt"), str(top), 60, {}, str(tmp_path), "verify", session)
    assert _lines(b / "status.log") == [["status", "--refresh"]] and _lines(b / "kind.log") == [kind]


@pytest.mark.parametrize("answer", [[0, "passed"], [75, "cost_limit"]])
def test_the_gate_passes_on_the_cost_warning(tmp_path, monkeypatch, capsys, answer):
    b = fakes(tmp_path, monkeypatch, [answer])
    real = (b / "cirun").read_text().split("\n", 1)
    (b / "cirun").write_text(real[0] + "\nimport sys\nprint('cirun: warning: about $245\\ncirun: other noise', file=sys.stderr)\n"
                             + real[1])
    execute(tmp_path, gate(tmp_path / "m.txt"))
    err = capsys.readouterr().err
    assert "cirun: warning: about $245" in err and "other noise" not in err


def test_the_cost_limit_is_said_in_the_result(tmp_path, monkeypatch):
    fakes(tmp_path, monkeypatch, [[75, "cost_limit"]])
    res, _ = execute(tmp_path, gate(tmp_path / "m.txt"))
    assert ssio.argv_outcome(res) == "pass" and "AWS limit reached, this run used the Mac" in res["note"], res


def test_a_fallback_inside_a_queued_job_asks_for_no_second_place(tmp_path, monkeypatch):
    b = fakes(tmp_path, monkeypatch, [[75, "network"]])
    monkeypatch.setenv("GOVRUN_CORES", "2")
    marker = tmp_path / "m.txt"
    res, _ = execute(tmp_path, gate(marker))
    assert ssio.argv_outcome(res) == "pass" and n(marker) == 1 and not govruns(b), res


def test_the_documented_mac_part_example_passes_the_argument_check():
    text = (SCRIPTS.parent / "references" / "verify-gates.md").read_text()
    block = text.split('```json\n"ci-check": {', 1)[1].split("\n}\n```", 1)[0]
    example = json.loads('{"ci-check": {' + block + "}}")
    assert rg.unreadable(example["ci-check"]) is None
