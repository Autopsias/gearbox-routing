#!/usr/bin/env python3
"""Skill discovery, rubric, external-invocation, and end-to-end mirror tests for /council (S04)."""
from __future__ import annotations

import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent
SKILL_DIR = SCRIPT_DIR.parent
REPO_ROOT = SKILL_DIR.parents[1]
SYNC_SCRIPTS = REPO_ROOT / "skills" / "codex-skill-sync" / "scripts"
COUNCIL_SKILL_MD = SKILL_DIR / "SKILL.md"


def _copy_council_into(dest_skill_dir: Path, *, include_skill_md: bool = True) -> None:
    dest_skill_dir.mkdir(parents=True, exist_ok=True)
    if include_skill_md:
        shutil.copy2(COUNCIL_SKILL_MD, dest_skill_dir / "SKILL.md")
    scripts_dst = dest_skill_dir / "scripts"
    scripts_dst.mkdir(parents=True, exist_ok=True)
    for py_file in SCRIPT_DIR.glob("*.py"):
        if py_file.name.startswith("test_"):
            continue
        shutil.copy2(py_file, scripts_dst / py_file.name)


def _setup_temp_home(tmp_path: Path, *, include_council: bool) -> Path:
    home = tmp_path.resolve()
    cd = home / ".claude"
    glm = home / ".claude-glm"
    agy = home / ".gemini" / "config"
    (cd / "rules").mkdir(parents=True, exist_ok=True)
    (cd / "skills").mkdir(parents=True, exist_ok=True)
    (cd / "commands").mkdir(parents=True, exist_ok=True)
    (cd / "agents").mkdir(parents=True, exist_ok=True)
    (cd / "references").mkdir(parents=True, exist_ok=True)
    (cd / "CLAUDE.md").write_text("# Shared\n", encoding="utf-8")
    (cd / "rules" / "shared.md").write_text("Always verify.\n", encoding="utf-8")
    shutil.copy2(REPO_ROOT / "model-routing.yaml", cd / "model-routing.yaml")
    pe_dst = cd / "skills" / "plan-execute" / "scripts"
    pe_dst.mkdir(parents=True, exist_ok=True)
    for py_mod in (REPO_ROOT / "skills" / "plan-execute" / "scripts").glob("*.py"):
        if not py_mod.name.startswith("test_"):
            shutil.copy2(py_mod, pe_dst / py_mod.name)
    (cd / "skills" / "demo").mkdir(parents=True, exist_ok=True)
    (cd / "skills" / "demo" / "SKILL.md").write_text("---\nname: demo\ndescription: Demo skill\n---\nDemo\n", encoding="utf-8")
    if include_council:
        _copy_council_into(cd / "skills" / "council", include_skill_md=True)

    sync_dst = cd / "skills" / "codex-skill-sync" / "scripts"
    sync_dst.mkdir(parents=True, exist_ok=True)
    for name in ("sync_from_claude.py", "sync_clients.py"):
        shutil.copy2(SYNC_SCRIPTS / name, sync_dst / name)

    (cd / "scripts").mkdir(parents=True, exist_ok=True)
    pyres = cd / "scripts" / "pyres"
    pyres.write_text(f"#!/bin/sh\nprintf '%s\\n' '{sys.executable}'\n", encoding="utf-8")
    pyres.chmod(0o755)

    glm.mkdir(parents=True, exist_ok=True)
    (glm / "CLAUDE.md").write_text("@~/.claude/CLAUDE.md\n", encoding="utf-8")
    (glm / "rules").symlink_to(cd / "rules")

    agy.mkdir(parents=True, exist_ok=True)
    (agy / "AGENTS.md").symlink_to(cd / "CLAUDE.md")
    (agy / "skills.json").write_text('{"entries": [{"path": "../../.claude/skills"}]}', encoding="utf-8")

    clean_env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    subprocess.run(["git", "init", "-q"], cwd=cd, check=True, env=clean_env)
    subprocess.run(["git", "add", "skills", "commands", "references", "agents", "model-routing.yaml", "scripts"], cwd=cd, check=True, env=clean_env)
    return home


def _sync_env(home: Path) -> dict[str, str]:
    return {
        "HOME": str(home),
        "PATH": os.defpath,
        "CLAUDE_DIR": str(home / ".claude"),
        "GEARBOX_AGENT_SKILLS": str(home / ".agents" / "skills"),
        "GEARBOX_CODEX_SKILLS": str(home / ".codex" / "skills"),
    }


