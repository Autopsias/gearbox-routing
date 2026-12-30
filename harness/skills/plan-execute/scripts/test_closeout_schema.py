"""The `closeout_schema` that `begin` emits, and the route record that measures its rollout.

The schema is for a Workflow member's final answer. `apply`'s validator stays the authority: the schema must
never refuse a closeout `run_pipeline` accepts (a refused member returns NO result and its session sits in
DOING with no halt). The only deliberate exception is a string `notes`. `jsonschema` is imported directly: a
skipped lock cannot fail.

Run: scripts/pytest-m -q skills/plan-execute/scripts/test_closeout_schema.py
"""
import json
import sys
from datetime import datetime, timedelta
from pathlib import Path

import jsonschema
import pytest

import closeout_pipeline as cp
import manifest_io as mio
import receipt_cmd
from codex_helpers import run, rsi
from test_shipping import make_plan

DOC = Path(__file__).resolve().parents[1] / "references" / "dispatch-and-routing.md"
SKILL = Path(__file__).resolve().parents[1] / "SKILL.md"
ENV = "PLAN_EXECUTE_CLOSEOUT_SCHEMA"
BRIEF = {"attempts": ["tried"], "findings": [{"source": "none", "takeaway": "nothing found"}],
         "options": ["a"], "recommendation": "a"}


def _manifest(version):
    m = {"sessions": [{"id": "s01", "items": ["i-1", "i-2"]}, {"id": "s02", "items": ["i-3"]},
                      {"id": "s03", "items": []}]}
    if version is not None:
        m["plan_schema_version"] = version
    return m


def _schema(version=9, sessions=("s01", "s02")):
    m = _manifest(version)
    return cp.build_closeout_schema(m, [s for s in m["sessions"] if s["id"] in sessions])


def _closeout(**extra):
    base = {"session": "s01", "result": "DONE", "items_completed": ["i-1", "i-2"], "items_blocked": [],
            "notes": {"s01": "ok"}}
    base.update(extra)
    return base


def _block(obj):
    return f"<plan-execute-closeout>\n{json.dumps(obj)}\n</plan-execute-closeout>"


def _both(closeout, version):
    """(pipeline status, schema accepts) for one closeout, each validator run for real."""
    got = cp.run_pipeline(_block(closeout), "s01", ["i-1", "i-2"], {"s01", "s02", "s03"}, version)
    ok = jsonschema.Draft202012Validator(_schema(version)).is_valid(closeout)
    return got["status"], ok


def _walk(node, path=""):
    """Every schema object with a `required` list, with the properties beside it."""
    if isinstance(node, dict):
        if "required" in node:
            yield path, node
        for k, v in node.items():
            yield from _walk(v, f"{path}/{k}")
    elif isinstance(node, list):
        for i, v in enumerate(node):
            yield from _walk(v, f"{path}/{i}")


# ---------------------------------------------------------------- (a) version gating, (e) shape
@pytest.mark.parametrize("version,impact,brief", [(None, False, False), (0, False, False), (2, False, False),
                                                  (3, True, False), (4, True, False), (5, True, True),
                                                  (9, True, True)])
def test_version_gates_the_optional_fields(version, impact, brief):
    props = _schema(version)["properties"]
    assert ("plan_impact" in props) is impact
    assert ("decision_brief" in props) is brief
    assert {"session", "result", "items_completed", "items_blocked", "notes", "verify_skill"} <= set(props)
    if brief:
        assert {"owner_call", "wait_for"} <= set(props["decision_brief"]["properties"])
    text = json.dumps(_schema(version))
    assert '"if"' not in text and '"const"' not in text and '"oneOf"' not in text


def test_required_is_a_subset_of_properties_at_every_level():
    for path, node in _walk(_schema(9)):
        if "properties" in node:
            assert set(node["required"]) <= set(node["properties"]), path
    assert _schema(9)["required"] == ["session", "result", "items_completed", "items_blocked", "notes"]
    assert "additionalProperties" not in _schema(9)     # the root stays open for the optional contract fields


