"""fleet_pages.py: the First Mate pages at Today's address, their policy, and the follow-up click."""
import base64
import hashlib
import http.client
import json
import os
import re
import shutil
import subprocess
import sys
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import board_server  # noqa: E402
import fleet_pages as fp  # noqa: E402

import followup  # noqa: E402
import owner_word as ow  # noqa: E402
import snapshot  # noqa: E402

TOKEN = "t0ken"


@pytest.fixture
def home(tmp_path, monkeypatch):
    """A ledger, a snapshot and a built site of our own."""
    monkeypatch.setattr(followup, "LEDGER", tmp_path / "ledger.json")
    monkeypatch.setattr(fp, "SITE", tmp_path / "site")
    monkeypatch.setattr(fp, "SNAPSHOT", tmp_path / "snapshot.json")
    monkeypatch.setenv("FLEET_HOLDS", str(tmp_path / "holds.ndjson"))
    with followup.locked() as items:
        base = {"title": "re-count", "due": "2020-01-01", "check": "run x", "repo": "/r/g", "who": "agent",
                "source": "", "created": "", "closed": "", "result": "", "needs_you": ""}
        items.append({**base, "id": "aaa111", "status": "needs-you", "needs_you": "A1 keep; A2 drop", "result": "3 of 5."})
        items.append({**base, "id": "bbb222", "status": "open"})
        items.append({**base, "id": "ccc333", "status": "done"})
    shutil.copy(fp.FLEET / "fixtures" / "snapshot.realistic.json", fp.SNAPSHOT)
    assert fp.build() is None
    return tmp_path


@pytest.fixture
def port(home):
    server = board_server.Server(("127.0.0.1", 0), board_server.Handler)
    server.board = SimpleNamespace(token=TOKEN, today=SimpleNamespace(picks=home / "picks.ndjson"), reread=lambda: None, projects=SimpleNamespace(page=lambda path: None))  # ty: ignore[invalid-assignment]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server.server_address[1]
    server.shutdown()
    server.server_close()


def ask(port, path, body=None, **headers):
    if path == "/followup" and body and "seen" not in body:           # the button sends what its page showed
        body = {**body, "seen": next((followup.mark(i) for i in followup.load() if i["id"] == body.get("id")), "")}
    link = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
    own = {"Host": "127.0.0.1:%d" % port}
    if body is not None:
        own.update({"Origin": "http://127.0.0.1:%d" % port, "Content-Type": "application/json", "X-Board-Token": TOKEN})
    own.update({k.replace("_", "-"): v for k, v in headers.items()})
    link.request("GET" if body is None else "POST", path, None if body is None else json.dumps(body), own)
    reply = link.getresponse()
    return reply.status, reply.read(), reply.headers


def status(number):
    return next(i for i in followup.load() if i["id"] == number)


def records(home):
    return ow.picks(home / "picks.ndjson")


def test_each_address_shows_its_page_with_the_top_bar_and_the_token(port):
    for path, words in (("/money", b"Fleet Costs"), ("/repositories", b"Every repository"), ("/followups", b"Every check booked"),
                        ("/project/beacon-recall.html", b"beacon-recall")):
        code, body, headers = ask(port, path)
        assert code == 200 and words in body and b'<meta name="board-token" content="t0ken">' in body, path
        assert b'<a href="/runs">Test runs</a>' in body and b"class=\"brand\"" not in body
        assert "script-src 'sha256-" in headers["Content-Security-Policy"]


@pytest.mark.parametrize("path", ["/project/..", "/project/../costs.html", "/project/%2e%2e%2fcosts.html",
                                  "/project/nothing.html", "/project/", "/costs.html", "/snapshot.json"])
def test_no_other_address_reaches_a_file(port, path):
    assert ask(port, path)[0] == 404