def _run_sync(home: Path) -> None:
    env = _sync_env(home)
    p1 = subprocess.run(
        [sys.executable, str(home / ".claude" / "skills" / "codex-skill-sync" / "scripts" / "sync_from_claude.py"), "--apply"],
        capture_output=True, text=True, env=env, check=False,
    )
    assert p1.returncode == 0, p1.stdout + p1.stderr
    p2 = subprocess.run(
        [sys.executable, str(home / ".claude" / "skills" / "codex-skill-sync" / "scripts" / "sync_clients.py"), "--apply"],
        capture_output=True, text=True, env=env, check=False,
    )
    assert p2.returncode == 0, p2.stdout + p2.stderr


def test_discovery_across_client_roots_and_failing_control(tmp_path: Path) -> None:
    # Positive: canonical skill present -> discovered in Claude, Codex mirror, GLM, and Antigravity.
    pos_home = _setup_temp_home(tmp_path / "with_skill", include_council=True)
    _run_sync(pos_home)

    assert (pos_home / ".claude" / "skills" / "council" / "SKILL.md").is_file()
    codex_mirror = pos_home / ".agents" / "skills" / "council" / "SKILL.md"
    assert codex_mirror.is_file()
    codex_text = codex_mirror.read_text(encoding="utf-8")
    assert "<!-- codex-skill-sync source=" in codex_text
    assert "## Codex Adaptation" in codex_text
    assert (pos_home / ".agents" / "skills" / "council" / "scripts" / "council.py").is_file()
    assert (pos_home / ".claude-glm" / "skills" / "council" / "SKILL.md").read_bytes() == COUNCIL_SKILL_MD.read_bytes()
    assert (pos_home / ".claude-glm" / "skills" / "council" / "scripts" / "council.py").is_file()

    # Antigravity wrapper fallback when skills.json does not import ~/.claude/skills.
    (pos_home / ".gemini" / "config" / "skills.json").write_text('{"entries": []}', encoding="utf-8")
    _run_sync(pos_home)
    agy_wrapper = pos_home / ".gemini" / "config" / "skills" / "council" / "SKILL.md"
    assert agy_wrapper.is_file()
    assert "~/.claude/skills/council/SKILL.md" in agy_wrapper.read_text(encoding="utf-8")

    # Failing control: omit council skill -> absent from every client root.
    neg_home = _setup_temp_home(tmp_path / "without_skill", include_council=False)
    _run_sync(neg_home)
    assert not (neg_home / ".claude" / "skills" / "council" / "SKILL.md").exists()
    assert not (neg_home / ".agents" / "skills" / "council" / "SKILL.md").exists()
    assert not (neg_home / ".claude-glm" / "skills" / "council" / "SKILL.md").exists()
    assert not (neg_home / ".gemini" / "config" / "skills" / "council" / "SKILL.md").exists()


def test_documented_commands_from_outside_source_checkout(tmp_path: Path) -> None:
    home = _setup_temp_home(tmp_path / "home", include_council=True)
    _run_sync(home)
    installed_council = home / ".claude" / "skills" / "council" / "scripts" / "council.py"
    external_cwd = tmp_path / "outside_cwd"
    external_cwd.mkdir()
    external_proj = tmp_path / "external_proj"
    external_proj.mkdir()
    state_root = tmp_path / "priv_state"
    state_root.mkdir(mode=0o700)
    os.chmod(state_root, 0o700)

    # Preview command from outside checkout -> 0 provider calls.
    p_prev = subprocess.run(
        [sys.executable, str(installed_council), "--repo-root", str(external_proj), "--brief", "Compare SQLite and Postgres."],
        cwd=external_cwd, capture_output=True, text=True, check=False,
    )
    assert p_prev.returncode == 0, p_prev.stderr
    prev_data = json.loads(p_prev.stdout)
    assert prev_data["mode"] == "preview"
    assert prev_data["providers_called"] == 0

    # Report command from outside checkout -> 0 provider calls, empty report.
    p_rep = subprocess.run(
        [sys.executable, str(installed_council), "report", "--state-root", str(state_root)],
        cwd=external_cwd, capture_output=True, text=True, check=False,
    )
    assert p_rep.returncode == 0, p_rep.stderr
    rep_data = json.loads(p_rep.stdout)
    assert rep_data["mode"] == "report"
    assert rep_data["empty"] is True
    assert rep_data["providers_called"] == 0