def test_empty_item_union_is_a_plain_string_and_never_an_empty_enum():
    schema = _schema(9, sessions=("s03",))
    assert schema["properties"]["items_completed"]["items"] == {"type": "string"}
    assert "enum" not in json.dumps(schema["properties"]["items_blocked"])
    assert cp.build_closeout_schema(_manifest(9), []) is None


def test_kill_switch_returns_none(monkeypatch):
    monkeypatch.setenv(ENV, "off")
    assert _schema(9) is None


# ---------------------------------------------------------------- (b) no closeout apply accepts is refused
_V9 = dict(result="BLOCKED", items_completed=[], items_blocked=["i-1", "i-2"])
_CASES = [
    # the 13 shapes the Codex review reproduced through run_pipeline on 2026-11-29
    ("plan_impact-null", 9, {"plan_impact": None}, "ok"),
    ("brief-null-on-DONE", 9, {"decision_brief": None}, "ok"),
    ("owner_call-on-v5-brief", 5, {"decision_brief": {**BRIEF, "owner_call": "money"}}, "ok"),
    ("option-extra-key-title", 9, {"decision_brief": {**BRIEF, "options": [{"option": "a", "title": "T"}]}}, "ok"),
    ("verify_skill-reason-null", 9, {"verify_skill": {"result": "pass", "reason": None}}, "ok"),
    ("notes-numeric-value", 9, {"notes": {"s01": 5}}, "ok"),
    ("notes-arbitrary-key", 9, {"notes": {"arbitrary-key": "x", "i-1": "y"}}, "ok"),
    ("option-title-only", 9, {"decision_brief": {**BRIEF, "options": [{"title": "T"}]}}, "ok"),
    ("numeric-wait_for-with-taste", 9, {"decision_brief": {**BRIEF, "owner_call": "taste", "wait_for": 5}}, "ok"),
    ("owner_call-null-v9-DONE", 9, {"decision_brief": {**BRIEF, "owner_call": None}}, "ok"),
    ("option-object-number", 9, {"decision_brief": {**BRIEF, "options": [{"option": 7}]}}, "ok"),
    ("finding-extra-key", 9, {"decision_brief": {**BRIEF, "findings": [
        {"source": "s", "takeaway": "t", "confidence": 0.9}]}}, "ok"),
    ("owner_call-null-v5-BLOCKED", 5, {**_V9, "decision_brief": {**BRIEF, "owner_call": None}}, "ok"),
    # v5 controls: the schema and the validator agree on both
    ("control-v5-unknown-owner_call", 5, {"decision_brief": {**BRIEF, "owner_call": "laziness"}}, "semantic_error"),
    ("control-v5-BLOCKED-owner_call-null", 5, {**_V9, "decision_brief": {**BRIEF, "owner_call": None,
                                                                         "recommendation": "b"}}, "ok"),
    # the optional contract fields and the rest of the accepted shapes
    ("human_checkpoint_reason", 9, {"dispatch_next": False, "human_checkpoint_reason": "decide X"}, "ok"),
    ("degraded_from", 9, {"degraded_from": "opus"}, "ok"),
    ("escalated_from+model_ran", 9, {"escalated_from": "sonnet", "model_ran": "opus", "reasoning_ran": "high",
                                     "model_ran_source": "attested"}, "ok"),
    ("learnings", 9, {"learnings": [{"summary": "s", "grounding": "g"}]}, "ok"),
    ("evidence", 9, {"evidence": ["_evidence/s01/x.txt"]}, "ok"),
    ("deviations", 9, {"deviations": ["one line"]}, "ok"),
    ("review_base", 9, {"review_base": "abc123"}, "ok"),
    ("verify_skill-pass", 9, {"verify_skill": {"result": "pass"}}, "ok"),
    ("brief-option-tradeoff", 9, {"decision_brief": {**BRIEF, "options": [{"option": "a", "tradeoff": "b"}]}}, "ok"),
    ("DONE-brief-no-owner_call", 9, {"decision_brief": BRIEF}, "ok"),
    ("v9-BLOCKED-with-owner_call", 9, {**_V9, "decision_brief": {**BRIEF, "owner_call": "wait", "wait_for": "Friday"}}, "ok"),
    ("plan_impact-valid", 9, {"plan_impact": {"invalidates": ["s02"], "reason": "r"}}, "ok"),
    ("v2-ignores-plan_impact", 2, {"plan_impact": {"anything": 1}}, "ok"),
]


