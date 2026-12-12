"""An owner accept stays settled in later reviews (fewer-lost-review-rounds s02, r-01).

`mark-done --force` past a FAILED llm-review gate writes that gate's open findings to
`_verify_state/<sid>.accepted.json` as EXACT entries, before the status writes. A later
session reads the accept files of its depends_on ancestors: a carried exact entry clears
only an exact re-report, and every carried entry is shown to the reviewer beside the line
that a new defect in the same file is a new finding.
"""
import json
import os
import subprocess
import types

import pytest

import article_block as ab
import llm_review_accept as L_accept
import llm_review_ledger as L
import mark_done as mkd
import review_size_check as rsc
import ship_state_io as ssio
from test_verify import make_plan
import verify as vfy

GATE = "gate:llm-review-high"
REVIEW = {"llm-review-high": {"kind": "argv", "argv": [
    "python3", "scripts/llm_review_gate.py", "--level", "high"]}}
NEW_DEFECT = "A new defect in the same file is a new finding: report it."
REASON = "owner accepts: threshold kept on purpose"


def _sess(sid, deps, gates=("llm-review-high",)):
    return {"id": sid, "title": f"Session {sid}", "items": [f"it-{sid}"], "model": "Sonnet",
            "prompt": "do it", "verify": {"gates": list(gates), "on_fail": "rework",
                                          "max_rework": 1},
            "dispatch": {"depends_on": deps}}


def _plan(tmp_path, review=REVIEW):
    """s01; s02 depends on s01; s03 on s02; s04 on nothing. A real git repo for the commit."""
    g = tuple(review)
    plan_dir = make_plan(tmp_path, [_sess("s01", [], g), _sess("s02", ["s01"], g),
                                    _sess("s03", ["s02"], g), _sess("s04", [], g)], gates=review)
    root = tmp_path / "proj"
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    subprocess.run(["git", "-C", str(root), "-c", "user.email=t@t", "-c", "user.name=t",
                    "commit", "-q", "--allow-empty", "-m", "base"], check=True)
    sha = subprocess.run(["git", "-C", str(root), "rev-parse", "HEAD"], check=True,
                         capture_output=True, text=True).stdout.strip()
    (root / "app.py").write_text("x = 1\n")
    return plan_dir, sha


def _f(fid, summary, *, sev="high", status="open", file="app.py", attempt=1):
    return {"kind": "finding", "fid": fid, "file": file, "line": 3, "severity": sev,
            "summary": summary, "status": status, "attempt": attempt}


def _ledger(plan_dir, rows, sid="s01", reviewer="claude"):
    p = plan_dir / "_verify_state" / f"{sid}.high.{reviewer}.findings.ndjson"
    p.parent.mkdir(parents=True, exist_ok=True)
    attempts = sorted({r["attempt"] for r in rows}) or [1]
    with open(p, "w") as fh:
        for a in attempts:
            for r in rows:
                if r["attempt"] == a:
                    fh.write(json.dumps(r) + "\n")
            fh.write(json.dumps({"kind": "surface", "attempt": a, "hashes": {"app.py": "h"}}) + "\n")


def _gate(plan_dir, status, sid="s01", **extra):
    vfy._save_state(plan_dir, sid, {"session_id": sid, "gates": [GATE],
                                    "gate_status": {GATE: status}, "outcome": "halted", **extra})


def _force(plan_dir, sha, sid="s01", status="DONE"):
    return mkd.mark_done(plan_dir, sid, sha, status=status, force=True, reason=REASON)


def _acc_file(plan_dir, sid="s01"):
    return plan_dir / "_verify_state" / f"{sid}.accepted.json"


def _entries(plan_dir, sid="s01"):
    p = _acc_file(plan_dir, sid)
    return json.loads(p.read_text())["accepted"] if p.exists() else None


def _seed(plan_dir, entries, sid="s01"):
    _acc_file(plan_dir, sid).parent.mkdir(parents=True, exist_ok=True)
    _acc_file(plan_dir, sid).write_text(json.dumps({"accepted": entries}))


def _exact(summary, file="app.py", sev="high"):
    return {"file": file, "contains": summary.lower(), "severity": sev, "reason": REASON,
            "source": "mark-done --force", "match": "exact"}


def _ctx(plan_dir, gate_key):
    return L.context(str(plan_dir), gate_key, str(plan_dir.parent.parent), ["app.py"])


