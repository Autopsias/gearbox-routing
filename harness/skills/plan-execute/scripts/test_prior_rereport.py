"""A re-reported finding is judged on its latest wording (fewer-lost-review-rounds s02b, r-02).

When a reviewer re-reports a prior by its prior_id, the accept match uses the words and
severity it reports NOW, with the prior's file. The round's record keeps the prior's
summary and stores the current wording in reported_summary. A different defect reported
under an old id gets its own id and stays blocking until it is fixed itself. Every record
an accept cleared names the accept file and the entry's source (accept_origin).
"""
import json
import subprocess

import pytest

import codex_review_backend as cb
import llm_review_ledger as L
import mark_done as mkd
import verify as vfy
from test_verify import make_plan

GATE = "gate:llm-review-high"
REVIEW = {"llm-review-high": {"kind": "argv", "argv": [
    "python3", "scripts/llm_review_gate.py", "--level", "high"]}}
REASON = "owner: kept on purpose"
T10, T20 = "Threshold 10 rejected", "Threshold 20 rejected"
QUEUE, RETRY = "Queue is never flushed", "Retry writes duplicate records"


def _sess(sid, deps):
    return {"id": sid, "title": f"Session {sid}", "items": [f"it-{sid}"], "model": "Sonnet",
            "prompt": "do it", "verify": {"gates": ["llm-review-high"], "on_fail": "rework",
                                          "max_rework": 1},
            "dispatch": {"depends_on": deps}}


@pytest.fixture
def plan(tmp_path):
    """s01, s02 on nothing; s03 on s01 and s02. Returns (plan_dir, cwd, commit sha)."""
    plan_dir = make_plan(tmp_path, [_sess("s01", []), _sess("s02", []), _sess("s03", ["s01", "s02"])],
                         gates=REVIEW)
    cwd = tmp_path / "proj"
    subprocess.run(["git", "init", "-q", str(cwd)], check=True)
    subprocess.run(["git", "-C", str(cwd), "-c", "user.email=t@t", "-c", "user.name=t",
                    "commit", "-q", "--allow-empty", "-m", "base"], check=True)
    sha = subprocess.run(["git", "-C", str(cwd), "rev-parse", "HEAD"], check=True,
                         capture_output=True, text=True).stdout.strip()
    (cwd / "app.py").write_text("x = 0\n")
    return plan_dir, cwd, sha


def _accept(plan_dir, sid, entries):
    p = plan_dir / "_verify_state" / f"{sid}.accepted.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({"accepted": entries}))


def _exact(summary, sev="high"):
    return {"file": "app.py", "contains": summary.lower(), "severity": sev, "reason": REASON,
            "source": "mark-done --force", "match": "exact"}


def _ctx(plan_dir, cwd, sid="s02"):
    return L.context(str(plan_dir), f"{sid}.high.claude", str(cwd), ["app.py"])


def _round(plan_dir, cwd, parsed, sid="s02", change=True):
    """One review round: change the file (a fix delta), judge, record."""
    if change:
        n = int((cwd / "app.py").read_text().split("=")[1]) + 1
        (cwd / "app.py").write_text(f"x = {n}\n")
    ctx = _ctx(plan_dir, cwd, sid)
    fail, _, recs = L.judge(ctx, parsed)
    L.record(ctx, recs)
    return fail, recs


def _new(summary, sev="high"):
    return {"file": "app.py", "line": 3, "severity": sev, "summary": summary}


def _re(pid, summary, sev="high", prior="open", **kw):
    return {"prior_id": pid, "prior": prior, "file": "app.py", "line": 3, "severity": sev,
            "summary": summary, **kw}


def _latest(plan_dir, fid, sid="s02"):
    return L.latest_by_id(L.load(str(plan_dir), f"{sid}.high.claude"))[fid]


def _first_round(plan_dir, cwd, kind, summary=T10):
    """Round 1: an ACCEPTED prior (exact accept present) or an OPEN prior (accept added after)."""
    if kind == "accepted":
        _accept(plan_dir, "s02", [_exact(summary)])
    fail, recs = _round(plan_dir, cwd, [_new(summary)])
    assert recs[0]["status"] == ("accepted" if kind == "accepted" else "open")
    if kind == "open":
        _accept(plan_dir, "s02", [_exact(summary)])
    return recs[0]["fid"]