@pytest.mark.parametrize("version,extra,want", [c[1:] for c in _CASES], ids=[c[0] for c in _CASES])
def test_schema_accepts_pipeline_accepted_closeouts(version, extra, want):
    """Both validators run for real. A closeout run_pipeline accepts must pass the schema."""
    status, ok = _both(_closeout(**extra), version)
    assert status == want
    if want == "ok":
        assert ok, "the schema refuses a closeout apply accepts: that member returns no result"
    else:
        assert not ok


@pytest.mark.parametrize("text,want", [("null", None), ("None", None), ("  ", None),
                                       ("decide X", "decide X")])
def test_a_text_null_checkpoint_reason_asks_for_nothing(text, want):
    """2026-12-03: a member wrote the TEXT "null" twice; read as a string it would park
    the session for the owner. Control: a real reason survives unchanged."""
    got = cp.run_pipeline(_block(_closeout(human_checkpoint_reason=text)), "s01", ["i-1", "i-2"],
                          {"s01", "s02", "s03"}, 9)
    assert got["status"] == "ok", got
    assert got["parsed"]["human_checkpoint_reason"] == want


@pytest.mark.parametrize("result,done,want", [("DONE", ["i-1"], "semantic_error"), ("PARTIAL", ["i-1"], "ok"), ("DONE", ["i-1", "i-2"], "ok")])
def test_done_is_refused_while_an_item_is_blocked(result, done, want):
    """Land reads session statuses only: a DONE session with a blocked item was published without it."""
    left = [i for i in ("i-1", "i-2") if i not in done]
    got = cp.run_pipeline(_block(_closeout(result=result, items_completed=done, items_blocked=left)), "s01", ["i-1", "i-2"],
                          {"s01", "s02", "s03"}, 9)
    assert got["status"] == want, got
    assert want == "ok" or "items are blocked: ['i-2']" in " ".join(got["violations"])


def test_the_one_named_exception_is_a_string_notes():
    """apply wraps a string notes under the session id; the schema does not. s01 proved the open map form."""
    status, ok = _both(_closeout(notes="one line"), 9)
    assert status == "ok" and not ok


def test_the_contract_fields_are_declared_with_their_type():
    props = _schema(9)["properties"]
    assert {"evidence", "deviations", "dispatch_next", "human_checkpoint_reason"} <= set(props)
    for extra in ({"evidence": '["a.txt"]'}, {"deviations": "one"}, {"dispatch_next": "false"}):
        assert not jsonschema.Draft202012Validator(_schema(9)).is_valid(_closeout(**extra)), extra


# ---------------------------------------------------------------- (c) known-bad shapes the schema rejects
_BAD = {
    "free-form-plan_impact-key (2026-11-28 example-project halt)": {"plan_impact": {"invalidates": ["s02"], "reason": "r", "merge": "x"}},
    "plan_impact-keys-as-session-ids": {"plan_impact": {"merge": "x", "s10": "y"}},
    "empty-invalidates": {"plan_impact": {"invalidates": [], "reason": "r"}},
    "unknown-session-in-invalidates": {"plan_impact": {"invalidates": ["s99"], "reason": "r"}},
    "uppercase-item-id": {"items_completed": ["MOVE-01"]},
    "lowercase-result": {"result": "done"},
    "unknown-owner_call": {"decision_brief": {**BRIEF, "owner_call": "laziness"}},
    "unknown-brief-key": {"decision_brief": {**BRIEF, "mood": "tired"}},
}