def _blocks(plan_dir, gate_key, summary, sev="high"):
    fail, _, recs = L.judge(_ctx(plan_dir, gate_key),
                            [{"file": "app.py", "line": 3, "severity": sev, "summary": summary}])
    return fail, recs[0]["status"]


def _status(plan_dir, sid="s01"):
    return ab.read_all_statuses((plan_dir / "PLAN.html").read_text()).get(sid)


# ---- must FAIL before the fix and PASS after ------------------------------------------

def test_force_writes_exact_accept(tmp_path):
    plan_dir, sha = _plan(tmp_path)
    _ledger(plan_dir, [_f("f1", "Threshold 10 rejected: off-by-one in check()")])
    _gate(plan_dir, "failed")
    res = _force(plan_dir, sha)
    assert res["marked"] is True
    assert _entries(plan_dir) == [{"file": "app.py", "contains": "threshold 10 rejected: off-by-one in check()",
                                   "severity": "high", "reason": REASON,
                                   "source": "mark-done --force", "match": "exact"}]
    assert len(res["accepted_written"]) == 1 and res["not_recorded"] == []


def test_transitive_descendant_gate_renders_owner_accept(tmp_path):
    plan_dir, _ = _plan(tmp_path)
    _seed(plan_dir, [_exact("Threshold 10 rejected")])
    section = _ctx(plan_dir, "s03.high.claude").section
    assert "threshold 10 rejected" in section
    assert NEW_DEFECT in section


def test_force_records_medium_finding_that_blocked_its_gate(tmp_path):
    plan_dir, sha = _plan(tmp_path)
    _ledger(plan_dir, [_f("f1", "Open medium gap", sev="medium"),
                       _f("f2", "Noted medium gap", sev="medium", status="noted")])
    _gate(plan_dir, "failed")
    _force(plan_dir, sha)
    assert [e["contains"] for e in _entries(plan_dir)] == ["open medium gap"]


def test_force_records_unverifiable_prior(tmp_path):
    plan_dir, sha = _plan(tmp_path)
    _ledger(plan_dir, [_f("f1", "Unseen prior", status="unverifiable")])
    _gate(plan_dir, "failed")
    _force(plan_dir, sha)
    assert [e["contains"] for e in _entries(plan_dir)] == ["unseen prior"]


def test_force_accept_write_failure_is_retryable(tmp_path, monkeypatch):
    plan_dir, sha = _plan(tmp_path)
    hand = {"file": "app.py", "contains": "Hand phrase", "reason": "owner by hand"}
    _seed(plan_dir, [hand])
    _ledger(plan_dir, [_f("f1", "Real open finding")])
    _gate(plan_dir, "failed")
    before = _status(plan_dir)
    real = ssio.durable_write_json

    def boom(path, obj):
        if str(path).endswith(".accepted.json"):
            raise OSError("disk full")
        return real(path, obj)
    monkeypatch.setattr(ssio, "durable_write_json", boom)
    with pytest.raises(OSError):
        _force(plan_dir, sha)
    assert _status(plan_dir) == before
    monkeypatch.setattr(ssio, "durable_write_json", real)
    _force(plan_dir, sha)
    got = _entries(plan_dir)
    assert got[0] == hand and len(got) == 2 and got[1]["match"] == "exact"


def test_exact_carry_clears_exact_rereport(tmp_path):
    plan_dir, _ = _plan(tmp_path)
    _seed(plan_dir, [_exact("Threshold 10 rejected")])
    assert _blocks(plan_dir, "s02.high.claude", "Threshold 10 rejected") == (False, "accepted")


def test_accept_section_cap_names_hidden_entries(tmp_path):
    plan_dir, _ = _plan(tmp_path)
    phrases = [f"entry {i:02d} " + "long words " * 80 for i in range(60)]
    _seed(plan_dir, [_exact(p) for p in phrases])
    section = _ctx(plan_dir, "s02.high.claude").section
    rows = [ln for ln in section.splitlines() if ln.lstrip().startswith("- app.py")]
    assert 0 < len(rows) < 60
    for row in rows:   # no row is cut: each carries a whole phrase and its reason
        assert any(f"phrase={p.lower().strip()} " in row for p in phrases) and row.endswith(REASON)
    hidden = 60 - len(rows)
    line = f"{hidden} more accepted entries are not shown; they still clear only exact matches"
    assert line in section
    assert section.index(line) > section.index(rows[-1])
    assert _blocks(plan_dir, "s02.high.claude", phrases[59]) == (False, "accepted")


