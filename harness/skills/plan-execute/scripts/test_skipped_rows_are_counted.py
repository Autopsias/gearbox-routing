"""A reader that meets a broken row or file must say so: never a silent success.

One row per reader and input: an unreadable value, a wrong type, and a value cut over two
lines must each print "skipped" on stderr. A good input is the control: the right result
and no report. The readers are the ones the review-cause-checks s01 list names as having no
unknown-input test. The cases of scripts/test_unknown_input_*.py are not repeated. The rule
against a new silent handler is in test_safe_json_adoption.py.

Known limits: fleet_view's session-file loop (module level) has no row here and stays on the
old-places list. A wrong type nested inside a good row is not fed to the readers.
Three one-time reports (offer-rate, honeytoken-replay, resume-replay) print no count that a test can
read, and ask-rate and mods-scan give the same answer for the good row, so only the report is checked.

    pytest skills/plan-execute/scripts/test_skipped_rows_are_counted.py -q
"""
import datetime as dt
import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
NOW = dt.datetime.now().strftime("%Y-%m-%dT%H:%M:%SZ")

# Each row holds every word the readers pre-filter on, so no reader drops it before parsing.
UNKNOWN = ('{"type":"assistant","a":{"type":"user"},'
           '"k":["AskUserQuestion","tool_result","tool_use"],"v":unknown}')
ROWS = {"unknown": UNKNOWN,
        "wrong_type": '[{"type":"assistant"},{"type":"user"},"AskUserQuestion","tool_result","tool_use"]',
        "continued": UNKNOWN.replace('"v":unknown}', '"v":\n1}')}
GOOD = json.dumps({"type": "assistant", "timestamp": NOW, "x": "tool_result", "message": {
    "id": "m1", "model": "claude-x-1", "usage": {"input_tokens": 10 ** 6},
    "content": [{"type": "tool_use", "name": "Read", "id": "t", "input": {}}]}})
# What each reader gives back for a broken input: its own word for "nothing", never a made-up
# row. For a script it is a piece of its own output; "" for a script that prints no count.
EMPTY = {"offer-rate": "", "honeytoken-replay": "", "ask-rate": "questions asked: 0;",
         "orchestrator-cost": "main share n/a", "agent-poll-cost": "{} poll share $ n/a",
         "resume-replay": "", "rework-cost": "fresh-agent reworks none", "zsh-abort-rate": 0,
         "compact-turn": 0, "jev-shadow": 0, "codex-rollout": None, "mods-scan": 0, "mods-names": {},
         "digest-sessions": [], "review-failure": None, "probe-reviewer": [], "fleet-reply": None,
         "fleet-app-file": None, "plan-state": "open", "uv-owners": [], "digest-spend": [],
         "session-labels": [], "top-rows": []}
# The only exit 1 allowed: a script's own assert on a broken input that leaves it nothing to count.
TOO_SMALL = {"resume-replay": "AssertionError: no pairs",
             "agent-poll-cost": "AssertionError: no agent turns found: check the glob before you trust a zero"}
FILES = {"unknown": '{"v": unknown}', "wrong_type": "[]", "continued": '{"v": "a\nb"}'}


def _put(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text + "\n")
    return path


def _load(rel, cut=None):
    """Import a reader by path; ``cut`` drops a script's main part, from that line on."""
    path = ROOT / rel
    for folder in (path.parent, ROOT / "hooks", ROOT / "scripts", ROOT / "scripts/fleet",
                   ROOT / "skills/plan-execute/scripts"):
        if str(folder) not in sys.path:
            sys.path.append(str(folder))
    name = "skipped_" + path.stem.replace("-", "_")
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module  # dataclass looks its module up here
    if cut:
        exec(compile(path.read_text(encoding="utf-8").split(cut)[0], str(path), "exec"), module.__dict__)
    else:
        spec.loader.exec_module(module)
    return module


# --- scripts that do their work at import: run them on a made-up HOME -----------------------