# ---- must FAIL before the fix and PASS after ------------------------------------------

@pytest.mark.parametrize("kind", ["open", "accepted"])
def test_escalated_prior_still_blocks(plan, kind):
    plan_dir, cwd, _ = plan
    fid = _first_round(plan_dir, cwd, kind)
    fail, recs = _round(plan_dir, cwd, [_re(fid, T10, sev="critical", relation="same")])
    assert fail is True
    fail, _ = _round(plan_dir, cwd, [])
    assert fail is True
    last = _latest(plan_dir, fid)
    assert (last["status"], last["reported_severity"]) == ("open", "critical")
    (cwd / "app.py").write_text("x = 50\n")
    assert "[critical]" in _ctx(plan_dir, cwd).section   # the next prompt shows the escalation
    # a later re-rating back to high cannot reach the old high waiver: the escalation sticks
    fail, recs = _round(plan_dir, cwd, [_re(fid, T10, relation="same")])
    assert fail is True and [r["status"] for r in recs] == ["open"]


@pytest.mark.parametrize("kind", ["open", "accepted"])
def test_distinct_rereport_by_prior_id_never_clears(plan, kind):
    plan_dir, cwd, _ = plan
    fid = _first_round(plan_dir, cwd, kind)
    fail, recs = _round(plan_dir, cwd, [_re(fid, T20)])
    assert fail is True
    fail, recs = _round(plan_dir, cwd, [])
    assert fail is True
    opens = [r for r in recs if r["status"] == "open"]
    assert [r.get("reported_summary") for r in opens] == [T20]


def test_unchanged_tree_uses_latest_wording(plan):
    plan_dir, cwd, _ = plan
    fail, recs = _round(plan_dir, cwd, [_new(T10)])
    fid = recs[0]["fid"]
    _round(plan_dir, cwd, [_re(fid, T20, relation="same")])
    _accept(plan_dir, "s02", [_exact(T10)])
    ctx = _ctx(plan_dir, cwd)                      # no file changed since round 2
    focus, _, _, note = L.narrow_to_delta(ctx, ["app.py"], ())
    assert focus == set() and note.startswith("llm-review: FAILED")
    assert [p["fid"] for p in ctx.blocking] == [fid]


def test_unchanged_tree_exact_rereport_records_accept_origin(plan):
    plan_dir, cwd, _ = plan
    fail, recs = _round(plan_dir, cwd, [_new(T10)])
    fid = recs[0]["fid"]
    _round(plan_dir, cwd, [_re(fid, T10, relation="same")])
    _accept(plan_dir, "s02", [_exact(T10)])
    ctx = _ctx(plan_dir, cwd)
    focus, _, _, note = L.narrow_to_delta(ctx, ["app.py"], ())
    assert focus == set() and note.startswith("llm-review: PASSED")
    assert [c["accept_origin"] for c in ctx.cleared] == [
        {"file": "s02.accepted.json", "source": "mark-done --force"}]


def test_force_writes_latest_wording(plan):
    plan_dir, cwd, sha = plan
    fail, recs = _round(plan_dir, cwd, [_new(T10)])
    _round(plan_dir, cwd, [_re(recs[0]["fid"], T20, relation="same")])
    vfy._save_state(plan_dir, "s02", {"session_id": "s02", "gates": [GATE],
                                      "gate_status": {GATE: "failed"}, "outcome": "halted"})
    mkd.mark_done(plan_dir, "s02", sha, force=True, reason=REASON)
    got = json.loads((plan_dir / "_verify_state" / "s02.accepted.json").read_text())["accepted"]
    assert [e["contains"] for e in got] == ["threshold 20 rejected"]


def test_accepted_residual_reaccepted_after_distinct_fix(plan):
    plan_dir, cwd, _ = plan
    fid = _first_round(plan_dir, cwd, "accepted")
    fail, recs = _round(plan_dir, cwd, [_re(fid, T20)])
    assert fail is True
    split = [r["fid"] for r in recs if r["status"] == "open"]
    assert len(split) == 1 and split[0] != fid
    fail, recs = _round(plan_dir, cwd, [_re(split[0], T20, prior="fixed"), _new(T10)])
    assert fail is False
    assert [r["status"] for r in recs if r.get("summary") == T10] == ["accepted"]