@pytest.mark.parametrize("extra", list(_BAD.values()), ids=list(_BAD))
def test_schema_rejects_known_bad_shapes(extra):
    assert not jsonschema.Draft202012Validator(_schema(9)).is_valid(_closeout(**extra))


def test_schema_rejects_a_missing_required_field():
    bad = _closeout()
    del bad["items_blocked"]
    assert not jsonschema.Draft202012Validator(_schema(9)).is_valid(bad)


# ---------------------------------------------------------------- begin on a fixture plan
def _sessions(n, model="Sonnet", items=None):
    return [{"id": f"s{i:02d}", "title": f"S{i}", "items": (items or {}).get(f"s{i:02d}", [f"i-{i}"]),
             "model": model, "reasoning": "medium", "task_class": "standard_build", "prompt": "work"}
            for i in range(1, n + 1)]


def _begin(plan_dir, sids, capsys):
    capsys.readouterr()                     # drop what earlier commands printed
    run.cmd_begin(plan_dir, sids)
    return json.loads(capsys.readouterr().out)


def _events(plan_dir, name=None):
    path = Path(plan_dir) / "run.ndjson"
    recs = [json.loads(ln) for ln in path.read_text().splitlines()] if path.exists() else []
    return [r for r in recs if name is None or r["event"] == name]


def _apply(plan_dir, tmp_path, sid, items, result="DONE", **extra):
    f = tmp_path / f"{sid}-{len(list(tmp_path.glob('*.co')))}.co"
    f.write_text(_block({"session": sid, "result": result, "items_completed": items, "items_blocked": [],
                         "notes": {sid: "ok"}, **extra}))
    run.cmd_apply(str(plan_dir), sid, str(f))


def test_begin_emits_shared_schema_for_two_claude_members(tmp_path, capsys, ssot):
    ssot("anthropic")
    out_a = _begin(make_plan(tmp_path, _sessions(2), name="a"), ["s01", "s02"], capsys)
    out_b = _begin(make_plan(tmp_path, _sessions(2), name="b"), ["s01", "s02"], capsys)
    schema = out_a["closeout_schema"]
    assert schema["properties"]["session"]["enum"] == ["s01", "s02"]
    assert schema["properties"]["items_completed"]["items"]["enum"] == ["i-1", "i-2"]
    assert '"const"' not in json.dumps(schema)
    assert json.dumps(schema) == json.dumps(out_b["closeout_schema"])      # same bytes, no sort_keys
    started = _events(tmp_path / "proj" / "_plans" / "a", "dispatch_started")[-1]
    assert started["closeout_schema"] == {"sha256": cp.closeout_schema_digest(schema),
                                          "session_ids": ["s01", "s02"]}


def test_one_member_batch_gets_its_own_schema_and_counts_as_an_attempt(tmp_path, capsys, ssot):    # (f), (m)
    ssot("anthropic")
    plan = make_plan(tmp_path, _sessions(1))
    out = _begin(plan, ["s01"], capsys)
    props = out["closeout_schema"]["properties"]
    assert props["session"]["enum"] == ["s01"] and props["items_completed"]["items"]["enum"] == ["i-1"]
    run.cmd_record_receipt(plan, "s01", "none", None, "claude", None, "workflow-start", None)
    got = receipt_cmd.cohort_attempts(_events(plan), now=datetime.now().astimezone())
    assert [(a["session"], a["result"]) for a in got] == [("s01", "pending")]


def test_codex_only_batch_has_no_schema_and_a_mixed_batch_covers_claude_members_only(tmp_path, capsys, ssot):
    ssot("anthropic")
    codex_only = make_plan(tmp_path, _sessions(1, model="gpt-6.2-sol"), name="c")
    assert "closeout_schema" not in _begin(codex_only, ["s01"], capsys)
    mixed = _sessions(2)
    mixed[1]["model"] = "gpt-6.2-sol"
    out = _begin(make_plan(tmp_path, mixed, name="m"), ["s01", "s02"], capsys)
    assert out["closeout_schema"]["properties"]["session"]["enum"] == ["s01"]
    assert out["closeout_schema"]["properties"]["items_completed"]["items"]["enum"] == ["i-1"]