def test_a_foreign_host_and_a_wrong_token_are_refused(port, home):
    assert ask(port, "/money", Host="evil.example")[0] == 403
    body = {"op": "drop", "id": "bbb222", "text": "x"}
    assert ask(port, "/followup", body, X_Board_Token="x")[0] == 403
    assert ask(port, "/followup", body, Origin="http://evil.example")[0] == 403
    assert status("bbb222")["status"] == "open" and not records(home)


def test_the_policy_allows_the_two_scripts_of_the_built_page_and_no_third(port, home):
    page = (fp.SITE / "costs.html").read_text(encoding="utf-8")
    (fp.SITE / "costs.html").write_text(page.replace("</body>", "<script>alert(1)</script></body>"), encoding="utf-8")
    _, body, headers = ask(port, "/money")
    policy = re.search(r"script-src ([^;]*);", headers["Content-Security-Policy"])
    assert policy
    allowed = policy.group(1).split()
    found = ["'sha256-%s'" % base64.b64encode(hashlib.sha256(s).digest()).decode()
             for s in re.findall(rb"<script>(.*?)</script>", body, re.S)]
    assert len(allowed) == 2 and set(allowed) == set(found[:2]) and found[2] not in allowed


def test_a_page_older_than_the_code_is_built_again_and_a_missing_site_says_so(port, home, monkeypatch):
    (fp.SITE / "costs.html").write_text("old", encoding="utf-8")
    os.utime(fp.SITE / "index.html", (0, 0))
    assert b"Fleet Costs" in ask(port, "/money")[1]
    monkeypatch.setattr(fp, "SITE", home / "no-site")
    monkeypatch.setattr(fp, "SNAPSHOT", home / "no-snapshot.json")
    code, body, _ = ask(port, "/money")
    assert code == 200 and b"not built yet" in body


def test_a_click_changes_the_ledger_leaves_a_record_and_the_snapshot_keeps_its_schema(port, home):
    code, out, _ = ask(port, "/followup", {"op": "move", "id": "bbb222", "text": "2999-01-02"})
    assert code == 200 and "stale" not in json.loads(out) and status("bbb222")["due"] == "2999-01-02"
    snap = json.loads(fp.SNAPSHOT.read_text(encoding="utf-8"))
    snapshot.jsonschema.Draft202012Validator(snapshot.load_schema()).validate(snap)
    mine = [a for a in snap["alerts"] if a["source"] == "followup"]
    assert mine and all(a["first_seen"] for a in mine)
    first = mine[0]["first_seen"]
    assert ask(port, "/followup", {"op": "drop", "id": "bbb222", "text": "not needed"})[0] == 200
    again = json.loads(fp.SNAPSHOT.read_text(encoding="utf-8"))
    assert [a["first_seen"] for a in again["alerts"] if a["source"] == "followup" and "aaa111" in a["text"]] == [first]
    move, drop = records(home)
    assert (move["card"], move["key"], move["tab"], move["delivered"]) == ("followup-bbb222", "move", None, True)
    assert drop["key"] == "drop" and ow.pick(drop["id"], home / "picks.ndjson", home)[0] == drop


@pytest.mark.parametrize("body, code", [
    ({"op": "answer", "id": "aaa111", "text": "A1"}, 409),      # it waits for the owner
    ({"op": "drop", "id": "ccc333", "text": "x"}, 409),         # already closed
    ({"op": "run", "id": "bbb222", "text": "x"}, 400),
    ({"op": "drop", "id": "bbb222", "text": " "}, 400),
    ({"op": "drop", "id": "bbb222", "text": "x" * 2001}, 400),           # longer than the ledger command takes
    ({"op": "move", "id": "bbb222", "text": "next week"}, 400),          # followup.py refuses the date
])
def test_a_refused_click_changes_and_records_nothing(port, home, body, code):
    before = followup.LEDGER.read_bytes()
    reply = ask(port, "/followup", body)
    assert reply[0] == code and followup.LEDGER.read_bytes() == before and not records(home)
    if body["op"] == "answer":
        assert json.loads(reply[1])["error"] == "Answer it on Today"