def test_prior_section_shows_latest_wording(plan):
    plan_dir, cwd, _ = plan
    fail, recs = _round(plan_dir, cwd, [_new(T10)])
    _round(plan_dir, cwd, [_re(recs[0]["fid"], T20, relation="same")])
    (cwd / "app.py").write_text("x = 99\n")
    section = _ctx(plan_dir, cwd).section
    assert T20 in section and T10 not in section
    assert '"evidence"' in section and '"relation"' in section


def test_accepted_record_names_its_entry(plan):
    plan_dir, cwd, _ = plan
    _accept(plan_dir, "s01", [_exact("Alpha leaks the token")])
    _accept(plan_dir, "s02", [_exact("Beta leaks the token")])
    _accept(plan_dir, "s03", [{"file": "app.py", "contains": "gamma", "reason": "by hand"}])
    fail, recs = _round(plan_dir, cwd, [_new("Alpha leaks the token"), _new("Beta leaks the token"),
                                        _new("Gamma leaks the token")], sid="s03")
    assert fail is False
    assert {r["summary"]: r["accept_origin"] for r in recs} == {
        "Alpha leaks the token": {"file": "s01.accepted.json", "source": "mark-done --force"},
        "Beta leaks the token": {"file": "s02.accepted.json", "source": "mark-done --force"},
        "Gamma leaks the token": {"file": "s03.accepted.json", "source": "hand-written"}}


def test_reworded_same_defect_clears_after_one_fix(plan):
    plan_dir, cwd, _ = plan
    fail, recs = _round(plan_dir, cwd, [_new(QUEUE)])
    fid = recs[0]["fid"]
    fail, recs = _round(plan_dir, cwd, [_re(fid, "The queue is not flushed", relation="same")])
    assert fail is True
    assert [(r["fid"], r.get("reported_summary")) for r in recs] == [(fid, "The queue is not flushed")]
    fail, _ = _round(plan_dir, cwd, [_re(fid, "The queue is not flushed", prior="fixed")])
    assert fail is False


@pytest.mark.parametrize("fixed", ["retry", "queue"])
def test_distinct_defect_under_accepted_prior_id_stays_separate(plan, fixed):
    plan_dir, cwd, _ = plan
    fid = _first_round(plan_dir, cwd, "accepted", QUEUE)
    fail, recs = _round(plan_dir, cwd, [_re(fid, QUEUE, relation="same"), _re(fid, RETRY)])
    rows = {r["summary"]: r for r in recs}
    assert set(rows) == {QUEUE, RETRY} and rows[QUEUE]["fid"] != rows[RETRY]["fid"]
    assert (rows[QUEUE]["status"], rows[RETRY]["status"], fail) == ("accepted", "open", True)
    pid = rows[RETRY]["fid"] if fixed == "retry" else fid
    fail, _ = _round(plan_dir, cwd, [_re(pid, "", prior="fixed")])
    assert fail is (fixed == "queue")   # the queue finding alone is accepted; the retry one blocks


@pytest.mark.parametrize("fixed", ["retry", "queue"])
def test_distinct_defect_under_open_prior_id_stays_separate(plan, fixed):
    plan_dir, cwd, _ = plan
    fid = _first_round(plan_dir, cwd, "open", QUEUE)
    fail, recs = _round(plan_dir, cwd, [_re(fid, QUEUE, sev="critical", relation="same"), _re(fid, RETRY)])
    rows = {r.get("reported_summary") or r["summary"]: r for r in recs}
    assert (rows[QUEUE]["status"], rows[RETRY]["status"], fail) == ("open", "open", True)
    assert rows[QUEUE]["fid"] == fid != rows[RETRY]["fid"]
    pid = rows[RETRY]["fid"] if fixed == "retry" else fid
    fail, _ = _round(plan_dir, cwd, [_re(pid, "", prior="fixed")])
    assert fail is True


