"""The proofs for the coordinator behind the Today view: which order and which direction counts as the owner's."""
import json
from datetime import timedelta

import pytest
import test_owner_word
from test_owner_word import PAGE, T0, agent, click, ow, used

home = test_owner_word.home  # the fixture


def ledger(path, *rows):
    """(kind, minute) or (kind, minute, facts): the record that Run Board keeps of its coordinator; ids are d1, d2, ... padded."""
    path.write_text("".join(json.dumps({"id": f"d{i}".ljust(12, "0"), "ts": (T0 + timedelta(minutes=row[1])).timestamp(), "type": row[0], **(row[2] if len(row) > 2 else {})}) + "\n"
                            for i, row in enumerate(rows)), encoding="utf-8")
    return path


GONE = ("direction", 9, {"sent": True, "tab": "Disk", "message": "Wait for the release."})


@pytest.mark.parametrize("rows, proved", [
    ([("start", 1), GONE], True), ([("start", 1), ("pause", 2), ("resume", 3), GONE], True), ([("stop", 0), ("start", 1), GONE, ("stop", 10)], True),
    ([("start", 1), ("stop", 2), GONE], False), ([("start", 1), ("pause", 2), GONE], False), ([("start", 1), ("stop", 2), ("resume", 3), GONE], False),
    ([GONE], False), ([GONE, ("start", 10)], False), ([("start", 9 - 24 * 60), GONE], False), ([("start", 10 - 24 * 60), GONE], True),
    ([("start", 1), ("direction", 9, {**GONE[2], "sent": False, "proposed": True})], False), ([("start", 1), ("order", 9, GONE[2])], False)],
    ids=["start", "resumed", "stopped-later", "stop-between", "paused", "resume-after-a-stop", "no-start", "start-after-it", "24-hours", "just-inside", "proposed", "an-order-is-no-direction"])
def test_a_direction_is_proved_only_while_the_owner_lets_the_coordinator_run(home, tmp_path, rows, proved):
    kept = ledger(tmp_path / "c.ndjson", *rows)
    ident = next(f"d{i}".ljust(12, "0") for i, row in enumerate(rows) if row[1] == 9)
    found, why = ow.direction(ident, kept, home(agent(0)))
    assert bool(found) is proved and bool(why) is not proved
    assert ow.direction(ident, kept, home(agent(0)), now=T0.timestamp() + 9 * 60 + 86400)[0] is None      # an old one, sent again by somebody


def test_what_the_proof_of_a_direction_and_of_an_order_says(home, tmp_path, monkeypatch, capsys):
    kept, h = ledger(tmp_path / "c.ndjson", ("start", 1), ("order", 5, {"text": "Delete the old index."}), ("direction", 9, {**GONE[2], "reason": "It comes first."})), home(agent(0))
    monkeypatch.setattr(ow.direction, "__defaults__", (kept, h, None))
    monkeypatch.setattr(ow.order, "__defaults__", (kept, h, None))
    monkeypatch.setattr(ow.pick, "__defaults__", (kept, h))
    assert ow.main(["direction d20000000000"]) == 0
    out = capsys.readouterr().out
    assert out.startswith("PROVED") and 'the tab "Disk":\nWait for the release.\nReason: It comes first.\n' in out and ow.COORDINATOR_ORDER in out and ow.COVERS not in out
    assert ow.main(["order d10000000000"]) == 0
    out = capsys.readouterr().out
    assert out.startswith("PROVED") and "Delete the old index." in out and ow.COVERS in out
    assert ow.main(["order d20000000000"]) == 1 and ow.main(["direction d10000000000"]) == 1 and ow.main(["direction ffffffffffff"]) == 1
    assert capsys.readouterr().out.count("NOT PROVED") == 3


def test_an_order_of_the_owner_ends_after_a_day(home, tmp_path):
    kept, h, sent = ledger(tmp_path / "c.ndjson", ("order", 5, {"text": "Go."})), home(agent(0)), T0.timestamp() + 5 * 60
    assert ow.order("d00000000000", kept, h, now=sent + 86399)[0]
    found, why = ow.order("d00000000000", kept, h, now=sent + 86400)
    assert found is None and "older than a day" in why


PRESS = {"command": "curl -d @x " + PAGE + "coordinator"}


def test_a_press_of_an_agent_on_the_coordinator_proves_nothing(home, tmp_path):
    words, go = "d10000000000", "d20000000000"
    kept = ledger(tmp_path / "c.ndjson", ("start", 5), ("order", 6, {"text": "Go."}), ("direction", 9, GONE[2]))
    assert ow.direction(go, kept, home(used(-20, "Bash", **PRESS)))[0] and ow.order(words, kept, home(used(-20, "Bash", **PRESS)))[0]
    h = home(used(0, "Bash", **PRESS))
    assert "agent" in ow.direction(go, kept, h)[1] and "agent" in ow.order(words, kept, h)[1]
    kept = ledger(tmp_path / "c.ndjson", ("start", -30), ("pause", -20), ("resume", 5), GONE)      # the owner's start, and an agent that ended the pause
    assert "agent" in ow.direction("d30000000000", kept, h)[1]


def clicked_beside(home, tmp_path, command):
    kept = click(tmp_path / "picks.ndjson", ("a", 5, "c1"))
    return bool(ow.pick("a" * 12, kept, home(used(0, "Bash", command="curl -s " + PAGE + "today.json; " + command)))[0])


@pytest.mark.planted("scripts/owner_word.py", r"/coordinator\b(?![.-]\w)", r"/coordinator\b")
@pytest.mark.parametrize("reads", ["cat run_board/coordinator.py", "tail -4 ~/.gearbox-state/run-board/coordinator.ndjson", "cat ~/.gearbox-state/run-board/coordinator-build/RESULT.md"])
def test_a_command_that_reads_the_coordinators_files_is_no_press(home, tmp_path, reads):
    assert clicked_beside(home, tmp_path, reads)


@pytest.mark.planted("scripts/owner_word.py", r"|/coordinator\b(?![.-]\w)", "")
@pytest.mark.parametrize("sends", ["curl -d @x $U/coordinator", "curl -d @x '$U/coordinator'.", "curl -d @x $U/coordinator?a=1", "curl $U/coordinator -d @x"])
def test_a_command_that_can_press_the_coordinators_buttons_still_counts(home, tmp_path, sends):
    assert not clicked_beside(home, tmp_path, sends)