def test_begin_schema_failure_leaves_batch_undispatched(tmp_path, capsys, ssot, monkeypatch):
    ssot("anthropic")
    plan = make_plan(tmp_path, _sessions(2))

    def boom(*_a, **_k):
        raise RuntimeError("schema construction failed")

    monkeypatch.setattr(cp, "build_closeout_schema", boom)
    with pytest.raises(RuntimeError):
        run.cmd_begin(plan, ["s01", "s02"])
    assert {run._statuses(plan)[s] for s in ("s01", "s02")} == {"TODO"}
    assert _events(plan, "dispatch_started") == []
    assert not rsi.load_state(plan).get("lock")


def test_shared_schema_defers_member_scope_to_apply(tmp_path, capsys, ssot):
    ssot("anthropic")
    plan = make_plan(tmp_path, _sessions(2))
    schema = _begin(plan, ["s01", "s02"], capsys)["closeout_schema"]
    manifest = mio.load_manifest(plan)
    all_ids = mio.all_session_ids(manifest)
    for extra in ({"items_completed": ["i-2"]}, {"plan_impact": {"invalidates": ["s01"], "reason": "r"}}):
        closeout = _closeout(items_blocked=[], notes={}, **{"items_completed": ["i-1"], **extra})
        assert jsonschema.Draft202012Validator(schema).is_valid(closeout)
        got = cp.run_pipeline(_block(closeout), "s01", ["i-1"], all_ids, manifest["plan_schema_version"])
        assert got["status"] == "semantic_error"


def test_kill_switch_removes_the_schema_and_the_marker(tmp_path, capsys, ssot, monkeypatch):    # (i)
    ssot("anthropic")
    on = make_plan(tmp_path, _sessions(1), name="on")
    assert "closeout_schema" in _begin(on, ["s01"], capsys)
    assert "closeout_schema" in _events(on, "dispatch_started")[-1]
    monkeypatch.setenv(ENV, "off")
    off = make_plan(tmp_path, _sessions(1), name="off")
    assert "closeout_schema" not in _begin(off, ["s01"], capsys)
    assert "closeout_schema" not in _events(off, "dispatch_started")[-1]


def test_schema_disabled_keeps_dispatch_route_usable(tmp_path, capsys, ssot, monkeypatch):    # (j)
    ssot("anthropic")
    monkeypatch.setenv(ENV, "off")
    plan = make_plan(tmp_path, _sessions(2))
    assert "closeout_schema" not in _begin(plan, ["s01", "s02"], capsys)
    doc = DOC.read_text()
    fallback = doc[doc.index("FALLBACK"):]
    assert ENV in fallback and "session" in fallback and "const" in fallback
    _apply(plan, tmp_path, "s01", ["i-1"])
    _apply(plan, tmp_path, "s02", ["i-2"])
    assert {run._statuses(plan)[s] for s in ("s01", "s02")} == {"DONE"}


def test_docs_tell_the_orchestrator_to_bind_the_schema_once():
    doc, skill = DOC.read_text(), SKILL.read_text()
    for text in (doc, skill):
        assert "closeout_schema" in text and "verbatim" in text
    assert "workflow-no-result" in doc and "PLAN_EXECUTE_CLOSEOUT_SCHEMA=off" in doc
    assert "workflow-start" in skill and "workflow-start" in doc


# ---------------------------------------------------------------- (k) the route record
def _cli(monkeypatch, plan, *args):
    monkeypatch.setattr(sys, "argv", ["run.py", "record-receipt", str(plan), *args])
    run.main()