def _script(rel, tmp, text, too_small=None):
    home = tmp / "home/.claude/projects/p"
    _put(tmp / "model-routing.yaml",
         "model_prices:\n  claude-x-1: {in: 1, out: 1, cache_read: 1, cache_write_5m: 1, cache_write_1h: 1}\n"
         "  claude-opus-5-5: {in: 1, out: 1, cache_read: 1, cache_write_5m: 1, cache_write_1h: 1}")
    stdin = ""
    if "orchestrator" in rel:
        head = {"entrypoint": "cli", "a": "run.py begin ", "b": "run.py begin ", "c": "run.py apply ", "d": "run.py apply "}
        _put(home / "s.jsonl", json.dumps(head, separators=(",", ":")) + "\n" + text)
    elif "agent-poll" in rel:
        _put(home / "s.jsonl", '{"entrypoint":"cli"}')
        _put(home / "s/subagents/agent-a1.jsonl", text)
    elif "resume" in rel or "rework" in rel:
        receipts = []
        for attempt, agent in ((1, "a1"), (2, "a2")):
            _put(home / f"s/subagents/agent-{agent}.jsonl", text)
            receipts.append(json.dumps({"event": "receipt_recorded", "backend": "claude", "agent_id": agent,
                                        "session_ids": ["s01"], "generation": 1, "attempt": attempt, "ts": NOW}))
        _put(tmp / "_plans/x/run.ndjson", "\n".join(receipts))
    else:
        stdin = str(_put(home / "s.jsonl", text))
    done = subprocess.run([sys.executable, str(ROOT / rel)], cwd=tmp, input=stdin, capture_output=True,
                          text=True, timeout=60, env={**os.environ, "HOME": str(tmp / "home")})
    if done.returncode == 1 and too_small:
        assert done.stderr.strip().split("\n")[-1] == too_small, done.stderr
    else:
        assert done.returncode == 0 and "Traceback" not in done.stderr, done.stderr
    return done.stdout, done.stderr


# --- readers called as functions: each returns what it read --------------------------------

def _zsh(m, tmp, text, _mp):
    counts = m.new_counts()
    m.scan_file(str(_put(tmp / "t.jsonl", text)), dt.datetime(2000, 1, 1, tzinfo=dt.timezone.utc), counts)
    return counts["bash_calls"]


def _jev(m, tmp, text, mp):
    mp.setattr(m, "H", str(tmp))
    _put(tmp / ".gearbox-state/compaction/policy/s.json", "{}")
    _put(tmp / ".gearbox-state/compaction/decisions.ndjson", "")
    _put(tmp / ".claude/projects/-Users-USER-your-private-harness/s.jsonl", text)
    return len(m.eligible()[0])


def _codex(m, tmp, text, mp):
    mp.setenv("CODEX_HOME", str(tmp))
    _put(tmp / "sessions/2026/01/01/rollout-1-T1.jsonl", text)
    return m.read_codex_session_model("T1")


def _mods_scan(m, tmp, text, _mp):
    return m.scan_file(str(_put(tmp / "t.jsonl", text)), {})


def _fleet(tmp, mp):
    mp.setenv("FLEET_LIB", str(ROOT / "scripts/fleet"))
    mp.setenv("HOME", str(tmp))
    return _load("mods/progress-band/hooks/fleet_view.py", cut="\nworking, waiting_rows")


def _reply(_m, tmp, text, mp):
    _put(tmp / ".claude/projects/p/s.jsonl", text)
    return _fleet(tmp, mp).last_words("s")[0]


def _desktop(_m, tmp, text, mp):
    _put(tmp / "Library/Application Support/Claude/claude-code-sessions/a/b/local_1.json", text)
    return _fleet(tmp, mp).desktop_id("s")


def _plan_state(m, tmp, text, mp):
    mp.setattr(m, "worktrees", lambda repo: [])
    _put(tmp / "_plans/p/run_state.json", text)
    return m.plan_state(str(tmp), "p")