def test_skill_quality_rubric_17_criteria_and_router_size() -> None:
    text = COUNCIL_SKILL_MD.read_text(encoding="utf-8")
    lines = text.splitlines()
    assert text.startswith("---\n")
    _, fm_raw, body = text.split("---", 2)

    # T1: model-invocable for SSOT-governed policy-auto one-shots (manual modes still require explicit consent)
    assert "disable-model-invocation: true" not in fm_raw
    # T2: description states what + when in third person with concrete trigger phrases
    assert "description:" in fm_raw
    assert "/council" in fm_raw and "$council" in fm_raw
    assert "policy-auto" in fm_raw and "council_auto_policy" in fm_raw
    assert "Helps with" not in fm_raw
    # T3: stale model_council.py disclaimers removed; documents policy-auto, same-UID non-goal, and cross-client parity
    assert "model_council.py" not in text
    assert "council_auto_policy:" in body and "same-UID" in body
    assert all(client in body for client in ("Claude Code", "Codex", "Antigravity", "GLM"))
    sibling_names = [
        p.parent.name for p in (REPO_ROOT / "skills").glob("*/SKILL.md") if p != COUNCIL_SKILL_MD
    ]
    assert "council" not in sibling_names
    # T4: naming compliance
    m_name = re.search(r"^name:\s*([a-z0-9-]+)\s*$", fm_raw, re.M)
    assert m_name is not None and m_name.group(1) == "council"
    assert len(m_name.group(1)) <= 64 and "claude" not in m_name.group(1) and "anthropic" not in m_name.group(1)

    # S1-S4: under 300 lines, structured steps + examples inline, no dangling nested refs
    assert len(lines) < 300
    assert "## Client invocation" in body and "## Hard boundaries" in body and "## Step-by-step examples" in body

    # G1-G5: consistent terminology, calibrated MUST/NEVER, blind independence, checklist, failure contract
    assert "- [ ] 1." in body and "- [ ] 7." in body
    assert "MUST" in body and "NEVER" in body
    assert "Agreement alone" in body or "agreement alone" in body
    assert "--reconcile" in body

    # P1-P4: points to installed script (--help for full flags), no duplicated flag table
    assert "~/.claude/skills/council/scripts/council.py" in body
    assert "--help" in body

    # Thin CLI router size guard (< 400 lines)
    council_lines = (SCRIPT_DIR / "council.py").read_text(encoding="utf-8").splitlines()
    assert len(council_lines) < 400, f"council.py has {len(council_lines)} lines (must stay < 400)"


def _write_room_guest_double(path: Path, *, guest: str, sid: str, model: str, orig_ans: str, follow_ans: str, debate_ans: str, build_payload: dict[str, Any]) -> str:
    src = f"""#!{sys.executable}
import json, sys
from pathlib import Path
argv = sys.argv[1:]
prompt = sys.stdin.read()
if "=== APPROVED BRIEF ===" in prompt or "Return ONLY a strict JSON object" in prompt:
    ans = json.dumps({build_payload!r})
elif "Debate round" in prompt:
    ans = {debate_ans!r}
elif "FOLLOW_UP_MARKER" in prompt:
    ans = {follow_ans!r}
else:
    ans = {orig_ans!r}
if {guest!r} == "claude":
    print(json.dumps({{
        "type": "result", "subtype": "success", "is_error": False,
        "session_id": {sid!r}, "result": ans,
        "modelUsage": {{{model!r}: {{"inputTokens": 1, "outputTokens": 1}}}},
    }}))
else:
    if "-o" in argv:
        Path(argv[argv.index("-o") + 1]).write_text(ans, encoding="utf-8")
    events = [
        {{"type": "thread.started", "thread_id": {sid!r}, "model": {model!r}}},
        {{"type": "turn.started", "thread_id": {sid!r}, "turn_id": "t1"}},
        {{"type": "item.completed", "thread_id": {sid!r}, "turn_id": "t1", "item": {{"id": "i1", "type": "agent_message", "text": ans, "model": {model!r}}}}},
        {{"type": "turn.completed", "thread_id": {sid!r}, "turn_id": "t1", "model": {model!r}}},
    ]
    print("\\n".join(json.dumps(e) for e in events))
"""
    path.write_text(src, encoding="utf-8")
    os.chmod(path, 0o700)
    return str(path)


