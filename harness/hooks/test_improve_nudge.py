"""Tests for signal-only improve-nudge.py (LEARN-01). Fixtures are frozen."""
from concurrent.futures import ThreadPoolExecutor
import hashlib
import importlib.util
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

HOOK = str(Path(__file__).with_name("improve-nudge.py"))
DAY = 86400

POSITIVE = [
    "no, that's the wrong file",
    "I told you to use the edit clone",
    "that's not what I asked for",
    "you missed the settings entry",
    "it is still failing after your fix",
    "why did you delete that?",
    "that’s not it",
]
NEGATIVE = [
    "don't touch settings.json",
    "stop the dev server after the tests",
    "no worries, continue",
    "run the tests and tell me what fails",
    "deploy to the north region",
    "<command-message>plan-harden</command-message> what went wrong",
    "x" * 690 + " wrong " + "x" * 10,
]


def run(state, mode, stdin, **env):
    e = {k: v for k, v in os.environ.items() if k != "IMPROVE_NUDGE"}
    e.update(HOME=str(state), CODEX_HOME=str(state / ".codex"))
    e.update(IMPROVE_NUDGE_STATE_DIR=str(state), **env)
    r = subprocess.run([sys.executable, HOOK, mode], input=stdin, capture_output=True, text=True, env=e)
    assert r.returncode == 0
    return r.stdout


def prompt(state, sid, text, **extra):
    return run(state, "prompt", json.dumps({"session_id": sid, "prompt": text, **extra}))


def finished(state, sid, cmd, **extra):
    return run(state, "finished", json.dumps({
        "session_id": sid,
        "tool_name": "Bash",
        "tool_input": {"command": cmd},
        **extra,
    }))


def signals(state):
    d = state / "signals"
    if not d.is_dir():
        return []
    return [json.loads(p.read_text(encoding="utf-8")) for p in sorted(d.glob("*.json"))]


def fired(state):
    p = state / "fired.log"
    return len(p.read_text().splitlines()) if p.exists() else 0


def age(path, days):
    t = time.time() - days * DAY
    os.utime(path, (t, t))


def test_hidden_live_contract_exports_pushback_and_corr():
    spec = importlib.util.spec_from_file_location("improve_nudge_contract", HOOK)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert callable(mod._is_pushback)
    assert hasattr(mod, "CORR")
    assert all(mod._is_pushback(t) for t in POSITIVE)
    assert all(not mod._is_pushback(t) for t in NEGATIVE)


def test_prompt_emits_untrusted_signal_without_stdout_offer(tmp_path):
    outs = [prompt(tmp_path, "s1", t, task_id="task-1", revision="rev-1") for t in POSITIVE[:3]]
    assert outs == ["", "", ""]
    sigs = signals(tmp_path)
    assert len(sigs) == 3
    assert all(s["trusted"] is False and s["kind"] == "prompt_correction" for s in sigs)
    assert all(s["source"] == "hook:prompt" and s["task_id"] == "task-1" for s in sigs)
    assert fired(tmp_path) == 0


def test_all_positive_fixtures_emit_signal(tmp_path):
    for i, t in enumerate(POSITIVE):
        assert prompt(tmp_path, f"p{i}", t) == ""
    sigs = signals(tmp_path)
    assert len(sigs) == len(POSITIVE)


def test_negative_fixtures_never_emit_signal(tmp_path):
    for _ in range(2):
        for t in NEGATIVE:
            assert prompt(tmp_path, "neg", t) == ""
    assert signals(tmp_path) == []
    assert fired(tmp_path) == 0


def test_stamp_seed_missing_stamp_is_silent_and_created(tmp_path):
    assert run(tmp_path, "session-start", "") == ""
    assert (tmp_path / "last-full-scope").exists() and fired(tmp_path) == 0


def test_stamp_throttle_stale_prints_once_then_throttled(tmp_path):
    (tmp_path / "last-full-scope").touch()
    age(tmp_path / "last-full-scope", 31)
    assert run(tmp_path, "session-start", "").startswith("improve-nudge: no full-scope")
    assert fired(tmp_path) == 1
    assert run(tmp_path, "session-start", "") == ""
    age(tmp_path / "last-start-nudge", 8)
    assert run(tmp_path, "session-start", "") != ""
    assert fired(tmp_path) == 2