def test_record_receipt_stores_each_route(tmp_path, capsys, ssot, monkeypatch):
    ssot("anthropic")
    plan = make_plan(tmp_path, _sessions(1))
    _begin(plan, ["s01"], capsys)
    _cli(monkeypatch, plan, "--session", "s01", "--agent-id", "none", "--route", "workflow-start")
    aid = json.loads(capsys.readouterr().out)["attempt_id"]
    assert aid == receipt_cmd.attempt_id(plan, "s01")
    _cli(monkeypatch, plan, "--session", "s01", "--agent-id", "none", "--route", "workflow-no-result",
         "--attempt-id", aid)
    _cli(monkeypatch, plan, "--session", "s01", "--agent-id", "agent-w", "--route", "workflow", "--attempt-id", aid)
    assert rsi.get_receipt(plan, "s01")["route"] == "workflow"
    _cli(monkeypatch, plan, "--session", "s01", "--agent-id", "agent-t", "--route", "task", "--attempt-id", aid)
    assert rsi.get_receipt(plan, "s01")["route"] == "task"
    assert [e["route"] for e in _events(plan, "dispatch_route")] == [
        "workflow-start", "workflow-no-result", "workflow", "task"]
    with pytest.raises(SystemExit):                 # an agent id is the point of a workflow or task receipt
        _cli(monkeypatch, plan, "--session", "s01", "--agent-id", "none", "--route", "task")


def test_route_call_for_an_older_attempt_leaves_the_stored_receipt(tmp_path, capsys, ssot):
    ssot("anthropic")
    plan = make_plan(tmp_path, _sessions(1))
    _begin(plan, ["s01"], capsys)
    run.cmd_record_receipt(plan, "s01", "none", None, "claude", None, "workflow-start", None)
    old = receipt_cmd.attempt_id(plan, "s01")
    run.cmd_release(plan)
    _begin(plan, ["s01"], capsys)
    run.cmd_record_receipt(plan, "s01", "agent-new", None, "claude", None, "workflow", receipt_cmd.attempt_id(plan, "s01"))
    stored = dict(rsi.get_receipt(plan, "s01"))
    run.cmd_record_receipt(plan, "s01", "agent-late", None, "claude", None, "workflow", old)
    assert rsi.get_receipt(plan, "s01") == stored
    assert _events(plan, "dispatch_route")[-1]["attempt_id"] == old


# ---------------------------------------------------------------- (l) the cohort over real events
def _five_member_plan(tmp_path, ssot):
    ssot("anthropic")
    sessions = _sessions(5, items={"s03": ["i-3", "i-3b"]})
    sessions[4]["model"] = "gpt-6.2-sol"
    return make_plan(tmp_path, sessions)


def _start(plan, sid):
    run.cmd_record_receipt(plan, sid, "none", None, "claude", None, "workflow-start", None)
    return receipt_cmd.attempt_id(plan, sid)


def _by(got):
    return {(a["session"], a["attempt_id"]): (a["result"], a["reason"]) for a in got}


