"""Today's number in a file: it follows each read and each click, and it is never older than the tabs."""
import json
import sys
import threading
import time
import urllib.request
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import board_server  # noqa: E402
import local_runs  # noqa: E402
import open_count  # noqa: E402
from test_today import card_of, view  # noqa: E402,F401 — the fixture: two open tabs with their questions


@pytest.fixture
def board(view, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setattr(local_runs, "past_queue_durations", dict)
    made = board_server.Board(tmp_path / "h.json", tmp_path / "c.ndjson", today=view)
    made.starts.path, made.starts.log = tmp_path / "starts.ndjson", []
    return made


def stored(board):
    return json.loads(board.open_file.read_text(encoding="utf-8"))


def test_the_time_in_the_file_is_the_time_of_the_read_not_of_the_write(board, view):  # noqa: F811
    view.read()
    view.facts["read_at"] = read_at = time.time() - 500
    board.count()                                              # a click writes again, but the tabs were not read
    assert stored(board)["at"] == read_at


@pytest.mark.planted("scripts/run_board/board_server.py", "        board.count()\n", "")
def test_an_answer_changes_the_file_before_the_next_read(board, view):  # noqa: F811
    view.read()
    before, read_at = stored(board)["open"], view.facts["read_at"]
    server = board_server.Server(("127.0.0.1", 0), board_server.Handler)
    server.board = board
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        card = card_of(view, "Old index")
        host = "127.0.0.1:%d" % server.server_address[1]
        request = urllib.request.Request("http://%s/pick" % host, data=json.dumps({"card": card["id"], "seen": card["seen"], "key": "A2"}).encode(),
                                         headers={"Content-Type": "application/json", "Origin": "http://" + host, "X-Board-Token": board.token})
        with urllib.request.urlopen(request, timeout=20) as answer:  # noqa: S310 — our own test server
            shown = json.load(answer)
    finally:
        server.shutdown()
        server.server_close()
    assert stored(board)["open"] == before - 1 == shown["waiting"] and view.facts["read_at"] == read_at


@pytest.mark.planted("scripts/run_board/board_server.py", "UNSEEN_S = 600", "UNSEEN_S = 1800")
def test_with_the_coordinator_on_and_no_page_the_file_gets_a_new_time_after_10_minutes(board, view):  # noqa: F811
    view.read()
    board.coordinator.add("start", mode="on", after="")
    board.open_file.write_text(json.dumps({"open": 9, "at": 1}), encoding="utf-8")
    view.facts["read_at"] = time.time() - 599
    assert not board.due()
    view.facts["read_at"] = time.time() - 601                  # no tab changed, and nobody looks
    assert board.due()
    board.read_today()
    assert time.time() - stored(board)["at"] < 60


@pytest.mark.planted("scripts/run_board/open_count.py", "            traceback.print_exc()", "            path.unlink()")
def test_a_failed_write_keeps_the_old_file_and_breaks_nothing(tmp_path):
    class Broken:
        facts = {"read_at": 1}

        def state(self):
            raise ValueError("planted")

    path = tmp_path / "open.json"
    path.write_text('{"open": 2, "at": 1}', encoding="utf-8")
    open_count.write(path, Broken())
    assert path.read_text(encoding="utf-8") == '{"open": 2, "at": 1}'