def _setup_mirror_room_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> tuple[Any, Path, Path, Path, str, str, str, str]:
    home = _setup_temp_home(tmp_path / "home", include_council=True)
    _run_sync(home)
    mirror_scripts = home / ".agents" / "skills" / "council" / "scripts"
    mirror_council_py = mirror_scripts / "council.py"
    assert mirror_council_py.is_file()

    monkeypatch.setenv("CLAUDE_DIR", str(home / ".claude"))
    monkeypatch.syspath_prepend(str(mirror_scripts))
    for mod_name in ("providers", "protocol", "proc_runner", "room_state", "room", "resume", "follow", "candidate_validate", "candidate", "evidence", "council_outcomes"):
        monkeypatch.delitem(sys.modules, mod_name, raising=False)
    spec = importlib.util.spec_from_file_location("installed_mirror_council", mirror_council_py)
    assert spec is not None and spec.loader is not None
    mirror_council = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mirror_council)

    proj = tmp_path / "public_proj"
    proj.mkdir()
    (proj / "config.txt").write_text("mode=default\n", encoding="utf-8")
    state_root = tmp_path / "rooms_state"
    state_root.mkdir(mode=0o700)
    os.chmod(state_root, 0o700)
    doubles_dir = tmp_path / "doubles"
    doubles_dir.mkdir()

    claude_orig = "CLAUDE_ORIGINAL: Keep single-file SQLite."
    codex_orig = "CODEX_ORIGINAL: Use SQLite with WAL and busy_timeout."
    claude_exe = _write_room_guest_double(
        doubles_dir / "fake_claude.py",
        guest="claude", sid="sid-claude-01", model="claude-opus-4-6",
        orig_ans=claude_orig, follow_ans="unused",
        debate_ans="Still prefer default journal.\nOBJECTION: WAL adds -wal/-shm files.",
        build_payload={"summary": "unused", "files": []},
    )
    codex_exe = _write_room_guest_double(
        doubles_dir / "fake_codex.py",
        guest="codex", sid="sid-codex-01", model=mirror_council.DEFAULT_MODELS["codex"],
        orig_ans=codex_orig, follow_ans="CODEX_FOLLOW: Set busy_timeout=5000 for concurrent writers.",
        debate_ans="WAL prevents reader blocking.\nOBJECTION: Default journal blocks readers during writes.",
        build_payload={"summary": "enable wal", "files": [{"path": "config.txt", "content": "mode=wal\n"}]},
    )
    return mirror_council, mirror_council_py, proj, state_root, claude_exe, codex_exe, claude_orig, codex_orig