def test_fresh_stamp_prints_nothing(tmp_path):
    (tmp_path / "last-full-scope").touch()
    age(tmp_path / "last-full-scope", 5)
    assert run(tmp_path, "session-start", "") == ""
    assert fired(tmp_path) == 0


def test_session_ids_differing_outside_safe_chars_stay_separate(tmp_path):
    prompt(tmp_path, "a/b", POSITIVE[0])
    prompt(tmp_path, "a:b", POSITIVE[0])
    hashes = {s["session_hash"] for s in signals(tmp_path)}
    assert len(hashes) == 2


@pytest.mark.parametrize("stdin", [
    "not json",
    "[]",
    '"str"',
    '{"session_id":"s","prompt":5}',
    '{"session_id":"","prompt":"you missed it"}',
    '{"session_id":7,"prompt":"you missed it"}',
    "",
])
def test_malformed_input_silent_in_prompt_mode(tmp_path, stdin):
    assert run(tmp_path, "prompt", stdin) == ""
    assert signals(tmp_path) == []


def test_session_start_same_with_or_without_stdin(tmp_path):
    outs = []
    for i, stdin in enumerate(["", "garbage", "[]", json.dumps({"session_id": "x"})]):
        d = tmp_path / str(i)
        d.mkdir()
        (d / "last-full-scope").touch()
        age(d / "last-full-scope", 40)
        outs.append(run(d, "session-start", stdin))
    assert len(set(outs)) == 1 and outs[0] != ""


def test_kill_switches_disable_prompt_and_finished(tmp_path):
    assert run(tmp_path, "prompt", json.dumps({"session_id": "k", "prompt": POSITIVE[0]}), IMPROVE_NUDGE="off") == ""
    assert run(tmp_path, "finished", json.dumps({
        "session_id": "k",
        "tool_input": {"command": "git push"},
    }), IMPROVE_NUDGE="off") == ""
    assert signals(tmp_path) == []
    (tmp_path / "DISABLED").touch()
    assert prompt(tmp_path, "k2", POSITIVE[0]) == ""
    assert finished(tmp_path, "k2", "git push") == ""
    assert signals(tmp_path) == []


def test_old_signal_files_pruned(tmp_path):
    prompt(tmp_path, "old", POSITIVE[0])
    f = next((tmp_path / "signals").iterdir())
    age(f, 15)
    prompt(tmp_path, "other", POSITIVE[1])
    assert not f.exists()


@pytest.mark.parametrize("cmd", [
    "git push -u origin HEAD",
    "git -C ~/your-private-harness push",
    "~/.claude/scripts/gearbox deploy",
    "gh pr merge 61 --squash",
    "gh release create v1.2",
    "uv publish",
    "cd x && ./deploy.sh prod",
    ".venv/bin/python tools/publish_public.py v0.20.49 --confirm pypi",
    "git status; git push",
])
def test_finished_command_emits_untrusted_signal_only(tmp_path, cmd):
    out = finished(tmp_path, "f1", cmd, task_id="task-a", revision="rev-a")
    assert out == ""
    sigs = signals(tmp_path)
    assert len(sigs) == 1
    assert sigs[0]["trusted"] is False
    assert sigs[0]["intent_only"] is True
    assert sigs[0]["kind"] == "completion_intent"
    assert not (tmp_path / "digests").exists()
    assert not (tmp_path / "sessions").exists()
    assert fired(tmp_path) == 0


@pytest.mark.parametrize("cmd", [
    "git status",
    "git commit -m 'push the fix'",
    "echo deploy",
    "git log | grep push",
    "grep -n docker deploy.sh",
    "tools/release.py bump patch",
    "command grep -n -E 'log|gh pr merge' f.py",
    'rg "git push" docs',
])
def test_other_commands_are_silent(tmp_path, cmd):
    assert finished(tmp_path, "f2", cmd) == ""
    assert signals(tmp_path) == []
    assert fired(tmp_path) == 0


