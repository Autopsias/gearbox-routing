"""open_time.mjs on a server with a fast page, a page that is slow only the first time, one that is slow only the second time, and an empty frame with late data."""
import http.server
import json
import subprocess
import threading
import time

import pytest
from test_states import NO_BROWSER, SCRIPTS, env, stage  # noqa: F401 — fixtures

WORDS = "<h1>Ready</h1><p>" + "The garden gets water when it is dry. " * 20
LATE = """<p>Wait</p><script>fetch('/data').then((r) => r.text()).then((t) => { document.body.innerHTML = t })</script>"""


@pytest.fixture
def site():
    seen, looks = set(), {}

    class Page(http.server.BaseHTTPRequestHandler):
        def log_message(self, format, *args):  # noqa: A002 — the base class names it so
            pass

        def do_GET(self):
            if self.path == "/data" or self.path == "/first" and self.path not in seen or self.path == "/lucky" and looks.get("/lucky"):
                time.sleep(2.5)
            seen.add(self.path)
            looks[self.path] = looks.get(self.path, 0) + 1
            self.send_response(404 if self.path == "/gone" else 200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write((LATE if self.path == "/late" else WORDS).encode())

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Page)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield "http://127.0.0.1:%d" % server.server_address[1]
    server.shutdown()


def run(stage, env, *args):  # noqa: F811
    r = subprocess.run(["node", str(SCRIPTS / "open_time.mjs"), *args], cwd=stage, env=env, capture_output=True, text=True, timeout=180)
    if r.returncode == 2 and NO_BROWSER in r.stderr:
        pytest.skip("no Chromium: " + r.stderr.strip())
    return r


@pytest.mark.planted("skills/ui-craft/scripts/open_time.mjs", "over: content > o.limit }", "over: false }")
def test_a_slow_first_load_and_late_data_are_over_the_limit(stage, env, site):  # noqa: F811
    r = run(stage, env, site + "/first", site + "/late", site + "/lucky", "--pause", "0", "--limit", "2000")
    assert r.returncode == 1, r.stderr
    first, late, lucky = json.loads(r.stdout)["pages"]
    assert first["over"] and first["server"] >= 2400 and late["over"] and late["server"] < 2000 and lucky["over"]


@pytest.mark.planted("skills/ui-craft/scripts/open_time.mjs", "answer.status() >= 400", "answer.status() >= 900")
def test_a_fast_page_passes_and_a_missing_one_is_not_checked(stage, env, site):  # noqa: F811
    assert run(stage, env, site + "/fast", "--pause", "0", "--limit", "20000").returncode == 0
    r = run(stage, env, site + "/gone", "--pause", "0")
    assert r.returncode == 2 and json.loads(r.stdout)["pages"][0]["problem"] == "HTTP 404"
    assert run(stage, env, "page.html").returncode == 2 and run(stage, env, site, "--pause", "soon").returncode == 2