def test_one_room_from_ask_through_build(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """From an installed mirror, exercise ask, follow-up, selective debate, restart, decision, and build in one room."""
    mirror_council, mirror_council_py, proj, state_root, claude_exe, codex_exe, claude_orig, codex_orig = (
        _setup_mirror_room_env(tmp_path, monkeypatch)
    )
    target_file, orig_file_text = proj / "config.txt", "mode=default\n"
    privacy = mirror_council.PrivacyConfig(brief_approved=True, payload_clearance_token="NON_CONFIDENTIAL_OK")
    room_id = "e2e-room-01"

    ask_res = mirror_council.ask_in_room(
        room_id, "Compare SQLite journal modes.", proj, ["claude", "codex"], privacy,
        state_root=state_root, executables={"claude": claude_exe, "codex": codex_exe},
    )
    assert ask_res["status"] == "ok"
    orig_by_speaker = {t["speaker"]: (t["seq"], t["answer"], t["answer_sha256"]) for t in ask_res["turns"]}
    assert orig_by_speaker["claude"][1] == claude_orig and orig_by_speaker["codex"][1] == codex_orig

    follow_res = mirror_council.follow_guest(
        room_id, proj, "codex", "FOLLOW_UP_MARKER: How do we avoid SQLITE_BUSY?", privacy,
        state_root=state_root, executable=codex_exe,
    )
    assert follow_res["status"] == "ok" and follow_res["session_id"] == "sid-codex-01"
    assert "busy_timeout=5000" in follow_res["turn"]["answer"]

    debate_res = mirror_council.debate_room(
        room_id, proj, ["claude", "codex"],
        selected_objections={"claude": ["WAL prevents reader blocking."], "codex": ["WAL adds -wal/-shm files."]},
        privacy=privacy, explicit_debate=True, max_rounds=2,
        state_root=state_root, executables={"claude": claude_exe, "codex": codex_exe},
    )
    assert debate_res["status"] == "ok" and debate_res["debate"]["stop_reason"] == "round_cap"
    assert debate_res["debate"]["voting_used"] is False and len(debate_res["debate"]["unresolved_disputes"]) == 2

    external_cwd = tmp_path / "after_restart_cwd"
    external_cwd.mkdir()
    replay_proc = subprocess.run(
        [sys.executable, str(mirror_council_py), "--room", room_id, "--repo-root", str(proj), "--state-root", str(state_root), "--replay"],
        cwd=external_cwd, capture_output=True, text=True, check=False,
    )
    assert replay_proc.returncode == 0, replay_proc.stderr
    replayed = json.loads(replay_proc.stdout)
    assert replayed["providers_called"] == 0 and len(replayed["turns"]) == 7

    bad_dec = subprocess.run(
        [
            sys.executable, str(mirror_council_py), "--room", room_id, "--repo-root", str(proj),
            "--state-root", str(state_root), "--record-decision", "Adopt WAL mode in config.txt.",
            "--outcome", "changed", "--host-evidence", "2/2 guests recommended WAL",
        ],
        cwd=external_cwd, capture_output=True, text=True, check=False,
    )
    assert bad_dec.returncode == 2

    dec_proc = subprocess.run(
        [
            sys.executable, str(mirror_council_py), "--room", room_id, "--repo-root", str(proj),
            "--state-root", str(state_root), "--record-decision", "Adopt WAL mode in config.txt.",
            "--evidence-seq", "1", "--evidence-seq", "2", "--evidence-seq", "3",
            "--outcome", "changed",
            "--host-evidence", json.dumps({"kind": "command", "argv": ["sqlite3", ":memory:", "PRAGMA journal_mode=WAL;"], "exit_code": 0, "observed": "wal"}),
        ],
        cwd=external_cwd, capture_output=True, text=True, check=False,
    )
    assert dec_proc.returncode == 0, dec_proc.stderr

    prev = mirror_council.build_candidate(
        room_id, proj, "codex", "Update config.txt to mode=wal.", ["config.txt"],
        privacy, build_approved=False, state_root=state_root,
    )
    assert prev["mode"] == "build_preview" and prev["providers_called"] == 0
    cand_res = mirror_council.build_candidate(
        room_id, proj, "codex", "Update config.txt to mode=wal.", ["config.txt"],
        privacy, build_approved=True, expected_scope_digest=prev["scope_digest"],
        state_root=state_root, executable=codex_exe,
        host_check=lambda sdir, _f, _s: ((sdir / "config.txt").read_text(encoding="utf-8") == "mode=wal\n", "verified"),
    )
    assert cand_res["status"] == "ok" and cand_res["candidate"]["applied"] is False
    assert target_file.read_text(encoding="utf-8") == orig_file_text

    final_replay = mirror_council.replay_room(room_id, proj, state_root=state_root)
    assert len(final_replay["candidates"]) == 1 and final_replay["candidates"][0]["room_id"] == room_id
    turns_by_seq = {t["seq"]: t for t in final_replay["turns"]}
    for speaker, (seq, orig_text, orig_sha) in orig_by_speaker.items():
        assert turns_by_seq[seq]["speaker"] == speaker
        assert turns_by_seq[seq]["answer"] == orig_text and turns_by_seq[seq]["answer_sha256"] == orig_sha

    rep_proc = subprocess.run(
        [sys.executable, str(mirror_council_py), "report", "--state-root", str(state_root)],
        cwd=external_cwd, capture_output=True, text=True, check=False,
    )
    assert rep_proc.returncode == 0, rep_proc.stderr
    rep = json.loads(rep_proc.stdout)
    assert rep["denominators"]["real_cases"] == 1 and rep["counts"]["real_comparisons"] == 1
    assert rep["counts"]["confirmed_targeted_replies"] == 5 and rep["counts"]["isolated_builds"] == 1
    assert rep["counts"]["verified_isolated_builds"] == 1 and rep["outcomes"] == {"changed": 1, "confirmed": 0, "unknown": 0}
    assert rep["capped_runs"] == 1 and claude_orig not in rep_proc.stdout and codex_orig not in rep_proc.stdout