def test_child_subagent_is_silent_in_prompt_and_finished(tmp_path):
    assert prompt(tmp_path, "f3", POSITIVE[0], agent_id="a1") == ""
    assert finished(tmp_path, "f3", "git push", agent_id="a1") == ""
    assert signals(tmp_path) == []


def test_dry_run_and_help_do_not_block_later_real_push(tmp_path):
    assert finished(tmp_path, "dr1", "git push --dry-run", task_id="t1", revision="r1") == ""
    assert finished(tmp_path, "dr1", "git push -vn", task_id="t1", revision="r1") == ""
    assert finished(tmp_path, "dr1", 'git push "--dry-run"', task_id="t1", revision="r1") == ""
    assert finished(tmp_path, "dr1", "git push --dry-run; echo done", task_id="t1", revision="r1") == ""
    assert finished(tmp_path, "dr1", "git push --help", task_id="t1", revision="r1") == ""
    assert finished(tmp_path, "dr1", "git push origin main", task_id="t1", revision="r1") == ""
    sigs = signals(tmp_path)
    assert len(sigs) == 6
    assert all(s["dry_run_hint"] is True for s in sigs[:4])
    assert sigs[4]["help_hint"] is True
    assert sigs[5]["dry_run_hint"] is False and sigs[5]["help_hint"] is False


