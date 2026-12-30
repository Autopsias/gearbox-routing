"""A copy of the page starts no tab, and a replaced answer starts none."""
from pathlib import Path
from types import SimpleNamespace

from test_start_tab import desk  # noqa: F401 — the fixture
from test_start_tab import board_server, st


def test_only_the_page_on_its_own_port_keeps_the_real_launch():
    def board():
        return SimpleNamespace(starts=SimpleNamespace(launch="real", path=Path("starts.ndjson")), open_file=Path("open.json"))
    real, copy = board(), board()
    board_server.only_the_real_page_starts(real, board_server.PORT)
    board_server.only_the_real_page_starts(copy, 8801)
    assert real.starts.launch == "real" and real.starts.path.name == "starts.ndjson" and copy.starts.path.name == "starts-copy.ndjson"
    assert copy.starts.launch is st.copy_launch
    assert real.open_file.name == "open.json" and copy.open_file.name == "open-copy.json"
    assert st.copy_launch("agent", "launch")[1]["error"]["code"] in st.REFUSALS


def test_an_answer_that_a_newer_click_replaces_during_the_start_starts_no_tab(desk):  # noqa: F811
    desk.pick()
    asked = desk.starts.ask

    def answer_again(*command):
        desk.pick("aaaaaaaaaaaa", ts=desk.now)
        return asked(*command)
    desk.starts.ask = answer_again
    assert "replaced" in desk.click("0123456789ab") and not desk.launches


def test_an_answer_that_an_agent_may_have_clicked_starts_no_tab_and_stays(desk):  # noqa: F811
    desk.pick()
    desk.boss.pressed = lambda clicks: [True] * len(clicks)
    assert "no proof" in desk.click("0123456789ab") and not desk.launches
    assert desk.waiting() == ["0123456789ab"]


def test_a_copy_writes_no_click(desk):  # noqa: F811
    number = desk.job()
    desk.starts.launch = st.copy_launch
    assert "test copy" in desk.click(number) and not desk.page.picks.exists() and not desk.starts.log


def test_a_start_that_never_ended_is_not_called_started(desk):  # noqa: F811
    number = desk.job()
    job = next(j for j in desk.starts.every() if j["id"] == number)
    desk.starts.add(number, "starting", repo=job["path"], order=st.order(job))
    assert desk.click(number) == st.LOOK


def test_a_direction_to_a_later_tab_with_the_same_name_carries_no_answer(desk):  # noqa: F811
    desk.pick()
    desk.boss.add("direction", tab="Closed", session="another", message="Take A1 for the other question.", sent=True, ts=desk.now)
    assert desk.waiting() == ["0123456789ab"]


def test_a_coordinate_message_to_a_later_tab_with_the_same_name_carries_no_answer(desk):  # noqa: F811
    desk.pick()
    desk.page.open = [{"name": "Closed", "session": "another"}]
    desk.page.passed = [{"to": "Closed", "at": desk.now, "message": "Take A1 for the other question."}]
    assert desk.starts.coordinator.had()({"id": "0123456789ab", "tab": "Closed", "session": "closed", "ts": desk.now - 60, "key": "A1"}) is False


def test_a_coordinate_message_is_no_proof_so_the_answer_stays(desk):  # noqa: F811
    desk.pick()
    desk.page.passed = [{"to": "Closed", "at": desk.now, "message": 'Run `owner_word.py "pick 0123456789ab"`'}]
    assert desk.waiting() == ["0123456789ab"]


def test_one_direction_for_a1_carries_only_the_click_that_it_numbers(desk):  # noqa: F811
    desk.pick()
    desk.pick("aaaaaaaaaaaa", card="c2")
    desk.boss.add("direction", tab="Closed", session="closed", message='Take A1 for logs: `owner_word.py "pick aaaaaaaaaaaa"`', sent=True, ts=desk.now)
    assert desk.waiting() == ["0123456789ab"]
