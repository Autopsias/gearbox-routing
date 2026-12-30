"""Tests for codex_supervised.py — resume targets the captured thread, never --last.

Run: pytest scripts/test_codex_supervised.py -q  (from ~/.claude)
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import codex_supervised as cs  # noqa: E402

TID = "019fcd38-a476-7241-8b06-41b5ed15e86f"
FLAGS = ["--json", "-o", "out.md"]


def test_thread_id_parsed_from_real_event_shape(tmp_path):
    log = tmp_path / "run.jsonl"
    log.write_bytes(
        b'{"type":"thread.started","thread_id":"' + TID.encode() + b'"}\n'
        b'{"type":"turn.started"}\n'
    )
    assert cs.thread_id_from_log(log) == TID


def test_thread_id_none_when_no_session_started(tmp_path):
    log = tmp_path / "run.jsonl"
    log.write_bytes(b'{"type":"turn.started"}\n[codex] noise line, not json\n')
    assert cs.thread_id_from_log(log) is None
    assert cs.thread_id_from_log(tmp_path / "missing.jsonl") is None


def test_first_attempt_is_fresh_exec():
    argv, mode = cs.attempt_argv(1, FLAGS, None)
    assert mode == "fresh"
    assert argv[:2] == ["codex", "exec"] and argv[-1] == "-"


def test_retry_resumes_by_explicit_id_never_last():
    argv, mode = cs.attempt_argv(2, FLAGS, TID)
    assert mode == "resume"
    assert argv[:4] == ["codex", "exec", "resume", TID]
    assert "--last" not in argv


def test_retry_without_id_restarts_fresh_instead_of_last():
    argv, mode = cs.attempt_argv(2, FLAGS, None)
    assert mode == "fresh"
    assert "--last" not in argv and "resume" not in argv


def test_both_attempt_paths_turn_off_the_ref_plans_write_server():
    from argparse import Namespace
    a = Namespace(sandbox="read-only", idle_timeout=600, model="gpt-6.2-sol", effort="medium",
                  service_tier="fast")
    flags = cs.build_flags(a, "out.md")
    for n, tid in ((1, None), (2, TID)):
        argv, _ = cs.attempt_argv(n, flags, tid)
        i = argv.index(cs.NO_REF_PLANS_WRITES[1])
        assert argv[i - 1] == "-c" and "enabled=false" in argv[i]
    assert 'sandbox_mode="read-only"' in flags and "model_reasoning_effort=medium" in flags
    assert 'service_tier="fast"' in flags
    a.service_tier = None  # default: no tier is sent
    assert not any("service_tier" in f for f in cs.build_flags(a, "out.md"))


def test_flags_omit_stream_idle_timeout_key():
    # codex-cli 0.176.0 exits "unknown configuration field `stream_idle_timeout_ms`" on this -c key.
    from argparse import Namespace
    a = Namespace(sandbox="read-only", idle_timeout=600, model="gpt-6.2-sol", effort="medium",
                  service_tier="fast")
    assert not any("stream_idle_timeout_ms" in f for f in cs.build_flags(a, "out.md"))


def test_review_does_not_inherit_fast_on_start_or_resume():
    from argparse import Namespace

    args = Namespace(sandbox="read-only", model="gpt-6.3-astra", effort="medium", service_tier="fast")
    for n, tid in ((1, None), (2, TID)):
        argv, _ = cs.attempt_argv(n, cs.build_flags(args, "out.md"), tid)
        assert "--ignore-user-config" in argv and "--ignore-rules" in argv
        assert "model_reasoning_effort=medium" in argv and args.model in argv
        assert not any("service_tier" in arg for arg in argv)


def test_review_commands_follow_the_routing_policy():
    import re

    root = Path(__file__).resolve().parents[1]
    policy = (root / "model-routing.yaml").read_text().split("codex_peer:", 1)[1]
    settings = dict(re.findall(r"^    review_(\w+): (\S+)", policy, re.M))
    assert settings == {"model": "gpt-6.3-astra", "effort": "medium", "fast": "false"}
    instructions = (root / "CLAUDE.md").read_text().splitlines()
    instruction, = (line for line in instructions if "/adversarial-review" in line)
    assert "codex_peer.lane" in instruction
    assert f"/adversarial-review` ({settings['effort']})" in instruction
    assert "Fast off" in instruction
    for name in ("commands/adversarial-review.md", "references/adversarial-review/plan-revision-and-verify-loop.md",
                 "skills/memo-loop/references/critique.md", "skills/memo-loop/codex/references/codex-transport.md",
                 "skills/plan-harden/codex/SKILL.md", "skills/ui-craft/scripts/codex_review.sh"):
        body = (root / name).read_text()
        assert settings["model"] in body and "service-tier fast" not in body and "service_tier=" not in body, name
        assert "--effort medium" in body or "model_reasoning_effort=medium" in body, name


def test_a_relative_out_path_is_read_from_the_callers_folder(tmp_path, monkeypatch, capsys):
    """2026-12-22: codex wrote a relative --out inside --cwd, so a PASS was retried 3 times and reported failed."""
    caller, repo, fake_bin = (tmp_path / n for n in ("caller", "repo", "bin"))
    for folder in (caller, repo, fake_bin):
        folder.mkdir()
    (caller / "in.md").write_text("review", encoding="utf-8")
    codex = fake_bin / "codex"
    codex.write_text('#!/bin/sh\ncat >/dev/null\nwhile [ "$1" != "-o" ]; do shift; done\nprintf PASS > "$2"\n', encoding="utf-8")
    codex.chmod(0o755)
    monkeypatch.setenv("PATH", str(fake_bin), prepend=":")
    monkeypatch.chdir(caller)
    monkeypatch.setattr(cs, "POLL_S", 0.05)
    monkeypatch.setattr(sys, "argv", ["cs", "--prompt-file", "in.md", "--out", "out.md", "--cwd", str(repo)])

    assert cs.main() == 0
    assert '"attempt": 2' not in capsys.readouterr().out
    assert (caller / "out.md").read_text(encoding="utf-8") == "PASS"
    assert list(repo.iterdir()) == []