@pytest.mark.parametrize("case", ["parked", "never_run"])
def test_force_past_parked_or_never_run_gate_writes_no_accept(tmp_path, case):
    plan_dir, sha = _plan(tmp_path)
    _ledger(plan_dir, [_f("f1", "Old open finding")])
    if case == "parked":
        _gate(plan_dir, "awaits_review", on_box_review={"gate": GATE})
    else:
        _gate(plan_dir, "pending")
    res = _force(plan_dir, sha)
    assert res["marked"] is True and res["forced_past"]
    assert _entries(plan_dir) is None
    assert res.get("accepted_written", []) == []


def test_force_adds_exact_entry_alongside_existing_phrase(tmp_path):
    plan_dir, sha = _plan(tmp_path)
    hand = {"file": "app.py", "contains": "threshold 10 rejected", "severity": "high",
            "reason": "owner by hand"}
    _seed(plan_dir, [hand])
    _ledger(plan_dir, [_f("f1", "Threshold 10 rejected")])
    _gate(plan_dir, "failed")
    _force(plan_dir, sha)
    got = _entries(plan_dir)
    assert got[0] == hand
    assert len(got) == 2 and got[1]["match"] == "exact" and got[1]["contains"] == "threshold 10 rejected"


def test_long_exact_entries_render_distinct(tmp_path):
    plan_dir, _ = _plan(tmp_path)
    stem = "x" * 200
    _seed(plan_dir, [_exact(stem + " first tail"), _exact(stem + " second tail")])
    section = _ctx(plan_dir, "s02.high.claude").section
    rows = [ln for ln in section.splitlines() if ln.lstrip().startswith("- app.py")]
    assert len(rows) == 2 and rows[0] != rows[1]
    assert "first tail" in rows[0] and "second tail" in rows[1]


# ---- adversarial review r1: a missing field never widens an accept ------------------

@pytest.mark.parametrize("field,value", [("severity", ""), ("severity", None), ("summary", None),
                                         ("summary", "   "), ("file", None)])
def test_force_lists_finding_with_missing_field_as_not_recorded(tmp_path, field, value):
    plan_dir, sha = _plan(tmp_path)
    row = _f("f1", "SQL injection in q()")
    row[field] = value
    _ledger(plan_dir, [row])
    _gate(plan_dir, "failed")
    res = _force(plan_dir, sha)
    assert res["accepted_written"] == [] and [m["fid"] for m in res["not_recorded"]] == ["f1"]
    assert _entries(plan_dir) is None


@pytest.mark.parametrize("field,value", [("severity", ""), ("severity", None), ("contains", None),
                                         ("reason", None), ("file", None)])
def test_exact_entry_with_missing_field_is_dropped(tmp_path, field, value):
    plan_dir, _ = _plan(tmp_path)
    entry = _exact("SQL injection in q()")
    entry[field] = value
    _seed(plan_dir, [entry])
    assert L.load_accepted(str(plan_dir), "s01.high.claude") == []
    assert _blocks(plan_dir, "s02.high.claude", "SQL injection in q()", sev="critical") == (True, "open")


def test_null_phrase_entry_does_not_clear_summaryless_finding(tmp_path):
    plan_dir, _ = _plan(tmp_path)
    _seed(plan_dir, [{"file": "app.py", "contains": None, "severity": "high", "reason": "x"}])
    assert L.load_accepted(str(plan_dir), "s01.high.claude") == []
    assert L.accepted_match([{"file": "app.py", "contains": "none", "severity": "high",
                              "match": "phrase"}], "app.py", None, "high") is None


def test_force_records_every_failed_review_gate(tmp_path):
    review = {**REVIEW, "llm-review-codex": {"kind": "argv", "argv": [
        "python3", "scripts/llm_review_gate.py", "--level", "high", "--reviewer", "codex"]}}
    plan_dir, sha = _plan(tmp_path, review)
    _ledger(plan_dir, [_f("c1", "claude finding")])
    _ledger(plan_dir, [_f("x1", "codex finding")], reviewer="codex")
    gates = [GATE, "gate:llm-review-codex"]
    vfy._save_state(plan_dir, "s01", {"session_id": "s01", "gates": gates,
                                      "gate_status": dict.fromkeys(gates, "failed"), "outcome": "halted"})
    res = _force(plan_dir, sha)
    assert sorted(e["contains"] for e in res["accepted_written"]) == ["claude finding", "codex finding"]


# ---- controls: PASS before and after ----------------------------------------------------