def _owners(m, tmp, text, _mp):
    _put(tmp / ("a" * 16) / "owner.json", text)
    return list(m._owners(str(tmp)))


def _spend(m, tmp, text, _mp):
    _put(tmp / "example-project-digest-2026-01-01.md", text)
    return [dollars for _day, dollars in m.readings(tmp)]


def _labels(m, tmp, text, _mp):
    _put(tmp / ".claude/sessions/1.json", text)
    return list(m.session_labels(tmp))


def _top(m, _tmp, text, _mp):
    return list(m.parse_top("PID PPID CPU MEM COMMAND\n" + text))


# --- the table -----------------------------------------------------------------------------

def _guard(var):
    """The control's fault: a good row is now refused and reported."""
    return (f"if not isinstance({var}, dict):", f"if isinstance({var}, dict):")


# id: (file, report name, control fault, run, good input, expected, bad inputs)
READERS = {}


def _add(rid, rel, report, fault, run=None, good=GOOD, want=None, bad=ROWS):
    READERS[rid] = (rel, report, fault, run, good, want, bad)


for _rid, _file, _var in (
        ("offer-rate", "2026-09-22-offer-rate", "d"), ("ask-rate", "2026-10-04-ask-rate", "d"),
        ("orchestrator-cost", "2026-11-05-orchestrator-cost", "record"),
        ("agent-poll-cost", "2026-11-06-agent-poll-cost", "o"), ("resume-replay", "2026-11-06-resume-replay", "r"),
        ("rework-cost", "2026-11-06-rework-cost", "r"),
        ("honeytoken-replay", "2026-12-10-honeytoken-placement-replay", "d")):
    _add(_rid, f"docs/worth-adopting/{_file}.py", _rid, _guard(_var))
_add("zsh-abort-rate", "docs/worth-adopting/2026-09-28-zsh-abort-rate.py", "zsh-abort-rate", _guard("ev"),
     _zsh, GOOD.replace('"Read"', '"Bash"'), 1)
_add("compact-turn", "scripts/compact-turn-remeasure.py", "compact-turn-remeasure", _guard("d"),
     lambda m, t, text, mp: len(m.timeline(text.split("\n"))), GOOD, 1)
_add("jev-shadow", "scripts/jev_shadow_compact.py", "jev-shadow", _guard("r"), _jev,
     '{"type":"user","message":{"content":"please fix the failing test"}}', 1)
_add("codex-rollout", "skills/council/scripts/protocol_live.py", "protocol_live", _guard("rec"), _codex,
     '{"type":"turn_context","payload":{"model":"m1"}}', "m1")
_add("mods-scan", "skills/mods/scripts/mod_signals.py", "mod_signals scan", _guard("d"), _mods_scan,
     '{"type":"user","isMeta":true}', 0)
_add("mods-names", "skills/mods/scripts/mod_signals.py", "mod_signals names", _guard("row"),
     lambda m, t, text, mp: m.tool_names(text.split("\n"), ["tool_use"]),
     '{"message":{"content":[{"type":"tool_use","id":"tool_use","name":"Read"}]}}', {"tool_use": "Read"})
_add("digest-sessions", "skills/myusage-self-assessment/scripts/digest_sessions.py", "digest_sessions",
     _guard("row"), lambda m, t, text, mp: list(m._iter_records(_put(t / "t.jsonl", text))), '{"a":1}', [{"a": 1}])
_add("review-failure", "skills/repo-review/scripts/review_clients_failure.py", "review_failure", _guard("obj"),
     lambda m, t, text, mp: m._first_failed_event_line(text),
     '{"type":"error","message":"boom"}', '{"type":"error","message":"boom"}')
_add("probe-reviewer", "skills/ui-craft/scripts/probe_reviewer.py", "probe_reviewer", _guard("ev"),
     lambda m, t, text, mp: m._events(text), '{"a":1}', [{"a": 1}])
_add("fleet-reply", "mods/progress-band/hooks/fleet_view.py", "fleet_view reply", _guard("entry"), _reply,
     '{"type":"assistant","message":{"content":[{"type":"text","text":"Done."}]}}', "Done.")