@pytest.mark.parametrize("broken", ["render", "snapshot"])
def test_a_failure_after_the_change_says_saved_and_old_and_keeps_the_record(port, home, monkeypatch, broken):
    def fail(*_):
        raise OSError("disk full")
    if broken == "render":
        monkeypatch.setattr(fp.render, "main", fail)
    else:
        fp.SNAPSHOT.write_text("{", encoding="utf-8")
    code, out, _ = ask(port, "/followup", {"op": "drop", "id": "bbb222", "text": "x"})
    assert code == 200 and "saved" in json.loads(out)["stale"] and "old" in json.loads(out)["stale"]
    assert status("bbb222")["status"] == "dropped" and [r["key"] for r in records(home)] == ["drop"]


def test_an_agent_that_presses_the_followup_button_is_seen():
    assert ow.PRESSES.search("curl -X POST http://127.0.0.1:8790/followup")
    assert not ow.PRESSES.search("open http://127.0.0.1:8790/followups and read scripts/followup.py")


def test_the_board_imports_the_pages_without_jsonschema(tmp_path):
    code = ("import sys; sys.modules['jsonschema'] = None; sys.path.insert(0, sys.argv[1]); "
            "import fleet_pages, followup_actions, render_pages; assert 'snapshot' not in sys.modules")
    subprocess.run([sys.executable, "-c", code, str(HERE)], check=True, timeout=60, env={**os.environ, "HOME": str(tmp_path)})


APP = "scripts/fleet/assets/app.js"


@pytest.mark.skipif(not shutil.which("node"), reason="needs node")
@pytest.mark.planted(APP, 'fetch("/followup"', 'fetch("/decide"')
def test_the_button_of_the_served_page_posts_to_followup_with_the_boards_token():
    script = """
        const calls = [], out = {}
        let click
        const box = { querySelector: (s) => s === '.fu-text' ? { value: 'done' } : out }
        const button = { getAttribute: (n) => ({ 'data-op': 'drop', 'data-id': 'bbb222' })[n], closest: () => box }
        global.window = {}
        global.document = { documentElement: {}, getElementById: () => null,
          querySelector: () => ({ content: 't0ken' }), addEventListener: (_, f) => { click = f } }
        global.fetch = async (path, o) => { calls.push([path, o.headers, JSON.parse(o.body)])
          return { ok: true, json: async () => ({ stale: 'saved, page old' }) } }
        require(process.argv[1])
        click({ target: { closest: (s) => s === '.fu-act' ? button : null } })
        setTimeout(() => console.log(JSON.stringify({ calls, said: out.textContent })), 20)"""
    got = json.loads(subprocess.run(["node", "-e", script, str(fp.FLEET / "assets" / "app.js")],
                                    capture_output=True, text=True, check=True, timeout=30).stdout)
    path, headers, body = got["calls"][0]
    assert path == "/followup" and headers["X-Board-Token"] == "t0ken" and body["id"] == "bbb222"
    assert got["said"] == "saved, page old"


@pytest.mark.parametrize("seen", ["", None, "stale"])
def test_a_page_older_than_the_item_cannot_drop_its_new_question(port, home, seen):
    old = followup.mark(status("bbb222"))
    with followup.locked() as items:
        next(i for i in items if i["id"] == "bbb222").update(status="needs-you", needs_you="A1 new; A2 question")
    code, body, _ = ask(port, "/followup", {"op": "drop", "id": "bbb222", "text": "x", "seen": old if seen == "stale" else seen})
    assert code == 409 and b"load the page again" in body and status("bbb222")["status"] == "needs-you" and not records(home)
    page = ask(port, "/followups")[1].decode()
    assert 'data-seen="%s"' % followup.mark(status("bbb222")) in page      # loading again is enough