def test_force_after_escalation_clears(plan):
    plan_dir, cwd, sha = plan
    fail, recs = _round(plan_dir, cwd, [_new(T10)])
    fid = recs[0]["fid"]
    _round(plan_dir, cwd, [_re(fid, T10, sev="critical", relation="same")])
    vfy._save_state(plan_dir, "s02", {"session_id": "s02", "gates": [GATE],
                                      "gate_status": {GATE: "failed"}, "outcome": "halted"})
    mkd.mark_done(plan_dir, "s02", sha, force=True, reason=REASON)
    got = json.loads((plan_dir / "_verify_state" / "s02.accepted.json").read_text())["accepted"]
    assert [(e["contains"], e["severity"]) for e in got] == [("threshold 10 rejected", "critical")]
    fail, _ = _round(plan_dir, cwd, [_re(fid, T10, sev="critical", relation="same")])
    assert fail is False


def test_different_relation_same_words_takes_no_waiver(plan):
    plan_dir, cwd, _ = plan
    fid = _first_round(plan_dir, cwd, "accepted")
    fail, recs = _round(plan_dir, cwd, [_re(fid, T10, relation="different")])
    assert fail is True
    assert [(r["status"], r["fid"] != fid) for r in recs] == [("open", True)]


def test_split_rereported_under_original_id_keeps_one_row(plan):
    plan_dir, cwd, _ = plan
    fail, recs = _round(plan_dir, cwd, [_new(QUEUE)])
    fid = recs[0]["fid"]
    fail, recs = _round(plan_dir, cwd, [_re(fid, RETRY)])
    sid = next(r["fid"] for r in recs if r["fid"] != fid)
    fail, recs = _round(plan_dir, cwd, [_re(fid, RETRY, sev="critical")])
    assert [r.get("reported_severity") for r in recs if r["fid"] == sid] == ["critical"]
    _round(plan_dir, cwd, [])
    assert _latest(plan_dir, sid)["reported_severity"] == "critical"


def test_reraised_secret_wording_with_evidence_field_halts(plan):
    import auto_policy_accept as apa
    plan_dir, cwd, _ = plan
    rule = "1. wrong counts"
    ctx = L.context(str(plan_dir), "s02.medium.claude", str(cwd), ["app.py"], rule=rule)
    fail, _, recs = L.judge(ctx, [{**_new("Row count off by one", "medium"), "rule": "1"}], rule_on=True)
    L.record(ctx, recs)
    fid = recs[0]["fid"]
    (cwd / "app.py").write_text("x = 7\n")
    ctx = L.context(str(plan_dir), "s02.medium.claude", str(cwd), ["app.py"], rule=rule)
    _, _, recs = L.judge(ctx, [_re(fid, "The miscounted row writes the API key into the log", sev="medium",
                                   relation="same", rule="1", evidence="see line 1")], rule_on=True)
    L.record(ctx, recs)
    hist = [r for r in L.load(str(plan_dir), "s02.medium.claude") if r.get("fid") == fid]
    why, _ = apa._accept_one(fid, hist, {1: "wrong counts"}, set())
    assert why and "security" in why


# ---- rework 2: a split row never takes its parent's waiver; one open row per id ------------

PHRASE = {"file": "app.py", "contains": "queue", "reason": REASON}   # hand-written, any severity


def _split_round(plan_dir, cwd, entry):
    """Round 1: QUEUE accepted by `entry`. Round 2: a re-report under its id, in the same words,
    that the reviewer calls a different defect. -> (parent fid, split fid)."""
    _accept(plan_dir, "s02", [entry])
    fail, recs = _round(plan_dir, cwd, [_new(QUEUE)])
    fid = recs[0]["fid"]
    assert recs[0]["status"] == "accepted"
    fail, recs = _round(plan_dir, cwd, [_re(fid, QUEUE, relation="different")])
    assert fail is True
    return fid, next(r["fid"] for r in recs if r["fid"] != fid)