_add("fleet-app-file", "mods/progress-band/hooks/fleet_view.py", "fleet_view app file",
     ('return d["sessionId"]', "return None"), _desktop, '{"cliSessionId":"s","sessionId":"local_1"}', "local_1",
     FILES)
_add("plan-state", "scripts/worktree_facts.py", "worktree_facts",
     ('if isinstance(retired, dict) and retired.get("at"):', "if False:"), _plan_state,
     '{"retired":{"at":"x"}}', "closed", FILES)
_add("uv-owners", "skills/plan-execute/scripts/uv_merged.py", "uv_merged",
     ("plans.setdefault(plan_dir, []).append(name)", "pass"), _owners, '{"plan_dir":"/x"}', ["/x"],
     {**FILES, "wrong_type": '{"plan_dir": 5}'})
_LEFT = "OpenRouter key/budget cap runway: "
_add("digest-spend", "scripts/fleet/digest_spend.py", "digest_spend",
     ('float(found[1].replace(",", ""))', "0.0"), _spend, _LEFT + "$5.00 remaining", [5.0],
     {"unknown": _LEFT + "$unknown remaining", "wrong_type": _LEFT + "five dollars remaining",
      "continued": _LEFT + "\n$5.00 remaining"})
_add("session-labels", "skills/mac-load-audit/scripts/load_snapshot.py", "load_snapshot session",
     ('labels[int(d["pid"])] =', "_unused ="), _labels, '{"pid":1,"statusUpdatedAt":0}', [1],
     {**FILES, "wrong_type": '{"pid":1,"statusUpdatedAt":"yesterday"}'})
_add("top-rows", "skills/mac-load-audit/scripts/load_snapshot.py", "load_snapshot top",
     ("rows[int(p[0])] =", "_unused ="), _top, "12 1 2.0 10M cmd", [12],
     {"unknown": "12 1 unknown 10M cmd", "wrong_type": "12 1 2,0x 10M cmd", "continued": "12 1 2.0\n10M cmd"})


def _rows():
    for rid, (rel, report, *_rest) in READERS.items():
        for kind in ROWS:
            tail = " an unreadable row" if rid == "digest-spend" else ""  # the file has a second, "page" report
            said = "load_snapshot cut" if (rid, kind) == ("top-rows", "continued") else report
            fault = pytest.mark.planted(rel, f'"{said}: skipped{tail}', f'"{said}: dropped{tail}')
            yield pytest.param(rid, kind, marks=fault, id=f"{rid}-{kind}")


@pytest.mark.parametrize("rid,kind", list(_rows()))
def test_a_broken_input_is_reported(rid, kind, tmp_path, monkeypatch, capsys):
    rel, _report, _fault, run, _good, _want, bad = READERS[rid]
    if run is None:
        out, err = _script(rel, tmp_path, bad[kind], TOO_SMALL.get(rid))
        assert EMPTY[rid] in out, out
    else:
        module = None if rid.startswith("fleet") else _load(rel)
        assert run(module, tmp_path, bad[kind], monkeypatch) == EMPTY[rid]
        err = capsys.readouterr().err
    assert "skipped" in err, err


@pytest.mark.parametrize("rid", [
    pytest.param(rid, marks=pytest.mark.planted(row[0], *row[2]), id=rid) for rid, row in READERS.items()])
def test_a_good_input_is_read_without_a_report(rid, tmp_path, monkeypatch, capsys):
    rel, _report, _fault, run, good, want, _bad = READERS[rid]
    if run is None:
        out, err = _script(rel, tmp_path, good)
        assert not EMPTY[rid] or rid == "ask-rate" or EMPTY[rid] not in out, out  # the good row was counted
    else:
        module = None if rid.startswith("fleet") else _load(rel)
        assert run(module, tmp_path, good, monkeypatch) == want
        err = capsys.readouterr().err
    assert "skipped" not in err, err
