"""The Projects page holds no list of what waits, and the Follow-ups page shows each open item."""
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import render  # noqa: E402
import render_pages  # noqa: E402


def snapshot():
    return json.loads((HERE / "fixtures" / "snapshot.realistic.json").read_text())


def item(number, status, closed=""):
    return {"id": "f%05d" % number, "status": status, "title": "title %d" % number, "due": "2026-01-%02d" % (number % 28 + 1),
            "closed": closed, "needs_you": "PICK-ONE" if status == "needs-you" else "", "result": "", "check": "", "repo": "/r/g"}


def test_the_projects_page_shows_every_project_and_nothing_that_waits():
    snap = snapshot()
    html = render.index_page(snap)
    for repo in snap["repos"]:
        assert ">%s</a></h3>" % render.e(repo["name"]) in html
    for gone in ('id="needs-you"', "need you</span>", "needs you</span>", 'class="hero"', 'class="card"', "data-keys",
                 "Money, last 30 days", "questions from plans", "fleet serve"):
        assert gone not in html, gone
    assert "plans blocked</span>" in html
    assert '<div class="panel"><details><summary>Worth a look' in html
    assert '<div class="panel"><details><summary>Slowly piling up' in html


def test_a_failed_collector_still_shows_its_banner():
    snap = snapshot()
    snap["collector_failures"] = ["collect_plans"]
    assert "Collector failed" in render.index_page(snap)


def test_follow_ups_show_every_open_item_and_the_newest_30_closed():
    snap = snapshot()
    snap["followups"] = [item(n, "open") for n in range(40)]
    snap["followups"] += [item(100 + n, "done", "2026-02-01T00:%02d" % n) for n in range(35)]
    html = render_pages.followups_page(snap)
    assert sum("title %d<" % n in html for n in range(40)) == 40
    assert [n for n in range(35) if "title %d<" % (100 + n) not in html] == [0, 1, 2, 3, 4]
    assert "The newest 30 of 35 items closed" in html


def test_an_item_that_waits_for_the_owner_links_to_today_and_has_no_answer_form():
    row = render_pages.followup_row(item(1, "needs-you"))
    assert '<a href="/">asked on Today</a>' in row and 'data-op="move"' in row and 'data-op="drop"' in row
    assert 'data-op="answer"' not in row and "PICK-ONE" not in row