@pytest.mark.parametrize("entry", ["exact", "phrase"])
def test_split_row_never_takes_parent_waiver_unchanged_tree(plan, entry):
    plan_dir, cwd, _ = plan
    _, sid = _split_round(plan_dir, cwd, _exact(QUEUE) if entry == "exact" else PHRASE)
    ctx = _ctx(plan_dir, cwd)                      # no file changed since round 2
    _, _, _, note = L.narrow_to_delta(ctx, ["app.py"], ())
    assert note.startswith("llm-review: FAILED") and [p["fid"] for p in ctx.blocking] == [sid]


@pytest.mark.parametrize("entry", ["exact", "phrase"])
@pytest.mark.parametrize("third", ["omitted", "fix_original", "own_id", "own_id_critical"])
def test_split_row_never_takes_parent_waiver(plan, entry, third):
    plan_dir, cwd, _ = plan
    fid, sid = _split_round(plan_dir, cwd, _exact(QUEUE) if entry == "exact" else PHRASE)
    parsed = {"omitted": [], "fix_original": [_re(fid, QUEUE, prior="fixed")],
              "own_id": [_re(sid, QUEUE, relation="same")],
              "own_id_critical": [_re(sid, QUEUE, sev="critical", relation="same")]}[third]
    fail, _ = _round(plan_dir, cwd, parsed)
    assert fail is True and _latest(plan_dir, sid)["status"] == "open"


def test_split_row_ignores_parent_phrase_entry(plan):
    plan_dir, cwd, _ = plan
    _accept(plan_dir, "s02", [PHRASE])
    fail, recs = _round(plan_dir, cwd, [_new(QUEUE)])
    fail, recs = _round(plan_dir, cwd, [_re(recs[0]["fid"], "Queue drops the last batch")])
    assert fail is True and [r["status"] for r in recs if r.get("reported_summary")] == ["open"]


@pytest.mark.parametrize("order", ["critical_first", "high_first"])
def test_one_open_row_per_id_keeps_highest_severity(plan, order):
    plan_dir, cwd, _ = plan
    fail, recs = _round(plan_dir, cwd, [_new(T10)])
    fid = recs[0]["fid"]
    reps = [_re(fid, T10, sev="critical", relation="same"), _re(fid, T10, relation="same")]
    fail, recs = _round(plan_dir, cwd, reps if order == "critical_first" else reps[::-1])
    assert [(r["fid"], r["reported_severity"]) for r in recs] == [(fid, "critical")]
    _accept(plan_dir, "s02", [_exact(T10)])        # a waiver for the LOWER severity only
    ctx = _ctx(plan_dir, cwd)                      # unchanged retry
    _, _, _, note = L.narrow_to_delta(ctx, ["app.py"], ())
    assert note.startswith("llm-review: FAILED")


def test_reraised_prior_blocks_under_default_floor(plan):
    plan_dir, cwd, _ = plan
    wide = {"medium", "high", "critical", "blocker"}

    def judged(parsed):
        ctx = L.context(str(plan_dir), "s02.high.claude", str(cwd), ["app.py"], floor=wide)
        fail, _, recs = L.judge(ctx, parsed)
        L.record(ctx, recs)
        return fail, recs
    fail, recs = judged([_new(T10, "medium")])
    fid = recs[0]["fid"]
    (cwd / "app.py").write_text("x = 5\n")
    fail, _ = judged([_re(fid, T10, sev="critical", relation="same")])
    assert fail is True
    ctx = _ctx(plan_dir, cwd)                      # default floor, unchanged tree
    _, _, _, note = L.narrow_to_delta(ctx, ["app.py"], ())
    assert note.startswith("llm-review: FAILED") and [p["fid"] for p in ctx.blocking] == [fid]



def test_reraised_prior_stays_open_when_floor_omits_new_severity(plan):
    """Rework 4: floor {high, medium} lists no critical. A high prior re-raised to critical
    blocks that round and must stay open on an unchanged-tree run after it."""
    plan_dir, cwd, _ = plan
    floor = {"high", "medium"}

    def ctx_():
        return L.context(str(plan_dir), "s02.high.claude", str(cwd), ["app.py"], floor=floor)
    ctx = ctx_()
    fail, _, recs = L.judge(ctx, [_new(T10, "high")])
    L.record(ctx, recs)
    fid = recs[0]["fid"]
    (cwd / "app.py").write_text("x = 5\n")
    ctx = ctx_()
    fail, _, recs = L.judge(ctx, [_re(fid, T10, sev="critical", relation="same")])
    L.record(ctx, recs)
    assert fail is True
    ctx = ctx_()                                   # same floor, unchanged tree
    _, _, _, note = L.narrow_to_delta(ctx, ["app.py"], ())
    assert note.startswith("llm-review: FAILED") and [p["fid"] for p in ctx.blocking] == [fid]