def test_prune_bounds_directory_enumeration(tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location("improve_nudge_prune", HOOK)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    seen = 0

    class _FakeEntry:
        def __init__(self, idx: int):
            self.name = f"sig-{idx}.json"
            self.path = str(tmp_path / self.name)

        def stat(self, *, follow_symlinks: bool = True):
            return os.stat_result((0, 0, 0, 0, 0, 0, 10, 0, time.time(), 0))

    class _CountingScanDir:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def __iter__(self):
            nonlocal seen
            for i in range(500):
                seen += 1
                yield _FakeEntry(i)

    monkeypatch.setattr(mod.os, "scandir", lambda _folder: _CountingScanDir())
    mod._prune(tmp_path)
    monkeypatch.undo()  # pytest removes tmp_path after this test, and that needs the real scandir
    assert seen == mod.MAX_PRUNE_SCAN


def test_command_matchers_stay_linear_on_pathological_inputs():
    spec = importlib.util.spec_from_file_location("improve_nudge_linear", HOOK)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    adversarial = [
        "git " + "-c " * 120 + "status",
        ";a" * 2000,
        "; " * 2000,
        ";" * 4000,
        "( " * 2000,
    ]
    for sample in adversarial:
        # Best of 3: one pause (a full garbage collection in a large test process takes about 0.25 s)
        # failed this twice for work of 0.013 s. A slow matcher is slow all 3 times.
        times = []
        for _ in range(3):
            t0 = time.process_time()
            assert mod._is_finishing_command(sample) is False
            assert mod._has_dry_run_hint(sample) is False
            assert mod._has_help_hint(sample) is False
            times.append(time.process_time() - t0)
        assert min(times) < 0.25, times


@pytest.mark.parametrize("cmd,want_finish,want_dry,want_help", [
    ("env git push -n", True, True, False),
    ("env -i FOO=1 git push -n", True, True, False),
    ("env DRY_RUN=1 git push origin main", True, True, False),
    ("command git push -n", True, True, False),
    ("command -p git push -vn", True, True, False),
    ('bash -c "git push -n"', True, True, False),
    ("command -v git push", False, False, False),
    ("sudo -n git push origin main", True, False, False),
    ("nice -n 10 git push origin main", True, False, False),
    ("git push -onotify origin main", True, False, False),
    ("git push -o notify origin main", True, False, False),
    ("git push -vonotify origin main", True, False, False),
    ("git push -o -n origin main", True, False, False),
    ("git push --push-option -n origin main", True, False, False),
    ("git push -o ci.skip=on origin main", True, False, False),
    ("git push -o -h origin main", True, False, False),
    ("git push --no-dry-run origin main", True, False, False),
    ("git push -- -n", True, False, False),
    ("git push -n -onotify origin main", True, True, False),
    ("git push -no notify origin main", True, True, False),
    ("if git push -n; then echo done; fi", True, True, False),
    ("git push 2>&1 -n", True, True, False),
    ("2>&1 git push -n", True, True, False),
    ("git 2>&1 push -n", True, True, False),
    ("git push >/dev/null 2>&1 -n", True, True, False),
    ("git push &>/dev/null -n", True, True, False),
    ('git push ">" -n', True, True, False),
    ('git push -o ">&" -n', True, True, False),
    ("git push > -n origin main", True, False, False),
    ("git push origin main 2>&1", True, False, False),
    ("if git push origin main; then echo done; fi", True, False, False),
    ("git push -q 2>&1 | tail -n 20", True, False, False),
    ("git push -n 2>&1 | tail -n 20", True, True, False),
    ("git push --dry", True, True, False),
    ("git push --dry --no-dry", True, False, False),
    ("git push $'-n'", True, True, False),
    ("git push $'\\x2dn'", True, True, False),
    ("env -iu HOME git push -n", True, True, False),
    ("env -uS git push -n", True, True, False),
    ('env -iS"git push -n"', True, True, False),
    ("sudo -nu root git push -n", True, True, False),
    ('bash -euo pipefail -c "git push 2>&1 -n"', True, True, False),
    ("export DRY_RUN=1; git push origin main", True, True, False),
    ("export DRY_RUN=1; unset DRY_RUN; git push origin main", True, False, False),
    ("git --version push", False, False, True),
    ("git -v push", False, False, True),
    ("{ git push -n; }", True, True, False),
    ("if ! git push -n; then echo fail; fi", True, True, False),
    ("while git push -n; do break; done", True, True, False),
    ("case a in a) git push -n;; esac", True, True, False),
])
def test_wrapper_and_git_option_value_parsing(cmd, want_finish, want_dry, want_help):
    spec = importlib.util.spec_from_file_location("improve_nudge_opts", HOOK)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    assert mod._is_finishing_command(cmd) is want_finish
    assert mod._has_dry_run_hint(cmd) is want_dry
    assert mod._has_help_hint(cmd) is want_help


@pytest.mark.parametrize("cmd", [
    "FLAG=-n; git push $FLAG",
    "git push $(echo -n)",
    "git push `echo -n`",
    'bash -c \'git push "$@"\' _ -n',
    'echo "git push -n" | sh',
    'bash <<< "git push -n"',
    'eval "git push -n"',
    "xargs git push -n",
    'git -c alias.p="push -n" p',
    'git push "unterminated',
    'bash -c \'bash -c "bash -c \\"git push -n\\""\'',
    "gp() { git push -n; }; gp",
])
def test_opaque_shell_forms_flagged_fail_closed(cmd):
    spec = importlib.util.spec_from_file_location("improve_nudge_opaque", HOOK)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    assert mod.analyze_command(cmd).opaque is True


def test_legacy_finished_marker_never_consulted_or_consumed(tmp_path):
    sid = "legacy-1"
    h = hashlib.sha256(sid.encode("utf-8")).hexdigest()
    legacy = tmp_path / "sessions" / f"{h}.finished"
    legacy.parent.mkdir(parents=True)
    legacy.write_text("legacy marker", encoding="utf-8")
    assert finished(tmp_path, sid, "git push origin main", task_id="t1", revision="r1") == ""
    assert legacy.exists() and legacy.read_text(encoding="utf-8") == "legacy marker"
    assert len(signals(tmp_path)) == 1


def test_finished_never_reads_transcript_or_creates_digest(tmp_path):
    tp = tmp_path / "missing-or-unreadable.jsonl"
    assert finished(tmp_path, "pv1", "git push", transcript_path=str(tp)) == ""
    assert not (tmp_path / "digests").exists()
    assert len(signals(tmp_path)) == 1


@pytest.mark.parametrize("stdin", ["", "not json", "[]", '{"session_id": "x", "tool_input": "git push"}'])
def test_malformed_input_silent_in_finished_mode(tmp_path, stdin):
    assert run(tmp_path, "finished", stdin) == ""
    assert signals(tmp_path) == []


@pytest.fixture
def codex_skill(tmp_path):
    skill = tmp_path / ".agents/skills/improve-harness/SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text("test skill")
    return skill


def test_codex_missing_skill_is_quiet(tmp_path):
    assert finished(tmp_path, "cx0", "git push", turn_id="t") == ""
    assert prompt(tmp_path, "cx0", POSITIVE[0], turn_id="t") == ""
    assert signals(tmp_path) == []


def test_codex_port_respects_disable_by_name_and_path(tmp_path):
    skill = tmp_path / ".codex/skills/improve-harness/SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text("test port")
    for selector in ('name = "improve-harness"', f'path = "{skill}"'):
        config = tmp_path / ".codex/config.toml"
        config.write_text(f"[[skills.config]]\n{selector}\nenabled = false\n")
        assert finished(tmp_path, "disabled", "git push", turn_id="t") == ""
        assert signals(tmp_path) == []
    config.write_text("")
    assert finished(tmp_path, "enabled", "git push", turn_id="t") == ""
    sigs = signals(tmp_path)
    assert len(sigs) == 1 and sigs[0]["client"] == "codex"


def test_codex_disabled_skill_is_quiet(tmp_path, codex_skill):
    config = tmp_path / ".codex/config.toml"
    config.parent.mkdir()
    config.write_text(f'[[skills.config]]\npath = "{codex_skill}"\nenabled = false\n')
    assert finished(tmp_path, "cx0", "git push", turn_id="t") == ""
    assert signals(tmp_path) == []
    assert finished(tmp_path, "claude", "git push") == ""
    assert len(signals(tmp_path)) == 1 and signals(tmp_path)[0]["client"] == "claude"


def test_codex_command_found_when_tool_input_has_no_command_key(tmp_path, codex_skill):
    out = run(tmp_path, "finished", json.dumps({
        "session_id": "cx2",
        "turn_id": "t",
        "tool_input": {"cmd": "git push origin main"},
    }))
    assert out == ""
    sigs = signals(tmp_path)
    assert len(sigs) == 1 and sigs[0]["client"] == "codex"


def test_concurrent_finished_signals_do_not_clobber(tmp_path):
    with ThreadPoolExecutor(max_workers=6) as pool:
        futs = [
            pool.submit(finished, tmp_path, f"conc-{i}", "git push origin main", task_id=f"t{i}", revision="r1")
            for i in range(6)
        ]
        assert all(f.result() == "" for f in futs)
    assert len(signals(tmp_path)) == 6


def test_digest_cap_keeps_both_ends(tmp_path):
    sys.path.insert(0, str(Path(HOOK).resolve().parent.parent / "scripts"))
    from improve_digest import condense

    p = tmp_path / "long.jsonl"
    p.write_text("\n".join(json.dumps({"type": "user", "message": {"content": f"line {i} " + "x" * 50}}) for i in range(200)))
    digest, ran, _ = condense(str(p), cap=3000)
    assert not ran and "line 0 " in digest and "line 199 " in digest and "[... middle cut ...]" in digest


def test_codex_digest_ignores_printed_examples(tmp_path):
    sys.path.insert(0, str(Path(HOOK).resolve().parent.parent / "scripts"))
    from improve_digest import condense

    log = tmp_path / "codex.jsonl"
    example = '{"exit_code":1,"output":"example"}'
    blocks = [{"type": "input_text", "text": text} for text in (
        "Example: " + example,
        json.dumps({"exit_code": 0, "output": example}),
        '{"exit_code":',
    )]
    failure = {"exit_code": 1, "output": "real failure"}
    outputs = [
        blocks,
        {"exit_code": 0, "output": example},
        json.dumps(failure),
        [*blocks, {"type": "input_text", "text": json.dumps({"status": "fulfilled", "value": failure})}],
    ]
    log.write_text("\n".join(
        json.dumps({"type": "response_item", "payload": {"type": "function_call_output", "output": out}})
        for out in outputs
    ))
    errors = condense(str(log)).text
    assert errors.count("TOOL ERROR:") == 2 and errors.count("real failure") == 2 and "example" not in errors