def test_force_wontfix_writes_no_accept(tmp_path):
    plan_dir, sha = _plan(tmp_path)
    _ledger(plan_dir, [_f("f1", "Open finding")])
    _gate(plan_dir, "failed")
    res = _force(plan_dir, sha, status="WONTFIX")
    assert res["marked"] is True and _entries(plan_dir) is None


def test_force_past_non_review_gate_writes_no_accept(tmp_path):
    plan_dir, sha = _plan(tmp_path)
    _ledger(plan_dir, [_f("f1", "Open finding")])
    _gate(plan_dir, "passed")
    ab.apply_mutation(plan_dir / "PLAN.html", "s01", status="AWAITS_REVIEW", note=None)
    res = _force(plan_dir, sha)
    assert res["marked"] is True and any("AWAITS_REVIEW" in x for x in res["forced_past"])
    assert _entries(plan_dir) is None


def test_carried_accept_does_not_clear_other_finding_in_same_file(tmp_path):
    plan_dir, _ = _plan(tmp_path)
    _seed(plan_dir, [_exact("Threshold 10 rejected")])
    assert _blocks(plan_dir, "s02.high.claude", "Cache key ignores the user id") == (True, "open")


@pytest.mark.parametrize("summary", ["Threshold 20 rejected", "Threshold 10 rejected and logged"])
def test_carried_force_accept_does_not_clear_distinct_finding(tmp_path, summary):
    plan_dir, _ = _plan(tmp_path)
    _seed(plan_dir, [_exact("Threshold 10 rejected")])
    assert _blocks(plan_dir, "s02.high.claude", summary) == (True, "open")


def test_hand_written_entry_survives_forced_write(tmp_path):
    plan_dir, sha = _plan(tmp_path)
    hand = {"file": "./app.py", "contains": "Some Phrase!", "reason": "by hand", "note": "kept"}
    _seed(plan_dir, [hand])
    _ledger(plan_dir, [_f("f1", "Other open finding")])
    _gate(plan_dir, "failed")
    _force(plan_dir, sha)
    assert _entries(plan_dir)[0] == hand


def test_force_without_ledger_writes_nothing(tmp_path):
    plan_dir, sha = _plan(tmp_path)
    _gate(plan_dir, "failed")
    res = _force(plan_dir, sha)
    assert res["marked"] is True and not _acc_file(plan_dir).exists()


def test_non_descendant_does_not_read_ancestor_accepts_but_land_does(tmp_path):
    plan_dir, _ = _plan(tmp_path)
    _seed(plan_dir, [{"file": "app.py", "contains": "threshold", "reason": "by hand"}])
    assert L.load_accepted(str(plan_dir), "s04.high.claude") == []
    assert _blocks(plan_dir, "s04.high.claude", "Threshold 10 rejected") == (True, "open")
    assert len(L.load_accepted(str(plan_dir), "land.high.claude")) == 1
    assert _blocks(plan_dir, "land.high.claude", "Threshold 10 rejected") == (False, "accepted")


def test_run_cmd_logs_accepted_written_count(tmp_path, capsys):
    plan_dir, sha = _plan(tmp_path)
    _ledger(plan_dir, [_f("f1", "Real open finding"), _f("f2", "No file", file="")])
    _gate(plan_dir, "failed")
    mkd.run_cmd(plan_dir, types.SimpleNamespace(session="s01", commit=sha, note=None, status="DONE",
                                                force=True, reason=REASON))
    out = json.loads(capsys.readouterr().out)
    assert len(out["accepted_written"]) == 1 and len(out["not_recorded"]) == 1
    events = [json.loads(x) for x in (plan_dir / "run.ndjson").read_text().splitlines()]
    assert [e.get("accepted_written") for e in events if e.get("event") == "mark_done"] == [1]


# ---- adversarial review r2: checks run on the normalized path and the real script -------

def test_dot_slash_file_entry_never_clears_fileless_finding(tmp_path):
    plan_dir, _ = _plan(tmp_path)
    _seed(plan_dir, [_exact("SQL injection in q()", file="./")])
    assert L.load_accepted(str(plan_dir), "s02.high.claude") == []
    assert L.accepted_match([{"file": "", "contains": "sql injection in q()", "severity": "high",
                              "match": "exact"}], None, "SQL injection in q()", "high") is None
    fail, _, recs = L.judge(_ctx(plan_dir, "s02.high.claude"),
                            [{"file": None, "line": 3, "severity": "high", "summary": "SQL injection in q()"}])
    assert recs[0]["status"] != "accepted"