# ---- rework 3: a later severity word never lowers an open finding ------------------------

LATER_WORDS = sorted(L.KNOWN_SEVERITIES) + ["whatever"]   # every word the gate knows, plus one it does not


@pytest.mark.parametrize("word", LATER_WORDS)
@pytest.mark.parametrize("how", ["rereport", "split", "same_round_twin"])
def test_later_severity_word_never_lowers_open_prior(plan, word, how):
    plan_dir, cwd, _ = plan
    fail, recs = _round(plan_dir, cwd, [_new(QUEUE, "critical")])
    fid = recs[0]["fid"]
    later = {"rereport": [_re(fid, QUEUE, sev=word, relation="same")],
             "split": [_re(fid, "Queue drops the last batch", sev=word, relation="different")],
             "same_round_twin": [_re(fid, QUEUE, sev="critical", relation="same"),
                                 _re(fid, QUEUE, sev=word, relation="same")]}[how]
    fail, _ = _round(plan_dir, cwd, later)
    assert fail is True
    ctx = _ctx(plan_dir, cwd)                      # unchanged tree: the critical prior still blocks
    _, _, _, note = L.narrow_to_delta(ctx, ["app.py"], ())
    assert note.startswith("llm-review: FAILED") and fid in [p["fid"] for p in ctx.blocking]


def test_halt_accept_exit_reads_latest_wording(plan):
    import halt_clears as hc
    plan_dir, cwd, _ = plan
    fid, sid = _split_round(plan_dir, cwd, _exact(QUEUE))
    assert [p["fid"] for p in hc.open_unaccepted(plan_dir, "s02")] == [sid]


# ---- controls: PASS before and after ----------------------------------------------------

def test_fresh_finding_keeps_todays_fid(plan):
    plan_dir, cwd, _ = plan
    f = _new("Cache key ignores the user id")
    fail, recs = _round(plan_dir, cwd, [f])
    assert recs[0]["fid"] == L.fingerprint(f) and fail is True


def test_split_row_accepted_in_one_file_never_clears_another(plan):
    plan_dir, cwd, _ = plan
    fid = _first_round(plan_dir, cwd, "accepted", QUEUE)
    _accept(plan_dir, "s02", [_exact(QUEUE), {**_exact(RETRY), "file": "b.py"}])
    got = []
    for name in ("b.py", "c.py"):
        fail, recs = _round(plan_dir, cwd, [{**_re(fid, RETRY, relation="different"), "file": name}])
        got.append((fail, [(r["file"], r["status"]) for r in recs]))
    assert got == [(False, [("b.py", "accepted")]), (True, [("c.py", "open")])]


@pytest.mark.parametrize("accept, blocks", [
    ({"file": "app.py", "contains": "unbounded read", "reason": REASON}, False),
    (_exact("Unbounded read: The read at line 40 has no limit."), True),   # exact: the new digits are not waived
])
def test_codex_rereport_with_a_moved_line_number_stays_one_finding(plan, accept, blocks):
    plan_dir, cwd, _ = plan
    got = []
    for n, line in ((1, 40), (2, 44), (3, 44)):
        if n == 2:
            _accept(plan_dir, "s02", [accept])
        (cwd / "app.py").write_text(f"x = {n}\n")
        ctx = _ctx(plan_dir, cwd)
        found = {"file": "app.py", "line": 3, "severity": "high", "title": "Unbounded read",
                 "why": f"The read at line {line} has no limit."}
        out = cb.adapt({"findings": [found], "priors": []}, ["app.py"], ctx, "high")
        fail, _, recs = L.judge(ctx, L.findings_array(out))
        L.record(ctx, recs)
        got.append((fail, len(recs)))
    assert got == [(True, 1), (blocks, 1), (blocks, 1)]