def test_route_log_keeps_failed_workflow_then_task(tmp_path, capsys, ssot):
    plan = _five_member_plan(tmp_path, ssot)
    out = _begin(plan, [f"s0{i}" for i in range(1, 6)], capsys)
    assert out["closeout_schema"]["properties"]["session"]["enum"] == ["s01", "s02", "s03", "s04"]
    ids = {sid: _start(plan, sid) for sid in ("s01", "s02", "s03", "s04")}
    sha = out["closeout_schema"]
    run.cmd_record_receipt(plan, "s01", "agent-1", None, "claude", None, "workflow", ids["s01"])
    _apply(plan, tmp_path, "s01", ["i-1"])
    run.cmd_record_receipt(plan, "s02", "none", None, "claude", None, "workflow-no-result", ids["s02"])
    run.cmd_record_receipt(plan, "s02", "agent-2", None, "claude", None, "task", ids["s02"])
    run.cmd_release(plan)
    capsys.readouterr()
    _begin(plan, ["s03"], capsys)                                   # RE-DISPATCH of a DOING member
    _apply(plan, tmp_path, "s03", ["i-3"], result="PARTIAL")        # INTERVAL: after begin, before workflow-start
    ids["s03b"] = _start(plan, "s03")
    run.cmd_record_receipt(plan, "s03", "agent-3b", None, "claude", None, "workflow", ids["s03b"])
    stored = dict(rsi.get_receipt(plan, "s03"))
    run.cmd_record_receipt(plan, "s03", "agent-3", None, "claude", None, "workflow", ids["s03"])   # LATE receipt
    assert rsi.get_receipt(plan, "s03") == stored
    _apply(plan, tmp_path, "s03", ["i-3", "i-3b"])
    events = _events(plan)
    late = [e for e in events if e["event"] == "dispatch_route" and e["attempt_id"] == ids["s03"]]
    assert len(late) == 2 and len({e["closeout_schema_sha256"] for e in late}) == 1
    assert late[0]["closeout_schema_sha256"] == cp.closeout_schema_digest(sha)
    after = datetime.fromisoformat(events[-1]["ts"]) + timedelta(hours=25)
    got = receipt_cmd.cohort_attempts(events, now=after)
    assert len(got) == 5 and all(a["session"] != "s05" for a in got)
    assert _by(got) == {
        ("s01", ids["s01"]): ("applied", None),
        ("s02", ids["s02"]): ("no_result", "workflow-no-result"),
        ("s03", ids["s03"]): ("no_result", "re-dispatch"),
        ("s03", ids["s03b"]): ("applied", None),
        ("s04", ids["s04"]): ("no_result", "timeout"),
    }
    # DONE RE-DISPATCH: a new attempt for member 1; the old one keeps its applied result
    run.cmd_release(plan)
    run.cmd_redispatch(plan, "s01", "again")
    capsys.readouterr()
    _begin(plan, ["s01"], capsys)
    ids["s01b"] = _start(plan, "s01")
    again = _by(receipt_cmd.cohort_attempts(_events(plan), now=after))
    assert again[("s01", ids["s01"])] == ("applied", None) and ("s01", ids["s01b"]) in again


def test_halt_after_a_workflow_receipt_counts_as_the_halt_and_late_closeouts_time_out(tmp_path, capsys, ssot):
    ssot("anthropic")
    plan = make_plan(tmp_path, _sessions(1))
    _begin(plan, ["s01"], capsys)
    aid = _start(plan, "s01")
    run.cmd_record_receipt(plan, "s01", "agent-1", None, "claude", None, "workflow", aid)
    bad = tmp_path / "bad.co"
    bad.write_text("no closeout here")
    with pytest.raises(SystemExit):
        run.cmd_apply(str(plan), "s01", str(bad))
    events = _events(plan)
    assert [e["attempt_id"] for e in events if e["event"] == "halt_set"] == [aid]
    now = datetime.fromisoformat(events[-1]["ts"])
    assert [a["result"] for a in receipt_cmd.cohort_attempts(events, now=now)] == ["halt"]
    shifted = [{**e, "ts": (datetime.fromisoformat(e["ts"]) + timedelta(hours=25)).isoformat()}
               if e["event"] == "halt_set" else e for e in events]            # a first closeout at hour 25
    late = receipt_cmd.cohort_attempts(shifted, now=now + timedelta(hours=26))
    assert [(a["result"], a["reason"]) for a in late] == [("no_result", "timeout")]


def test_a_batch_begun_with_the_switch_off_is_not_in_the_cohort(tmp_path, capsys, ssot, monkeypatch):
    ssot("anthropic")
    marked = make_plan(tmp_path, _sessions(1), name="marked")
    _begin(marked, ["s01"], capsys)
    _start(marked, "s01")
    assert len(receipt_cmd.cohort_attempts(_events(marked), now=datetime.now().astimezone())) == 1    # positive control
    monkeypatch.setenv(ENV, "off")
    plain = make_plan(tmp_path, _sessions(1), name="plain")
    _begin(plain, ["s01"], capsys)
    _start(plain, "s01")
    assert _events(plain, "dispatch_route")[0]["closeout_schema_sha256"] is None
    assert receipt_cmd.cohort_attempts(_events(plain), now=datetime.now().astimezone()) == []