def test_force_lists_dot_slash_file_finding_as_not_recorded(tmp_path):
    plan_dir, sha = _plan(tmp_path)
    _ledger(plan_dir, [_f("f1", "SQL injection in q()", file="./")])
    _gate(plan_dir, "failed")
    res = _force(plan_dir, sha)
    assert res["accepted_written"] == [] and [m["fid"] for m in res["not_recorded"]] == ["f1"]
    assert _entries(plan_dir) is None


def test_force_past_gate_that_only_names_review_script_writes_no_accept(tmp_path):
    review = {"llm-review-high": {"kind": "argv", "argv": [
        "python3", "-m", "py_compile", "scripts/llm_review_gate.py", "--level", "high"]}}
    plan_dir, sha = _plan(tmp_path, review)
    _ledger(plan_dir, [_f("f1", "Old open finding")])
    _gate(plan_dir, "failed")
    res = _force(plan_dir, sha)
    assert res["marked"] is True and res["accepted_written"] == []
    assert _entries(plan_dir) is None


def test_force_past_a_shell_wrapped_canary_gate_writes_the_accept(tmp_path):
    canary = {"llm-review-high-canary": {"kind": "argv", "argv": [
        "/bin/sh", "-c", 'exec python3 "scripts/llm_review_gate.py" --level high --require-repro']}}
    plan_dir, sha = _plan(tmp_path, canary)
    _ledger(plan_dir, [_f("aaa", "threshold 10 rejected")])
    vfy._save_state(plan_dir, "s01", {"session_id": "s01", "gates": ["gate:llm-review-high-canary"],
                                      "gate_status": {"gate:llm-review-high-canary": "failed"},
                                      "outcome": "halted"})
    _force(plan_dir, sha)
    assert [e["contains"] for e in _entries(plan_dir)] == ["threshold 10 rejected"]
    assert _blocks(plan_dir, "s02.high.claude", "threshold 10 rejected") == (False, "accepted")


@pytest.mark.parametrize("bad", [["high"], None, 3])
def test_an_accept_with_a_non_text_severity_clears_nothing(tmp_path, bad):
    plan_dir, _ = _plan(tmp_path)
    _seed(plan_dir, [{"file": "app.py", "contains": "threshold", "severity": bad, "reason": REASON}])
    assert _blocks(plan_dir, "s01.high.claude", "threshold 10 rejected", "critical") == (True, "open")


@pytest.mark.parametrize("early, blocks", [(True, True), (False, False)])
def test_ancestor_accept_written_before_its_closeout_is_not_carried(tmp_path, early, blocks):
    plan_dir, _ = _plan(tmp_path)
    _seed(plan_dir, [_exact("Threshold 10 rejected")])
    closeout = plan_dir / "_closeouts" / "s01.json"
    closeout.parent.mkdir(exist_ok=True)
    closeout.write_text("{}")
    written = closeout.stat().st_mtime + (-60 if early else 60)
    os.utime(_acc_file(plan_dir), (written, written))
    assert _blocks(plan_dir, "s02.high.claude", "Threshold 10 rejected")[0] is blocks
    note = L.accept_note(plan_dir, "s02.high.claude", [])
    assert ("NOT carried" in note) is early


def test_ancestor_size_waiver_is_not_carried(tmp_path):
    plan_dir, _ = _plan(tmp_path)
    _seed(plan_dir, [{"size": True, "reason": "owner: s01 is big"}])
    assert rsc.size_acceptance(plan_dir, "s01") == "owner: s01 is big"
    assert rsc.size_acceptance(plan_dir, "s02") is None
    assert rsc.size_acceptance(plan_dir, "land") == "owner: s01 is big"


@pytest.mark.parametrize("forced", ["Retry has no limit", "Threshold 10 rejected"])
def test_forced_write_does_not_carry_rows_written_before_the_closeout(tmp_path, forced):
    plan_dir, _ = _plan(tmp_path)
    _seed(plan_dir, [_exact("Threshold 10 rejected")])
    closeout = plan_dir / "_closeouts" / "s01.json"
    closeout.parent.mkdir(exist_ok=True)
    closeout.write_text("{}")
    early = closeout.stat().st_mtime - 60
    os.utime(_acc_file(plan_dir), (early, early))
    L_accept.merge_accepts(plan_dir, "s01", [_exact(forced)])
    assert _blocks(plan_dir, "s02.high.claude", forced)[0] is False
    old_row = _blocks(plan_dir, "s02.high.claude", "Threshold 10 rejected")[0]
    assert old_row is (forced != "Threshold 10 rejected")
