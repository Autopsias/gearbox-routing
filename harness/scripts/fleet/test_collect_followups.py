"""collect_followups.py: ledger rows reach the snapshot, the alerts and the page."""
import sys
from datetime import datetime
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))

import followup  # noqa: E402
import render as R  # noqa: E402
import render_pages as P  # noqa: E402
import snapshot  # noqa: E402

AT = datetime(2026, 12, 8, 9, 0)


@pytest.fixture
def ledger(tmp_path, monkeypatch):
    monkeypatch.setenv("FLEET_HOLDS", str(tmp_path / "holds.ndjson"))
    monkeypatch.setattr(snapshot, "PREVIOUS_PATH", tmp_path / "no-previous.json")
    monkeypatch.setattr(followup, "LEDGER", tmp_path / "ledger.json")

    def book(**kw):
        base = {"id": kw.get("id", "aaa111"), "title": "re-count", "due": "2026-12-01", "check": "run x",
                "repo": "/r/your-private-harness", "who": "agent", "status": "open", "source": "", "created": "",
                "result": "", "needs_you": "", "closed": ""}
        with followup.locked() as items:
            items.append({**base, **kw})
    return book


def test_waiting_items_are_act_alerts_and_missed_runs_are_warn(ledger):
    ledger(id="need01", due="2026-12-05", status="needs-you", result="3 of 5 passed.",
           needs_you="A1 keep; A2 drop", closed="2026-12-07T09:00")
    ledger(id="late01", due="2026-12-01")
    ledger(id="soon01", due="2026-12-20")
    ledger(id="done01", status="done", closed="2026-10-01T09:00")
    followup.LEDGER.with_name("last-run").write_text("2026-12-08T08:00")  # the runner ran today
    import collect_followups as cf
    part = cf.collect({}, at=AT)
    assert [i["id"] for i in part["followups"]] == ["late01", "need01", "soon01"]  # old done row is gone
    sev = {a["text"].split()[1]: a["severity"] for a in part["alerts"]}
    assert sev == {"need01": "act", "late01": "warn"}
    assert all(a["repo"] == "your-private-harness" for a in part["alerts"])


def test_late_items_and_an_old_runner_finish_raise_one_act_alert_naming_the_login(ledger):
    import collect_followups as cf
    ledger(id="late01", due="2026-12-01")
    ledger(id="late02", due="2026-12-02")
    runner = [a for a in cf.collect({}, at=AT)["alerts"] if "runner" in a["text"]]
    assert len(runner) == 1 and runner[0]["severity"] == "act" and "login" in runner[0]["text"]
    assert "2 checks are late" in runner[0]["text"] and "claude auth login" in runner[0]["fix_command"]
    followup.LEDGER.with_name("last-run").write_text("2026-12-08T08:00")  # what notify writes
    assert not [a for a in cf.collect({}, at=AT)["alerts"] if "runner" in a["text"]]


def test_the_schema_takes_the_collector_output_and_the_page_lists_it(ledger, tmp_path):
    ledger(id="need01", status="needs-you", result="A1 <b>x</b>", needs_you="Pick one", closed="2026-12-07T09:00")
    snap = snapshot.build({"repos": []}, collectors=("collect_followups",))
    assert snap["collector_failures"] == [] and snap["followups"][0]["id"] == "need01"
    html = P.followups_page(snap)
    assert "asked on Today" in html and "Waiting on you" not in html and "Pick one" not in html
    assert "A1 &lt;b&gt;x&lt;/b&gt;" in html  # escaped, never raw
    assert 'href="/followups" aria-current="page"' in html


def test_an_old_snapshot_without_followups_still_renders():
    snap = R.load(HERE / "fixtures" / "snapshot.realistic.json")
    del snap["followups"]  # the snapshot on disk before the first post-deploy run
    assert "Every check booked for a later day" in P.followups_page(snap)


def test_the_page_names_only_the_routines_that_this_computer_has(ledger, monkeypatch):
    ledger(id="one001")
    snap = snapshot.build({"repos": []}, collectors=("collect_followups",))
    monkeypatch.setattr(P.followup_view.schedule, "installed", lambda job: False)
    new = P.followups_page(snap)
    assert "Always-on" not in new and "+ 0 jobs" in new and "No daily runner ran yet" in new
    monkeypatch.setattr(P.followup_view.schedule, "installed", lambda job: job == "disk-snapshot")
    followup.LEDGER.with_name("last-run").write_text("2026-12-08T08:00")
    full = P.followups_page(snap)
    assert "Disk snapshot" in full and "Follow-up runner" in full and "Fleet snapshot" not in full
    assert "+ 2 jobs" in full and "automatically at 09:07" in full
